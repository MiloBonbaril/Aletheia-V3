//! La liste de mots que le STT doit reconnaître, et la correction du texte qui l'accompagne.
//!
//! Deux couches agissent :
//! 1. **Le décodeur.** Les termes vont à transcribe.cpp (`RunOptions::vocabulary`), qui biaise
//!    le décodeur glouton RNN-T : chaque jeton qui prolonge un terme commencé reçoit 3.0 de
//!    logit (`kVocabularyBoost`, une constante de la bibliothèque). Le premier jeton n'a pas de
//!    bonus : le modèle doit commencer le mot lui-même. Mesuré sur le corpus du README, cette
//!    couche seule corrige `Beyu` en `Beyou`, mais pas `à l'étéa` en `Aletheia`.
//! 2. **Le texte.** Après la transcription, une passe remplace un groupe de 1 à 4 mots par le
//!    terme quand le groupe est une variante déclarée du terme, ou quand il lui ressemble assez
//!    (distance d'édition sur une forme sans accent, sans casse et sans ponctuation). Le même
//!    principe que les « custom words » de l'application Handy.
//!
//! Format du fichier, une entrée par ligne :
//!
//! ```text
//! # commentaire
//! Aletheia                      # un terme seul
//! DaerDestructor = Ader et Teftora, Daer Tortura   # le terme et ses variantes entendues
//! Terraria!                     # forme exacte et variantes seules : pas de correction approchée
//! ```
//!
//! Le `!` sert aux termes proches d'un mot courant : sans lui, « terrain » deviendrait
//! « Terraria » et « berline » deviendrait « Berlin Est ».

use std::path::PathBuf;
use std::time::SystemTime;
use tracing::{info, warn};

/// Un terme court ne passe pas par la correction approchée : une lettre d'écart sur « Milo »
/// donne « Milan » ou « Mila », de vrais mots. Un terme court se corrige par ses variantes
/// déclarées, et par la forme exacte (casse, accents, espaces).
const FUZZY_MIN_LEN: usize = 6;
/// Une modification pour quatre lettres du terme : 2 pour « aletheia », 3 pour « daerdestructor ».
const FUZZY_EDITS_PER_LETTERS: usize = 4;
/// Le plus grand groupe de mots qu'une variante ou une correction remplace.
const MAX_WINDOW_WORDS: usize = 4;

#[derive(Debug, Clone, PartialEq)]
pub struct Entry {
    pub term: String,
    pub variants: Vec<String>,
    /// Faux avec `!` après le terme : la forme exacte et les variantes corrigent, la
    /// ressemblance ne corrige pas.
    pub fuzzy: bool,
}

/// Lit le fichier : un terme par ligne, `=` puis des variantes séparées par des virgules,
/// `#` ouvre un commentaire. Les lignes vides sont ignorées. Un terme vu deux fois réunit ses
/// variantes. L'ordre du fichier est l'ordre de priorité pour transcribe.cpp.
pub fn parse(text: &str) -> Vec<Entry> {
    let mut entries: Vec<Entry> = Vec::new();
    for line in text.lines() {
        let line = line.split('#').next().unwrap_or("");
        let (term, variants) = match line.split_once('=') {
            Some((t, v)) => (t.trim(), v.split(',').map(str::trim).filter(|v| !v.is_empty()).collect()),
            None => (line.trim(), Vec::new()),
        };
        let (term, fuzzy) = match term.strip_suffix('!') {
            Some(t) => (t.trim_end(), false),
            None => (term, true),
        };
        if term.is_empty() {
            continue;
        }
        match entries.iter_mut().find(|e| e.term == term) {
            Some(e) => {
                e.fuzzy &= fuzzy;
                for v in variants {
                    if !e.variants.iter().any(|x| x == v) {
                        e.variants.push(v.to_string());
                    }
                }
            }
            None => entries.push(Entry {
                term: term.to_string(),
                variants: variants.into_iter().map(String::from).collect(),
                fuzzy,
            }),
        }
    }
    entries
}

