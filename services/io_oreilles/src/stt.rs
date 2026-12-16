//! Le moteur STT : Nemotron 3.5 ASR (GGUF) par transcribe.cpp.
//!
//! Le service garde sa découpe par segment (Silero puis `VadSegmenter`) et appelle le chemin
//! **hors-ligne** du modèle sur chaque segment. Deux raisons :
//! - le vocabulaire du décodeur (phrase boosting) n'existe que sur ce chemin. L'API de
//!   streaming de transcribe.cpp ignore les termes avec un avertissement (parakeet/model.cpp) ;
//! - le chemin hors-ligne (`att_context_size=[56,13]`) donne la meilleure précision du modèle.
//!
//! La liste de mots et sa correction du texte sont dans `vocabulary.rs`.

use anyhow::{Context, Result};
use std::path::Path;
use tracing::info;
use transcribe_cpp::{Feature, Model, RunOptions, Session, TimestampKind};

use crate::vocabulary::Vocabulary;

pub const DEFAULT_MODEL_PATH: &str =
    "model/nemotron-3.5-asr-streaming-0.6b/nemotron-3.5-asr-streaming-0.6b-Q8_0.gguf";
pub const DEFAULT_VOCABULARY_PATH: &str = "config/VOCABULARY.txt";

/// Silence numérique ajouté devant chaque segment (`STT_LEAD_IN_MS` le change sans recompiler).
/// Nemotron perd le premier mot quand il a moins de ~300 ms d'audio avant lui, et le pré-roll
/// du segmenter n'en donne que 224 ms : « Aletheia, dit bonjour » devenait « dit bonjour ».
/// Mesuré sur 7 coupes d'un segment qui commence par ce mot, et 5 coupes du mot seul « Bon. » :
///
/// | Silence ajouté | Premier mot gardé | « Bon. » transcrit |
/// |---|---|---|
/// | 0 ms   | 2/7 | 5/5 |
/// | 150 ms | 3/7 | 5/5 |
/// | 250 ms | 6/7 | 4/5 |
/// | 300 ms | 7/7 | 4/5 |
/// | 500 ms | 7/7 | 3/5 |
///
/// Un long silence fait perdre un mot court isolé au décodeur. 300 ms est le compromis.
/// Le corpus est synthétique (TTS) et petit : remesurer sur de la vraie voix avec `bench_stt`.
/// ponytail: du silence ici, pas un pré-roll plus long. Le pré-roll porte l'attaque du mot,
/// ce silence ne sert que le modèle, et il ne compte pas dans les seuils du VAD.
const DEFAULT_LEAD_IN_MS: usize = 300;

/// La langue passée au modèle. Nemotron 3.5 attend une locale (`fr-FR`, `en-US`…), ou `auto`
/// pour sa détection. Le français par défaut : Aletheia parle français avec un public français.
/// `STT_LANGUAGE=auto` rend la détection, `STT_LANGUAGE=en-US` force l'anglais.
/// Un code court (`fr`, `en`) reste accepté pour les anciens `.env` : on le traduit vers la
/// locale principale, parce que le modèle refuse un code qu'il n'a pas dans sa table.
pub fn resolve_language(env: Option<&str>) -> Option<String> {
    match env.map(str::trim) {
        Some("auto") => None,
        Some(lang) if !lang.is_empty() => Some(match lang {
            "fr" => "fr-FR".to_string(),
            "en" => "en-US".to_string(),
            "es" => "es-ES".to_string(),
            "de" => "de-DE".to_string(),
            "it" => "it-IT".to_string(),
            "pt" => "pt-PT".to_string(),
            other => other.to_string(),
        }),
        _ => Some("fr-FR".to_string()),
    }
}

/// Le modèle chargé et sa session. Une seule session : le service transcrit un segment à la
/// fois, dans l'ordre (cf. le fil STT de `main.rs`).
pub struct Stt {
    session: Session,
    options: RunOptions,
    vocabulary: Vocabulary,
    lead_in: usize,
}

impl Stt {
    pub fn load(model_path: &Path, language: Option<String>, vocabulary: Vocabulary) -> Result<Self> {
        // Les messages de transcribe.cpp et de ggml passent par `log`, donc par le
        // `tracing-subscriber` du binaire (cible `transcribe_cpp`). Sans ce pont, la
        // bibliothèque écrit sur stderr un bloc de diagnostic à chaque segment.
        transcribe_cpp::init_logging();
        let model = Model::load(model_path)
            .with_context(|| format!("Failed to load the STT model from {}. See README.", model_path.display()))?;
        info!("STT model: {} ({}) on backend {}", model.arch(), model.variant(), model.backend());
        // Sans ce contrôle, un modèle sans phrase boosting ignore la liste avec un simple
        // avertissement dans les logs de transcribe.cpp, et l'opérateur croit qu'elle agit.
        anyhow::ensure!(
            model.supports(Feature::Vocabulary),
            "the model {} does not support a vocabulary (phrase boosting): use a transducer model",
            model_path.display()
        );
        let session = model.session().context("Failed to open an STT session")?;
        let options = RunOptions {
            language,
            // Le service publie le texte seul : pas de calcul d'horodatage.
            timestamps: TimestampKind::None,
            ..Default::default()
        };
        // `STT_LEAD_IN_MS` sert à remesurer ce réglage sans recompiler.
        let lead_in_ms = std::env::var("STT_LEAD_IN_MS").ok().and_then(|v| v.parse().ok()).unwrap_or(DEFAULT_LEAD_IN_MS);
        Ok(Self { session, options, vocabulary, lead_in: lead_in_ms * 16 })
    }

    pub fn language(&self) -> Option<&str> {
        self.options.language.as_deref()
    }

    /// Transcrit un segment de PCM mono 16 kHz dans [-1, 1], puis corrige les termes du
    /// vocabulaire dans le texte.
    pub fn transcribe(&mut self, pcm: &[f32]) -> Result<String> {
        let terms = self.vocabulary.refresh();
        if self.options.vocabulary != terms {
            self.options.vocabulary = terms.to_vec();
        }
        let mut padded = Vec::with_capacity(self.lead_in + pcm.len());
        padded.resize(self.lead_in, 0.0);
        padded.extend_from_slice(pcm);
        let result = self.session.run(&padded, &self.options)?;
        Ok(self.vocabulary.correct(result.text.trim()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn french_is_the_default_language() {
        assert_eq!(resolve_language(None).as_deref(), Some("fr-FR"));
        assert_eq!(resolve_language(Some("")).as_deref(), Some("fr-FR"));
    }

    #[test]
    fn auto_gives_the_detection_back_to_the_model() {
        assert_eq!(resolve_language(Some("auto")), None);
    }

    #[test]
    fn a_short_code_from_an_old_env_becomes_a_locale() {
        assert_eq!(resolve_language(Some("fr")).as_deref(), Some("fr-FR"));
        assert_eq!(resolve_language(Some("en")).as_deref(), Some("en-US"));
        assert_eq!(resolve_language(Some("fr-CA")).as_deref(), Some("fr-CA"));
    }
}