/// La forme de comparaison : minuscules, sans accent, lettres et chiffres seuls.
/// « à l'étéa » donne « aletea », « Daer Destructor » donne « daerdestructor ».
fn key(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars().flat_map(char::to_lowercase) {
        let base = match c {
            'à' | 'â' | 'ä' | 'á' | 'ã' | 'å' => "a",
            'ç' => "c",
            'é' | 'è' | 'ê' | 'ë' => "e",
            'î' | 'ï' | 'í' | 'ì' => "i",
            'ô' | 'ö' | 'ó' | 'ò' | 'õ' => "o",
            'ù' | 'û' | 'ü' | 'ú' => "u",
            'ÿ' | 'ý' => "y",
            'œ' => "oe",
            'æ' => "ae",
            'ñ' => "n",
            c if c.is_alphanumeric() => {
                out.push(c);
                continue;
            }
            _ => continue,
        };
        out.push_str(base);
    }
    out
}

fn levenshtein(a: &[char], b: &[char]) -> usize {
    let mut prev: Vec<usize> = (0..=b.len()).collect();
    let mut cur = vec![0; b.len() + 1];
    for (i, ca) in a.iter().enumerate() {
        cur[0] = i + 1;
        for (j, cb) in b.iter().enumerate() {
            let cost = usize::from(ca != cb);
            cur[j + 1] = (prev[j] + cost).min(prev[j + 1] + 1).min(cur[j] + 1);
        }
        std::mem::swap(&mut prev, &mut cur);
    }
    prev[b.len()]
}

/// Une entrée prête pour la comparaison.
struct Matcher {
    term: String,
    term_key: Vec<char>,
    variant_keys: Vec<String>,
    fuzzy: bool,
}

impl Matcher {
    /// Le coût du remplacement de ce groupe par le terme, ou `None` s'il ne correspond pas.
    /// 0 pour la forme exacte ou une variante déclarée, sinon le nombre de modifications.
    fn cost(&self, window_key: &str) -> Option<usize> {
        if window_key.is_empty() {
            return None;
        }
        let tk: String = self.term_key.iter().collect();
        if window_key == tk || self.variant_keys.iter().any(|v| v == window_key) {
            return Some(0);
        }
        let n = self.term_key.len();
        if !self.fuzzy || n < FUZZY_MIN_LEN {
            return None;
        }
        let w: Vec<char> = window_key.chars().collect();
        // Même première lettre, et une longueur proche : sans ces deux garde-fous, un groupe
        // de petits mots courants finit par ressembler à n'importe quel nom long.
        if w[0] != self.term_key[0] || w.len().abs_diff(n) > n / FUZZY_EDITS_PER_LETTERS {
            return None;
        }
        let d = levenshtein(&w, &self.term_key);
        (d <= n / FUZZY_EDITS_PER_LETTERS).then_some(d)
    }
}

/// Sépare un mot en ponctuation de tête, cœur, ponctuation de queue.
fn split_punct(word: &str) -> (&str, &str, &str) {
    let start = word.find(|c: char| c.is_alphanumeric()).unwrap_or(word.len());
    let end = word.rfind(|c: char| c.is_alphanumeric()).map_or(start, |i| i + word[i..].chars().next().map_or(1, char::len_utf8));
    (&word[..start], &word[start..end.max(start)], &word[end.max(start)..])
}

/// Remplace dans `text` les groupes de mots qui correspondent à un terme.
fn correct_with(matchers: &[Matcher], text: &str) -> String {
    if matchers.is_empty() {
        return text.to_string();
    }
    let words: Vec<&str> = text.split_whitespace().collect();
    let mut out: Vec<String> = Vec::with_capacity(words.len());
    let mut i = 0;
    while i < words.len() {
        // Le meilleur remplacement qui commence à ce mot : le plus petit coût, puis le groupe
        // le plus long (« à l'étéa » plutôt que « l'étéa » seul).
        let mut best: Option<(usize, usize, &str)> = None; // (coût, nombre de mots, terme)
        let mut window_key = String::new();
        for len in 1..=MAX_WINDOW_WORDS.min(words.len() - i) {
            let (lead, core, trail) = split_punct(words[i + len - 1]);
            // Un groupe ne franchit pas une ponctuation : « Milo. Tu » n'est pas un nom.
            if len > 1 && !lead.is_empty() {
                break;
            }
            window_key.push_str(&key(core));
            for m in matchers {
                if let Some(c) = m.cost(&window_key) {
                    if best.is_none_or(|(bc, bl, _)| c < bc || (c == bc && len > bl)) {
                        best = Some((c, len, &m.term));
                    }
                }
            }
            if !trail.is_empty() {
                break;
            }
        }
        match best {
            Some((_, len, term)) => {
                let (lead, _, _) = split_punct(words[i]);
                let (_, _, trail) = split_punct(words[i + len - 1]);
                out.push(format!("{lead}{term}{trail}"));
                i += len;
            }
            None => {
                out.push(words[i].to_string());
                i += 1;
            }
        }
    }
    out.join(" ")
}

/// Le fichier de vocabulaire, relu quand sa date change. Le même principe que le
/// `PromptBuilder` du lobe_frontal : l'onglet `Config` du terminal édite le fichier, et le
/// segment suivant utilise la nouvelle liste sans redémarrage.
/// ponytail: un `stat` par segment, pas de watcher. Ce coût ne se mesure pas.
pub struct Vocabulary {
    path: PathBuf,
    modified: Option<SystemTime>,
    terms: Vec<String>,
    matchers: Vec<Matcher>,
}

impl Vocabulary {
    pub fn new(path: impl Into<PathBuf>) -> Self {
        let mut v = Self { path: path.into(), modified: None, terms: Vec::new(), matchers: Vec::new() };
        v.modified = Some(SystemTime::UNIX_EPOCH); // force la première lecture
        v.refresh();
        v
    }

    fn load(&mut self, entries: Vec<Entry>) {
        self.terms = entries.iter().map(|e| e.term.clone()).collect();
        self.matchers = entries
            .into_iter()
            .map(|e| Matcher {
                term_key: key(&e.term).chars().collect(),
                variant_keys: e.variants.iter().map(|v| key(v)).filter(|k| !k.is_empty()).collect(),
                term: e.term,
                fuzzy: e.fuzzy,
            })
            .filter(|m| !m.term_key.is_empty())
            .collect();
    }

    /// Relit le fichier si sa date a changé, et rend les termes pour le décodeur. Un fichier
    /// absent donne une liste vide : le vocabulaire est une aide, pas une précondition.
    pub fn refresh(&mut self) -> &[String] {
        let modified = std::fs::metadata(&self.path).and_then(|m| m.modified()).ok();
        if modified != self.modified {
            self.modified = modified;
            let entries = match std::fs::read_to_string(&self.path) {
                Ok(text) => parse(&text),
                Err(e) => {
                    if !self.path.as_os_str().is_empty() {
                        warn!("Vocabulary file {} unreadable ({e}): no term is boosted.", self.path.display());
                    }
                    Vec::new()
                }
            };
            self.load(entries);
            info!("Vocabulary loaded from {}: {} term(s) {:?}", self.path.display(), self.terms.len(), self.terms);
        }
        &self.terms
    }

    /// Remplace dans le texte transcrit les variantes et les formes proches de chaque terme.
    pub fn correct(&self, text: &str) -> String {
        correct_with(&self.matchers, text)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn vocab(text: &str) -> Vocabulary {
        let mut v = Vocabulary { path: PathBuf::new(), modified: None, terms: Vec::new(), matchers: Vec::new() };
        v.load(parse(text));
        v
    }

    const LIST: &str = "Aletheia\nMilo = Milot\nBeyou\nDaerDestructor = Ader et Teftora\n";

    #[test]
    fn the_file_skips_comments_blank_lines_and_duplicates() {
        let text = "# Les noms propres\nAletheia\n\n  Milo  \nBeyou # un ami\nAletheia\n#\nDaerDestructor\n";
        let terms: Vec<String> = parse(text).into_iter().map(|e| e.term).collect();
        assert_eq!(terms, ["Aletheia", "Milo", "Beyou", "DaerDestructor"]);
    }

    #[test]
    fn a_line_gives_a_term_and_its_variants() {
        let entries = parse("DaerDestructor = Ader et Teftora, Daer Tortura\nNexus V\nDaerDestructor = Dare\n");
        assert_eq!(entries[0].term, "DaerDestructor");
        assert_eq!(entries[0].variants, ["Ader et Teftora", "Daer Tortura", "Dare"]);
        assert_eq!(entries[1], Entry { term: "Nexus V".into(), variants: vec![], fuzzy: true });
    }

    #[test]
    fn a_bang_keeps_the_term_for_the_decoder_and_stops_the_resemblance() {
        let entries = parse("Terraria! = Teraria\nBerlin Est !\n");
        assert_eq!(entries[0], Entry { term: "Terraria".into(), variants: vec!["Teraria".into()], fuzzy: false });
        assert_eq!(entries[1].term, "Berlin Est");
        let v = vocab("Terraria! = Teraria\nBerlin Est!\n");
        assert_eq!(v.terms, ["Terraria", "Berlin Est"]);
        // Sans le `!`, ces deux mots courants deviennent le terme (mesuré sur un dictionnaire).
        assert_eq!(v.correct("un terrain de foot"), "un terrain de foot");
        assert_eq!(v.correct("une berline noire"), "une berline noire");
        // La forme exacte et la variante corrigent encore.
        assert_eq!(v.correct("on lance teraria"), "on lance Terraria");
        assert_eq!(v.correct("sur berlin est ce soir"), "sur Berlin Est ce soir");
        let loose = vocab("Terraria\n");
        assert_eq!(loose.correct("un terrain de foot"), "un Terraria de foot");
    }

    #[test]
    fn the_key_drops_case_accents_and_punctuation() {
        assert_eq!(key("à l'étéa"), "aletea");
        assert_eq!(key("Daer Destructor,"), "daerdestructor");
    }

    // Les phrases ci-dessous sont des sorties réelles du modèle sur le corpus du README.
    #[test]
    fn a_near_form_of_a_long_term_is_corrected() {
        let v = vocab(LIST);
        assert_eq!(v.correct("Salut à l'étéa, tu as passé une bonne journée"), "Salut Aletheia, tu as passé une bonne journée");
        assert_eq!(v.correct("Alethea, dit bonjour"), "Aletheia, dit bonjour");
        assert_eq!(v.correct("Aletia, dit bonjour"), "Aletheia, dit bonjour");
    }

    #[test]
    fn a_declared_variant_is_replaced() {
        let v = vocab(LIST);
        assert_eq!(v.correct("dit bonjour à Bayou et Ader et Teftora."), "dit bonjour à Bayou et DaerDestructor.");
        assert_eq!(v.correct("Est-ce que Milot a parlé"), "Est-ce que Milo a parlé");
    }

    #[test]
    fn the_exact_form_gets_its_spelling_back() {
        let v = vocab(LIST);
        assert_eq!(v.correct("daer destructor a gagné"), "DaerDestructor a gagné");
        assert_eq!(v.correct("beyou est là"), "Beyou est là");
    }

    #[test]
    fn a_short_term_is_never_corrected_by_resemblance() {
        // « Milan » et « Bayou » sont à une lettre de « Milo » et « Beyou » : ce sont de vrais mots.
        let v = vocab(LIST);
        assert_eq!(v.correct("Il habite à Milan."), "Il habite à Milan.");
        assert_eq!(v.correct("un bayou de Louisiane"), "un bayou de Louisiane");
    }

    #[test]
    fn ordinary_speech_stays_untouched() {
        let v = vocab(LIST);
        for s in [
            "Je bosse sur un nouveau numéro de magie pour le stream.",
            "On part à l'étage, alors tu viens ?",
            "Elle a lancé le benchmark ce matin.",
            "à la tienne",
        ] {
            assert_eq!(v.correct(s), s);
        }
    }

    #[test]
    fn a_group_never_crosses_a_punctuation_mark() {
        let v = vocab("Aletheia\n");
        assert_eq!(v.correct("Ah. Léthéa"), "Ah. Léthéa");
    }

    #[test]
    fn an_empty_list_changes_nothing() {
        let v = vocab("");
        assert_eq!(v.correct("Salut à l'étéa"), "Salut à l'étéa");
    }

    #[test]
    fn the_vocabulary_follows_the_file_on_disk() {
        let dir = std::env::temp_dir().join(format!("io_oreilles_vocab_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("VOCABULARY.txt");
        std::fs::write(&path, "Aletheia\n").unwrap();
        let mut v = Vocabulary::new(&path);
        assert_eq!(v.refresh(), ["Aletheia"]);

        std::fs::write(&path, "Aletheia\nMilo = Milot\n").unwrap();
        // La date doit changer pour que le fichier soit relu : on la force, le système de
        // fichiers peut avoir une résolution d'une seconde.
        let later = SystemTime::now() + std::time::Duration::from_secs(5);
        std::fs::File::options().write(true).open(&path).unwrap().set_modified(later).unwrap();
        assert_eq!(v.refresh(), ["Aletheia", "Milo"]);
        assert_eq!(v.correct("Milot"), "Milo");

        std::fs::remove_file(&path).unwrap();
        assert!(v.refresh().is_empty(), "un fichier supprimé ne garde pas l'ancienne liste");
        assert_eq!(v.correct("Milot"), "Milot");
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
