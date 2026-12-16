//! Mesure la latence de la transcription sur un corpus de WAV 16 kHz mono.
//!
//! Le bench passe par le même module que le service (`src/stt.rs`) : même modèle, même langue,
//! même vocabulaire. Le corpus est le choix de l'opérateur : les chiffres valent pour ce corpus.
//! Le backend dépend du build : `--features cuda` donne le GPU, sans la feature le CPU.
//!
//! ```bash
//! cargo run --release --bin bench_stt -- --dir /chemin/vers/wavs
//! cargo run --release --features cuda --bin bench_stt -- --dir /chemin/vers/wavs
//! ```
use anyhow::{Context, Result};
use std::path::PathBuf;
use std::time::Instant;

#[path = "../stt.rs"]
#[allow(dead_code)]
mod stt;
#[path = "../vocabulary.rs"]
#[allow(dead_code)]
mod vocabulary;

/// Lit un WAV PCM 16 bits mono et le normalise dans [-1, 1], comme
/// `create_wav_data` le produit côté io_oreilles (l'inverse exact).
fn read_wav_mono_f32(path: &PathBuf) -> Result<Vec<f32>> {
    let bytes = std::fs::read(path)?;
    anyhow::ensure!(bytes.len() > 44, "WAV trop court: {}", path.display());
    // ponytail: en-tête RIFF de taille fixe (44 octets), tel qu'écrit par
    // create_wav_data et par ffmpeg sans métadonnées — pas de parseur de chunks.
    Ok(bytes[44..]
        .chunks_exact(2)
        .map(|c| i16::from_le_bytes([c[0], c[1]]) as f32 / 32768.0)
        .collect())
}

fn percentile(sorted: &[f64], p: f64) -> f64 {
    if sorted.is_empty() {
        return 0.0;
    }
    let idx = ((sorted.len() - 1) as f64 * p).round() as usize;
    sorted[idx]
}

fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("warn")),
        )
        .init();

    let args: Vec<String> = std::env::args().collect();
    let arg = |name: &str| -> Option<String> {
        args.iter()
            .position(|a| a == name)
            .and_then(|i| args.get(i + 1))
            .cloned()
    };

    let dir = PathBuf::from(arg("--dir").context("--dir <répertoire de WAV> requis")?);
    let repeats: usize = arg("--repeats").and_then(|v| v.parse().ok()).unwrap_or(3);
    let model = arg("--model").unwrap_or_else(|| stt::DEFAULT_MODEL_PATH.to_string());
    // `--vocabulary ''` mesure sans liste : un chemin vide ne pointe sur aucun fichier.
    let vocabulary = arg("--vocabulary").unwrap_or_else(|| stt::DEFAULT_VOCABULARY_PATH.to_string());
    // Même résolution que le service : le bench doit mesurer ce que la production vit.
    let language = stt::resolve_language(std::env::var("STT_LANGUAGE").ok().as_deref());
    // `--transcripts out.tsv` écrit `fichier<TAB>texte` pour chaque segment : le texte entier,
    // pour un calcul de WER hors du bench (la console coupe à 80 caractères).
    let mut transcripts = match arg("--transcripts") {
        Some(p) => Some(std::fs::File::create(&p).with_context(|| format!("cannot create {p}"))?),
        None => None,
    };

    let mut files: Vec<PathBuf> = std::fs::read_dir(&dir)?
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.extension().is_some_and(|e| e == "wav"))
        .collect();
    files.sort();
    anyhow::ensure!(!files.is_empty(), "aucun .wav dans {}", dir.display());

    let t_load = Instant::now();
    let mut vocab = vocabulary::Vocabulary::new(&vocabulary);
    let n_terms = vocab.refresh().len();
    let mut engine = stt::Stt::load(std::path::Path::new(&model), language, vocab)?;
    let load_ms = t_load.elapsed().as_secs_f64() * 1000.0;

    println!(
        "langue={} model={model} vocabulaire={n_terms} terme(s) fichiers={} répétitions={repeats}",
        engine.language().unwrap_or("auto"),
        files.len()
    );
    println!("chargement du modèle: {load_ms:.0} ms\n");

    // Warm-up : première inférence (allocations GPU, caches) exclue des stats.
    let warm = read_wav_mono_f32(&files[0])?;
    let t_warm = Instant::now();
    let _ = engine.transcribe(&warm)?;
    println!("warm-up: {:.0} ms\n", t_warm.elapsed().as_secs_f64() * 1000.0);

    let mut all_ms: Vec<f64> = Vec::new();
    let mut total_audio_s = 0.0;

    for file in &files {
        let samples = read_wav_mono_f32(file)?;
        let audio_s = samples.len() as f64 / 16000.0;
        let mut runs = Vec::with_capacity(repeats);
        let mut text = String::new();

        for _ in 0..repeats {
            let t = Instant::now();
            text = engine.transcribe(&samples)?;
            runs.push(t.elapsed().as_secs_f64() * 1000.0);
        }

        runs.sort_by(f64::total_cmp);
        let median = runs[runs.len() / 2];
        all_ms.push(median);
        total_audio_s += audio_s;

        let name = file.file_name().unwrap_or_default().to_string_lossy();
        if let Some(out) = transcripts.as_mut() {
            use std::io::Write;
            writeln!(out, "{name}\t{}", text.replace(['\t', '\n'], " "))?;
        }
        println!(
            "{name:<22} audio={audio_s:>5.1}s  médiane={median:>7.1}ms  rtf={:>5.3}x  {}",
            median / 1000.0 / audio_s,
            text.chars().take(80).collect::<String>()
        );
    }

    all_ms.sort_by(f64::total_cmp);
    let sum: f64 = all_ms.iter().sum();
    println!("\n── résumé ──");
    println!("segments      : {}", all_ms.len());
    println!("audio total   : {total_audio_s:.1} s");
    println!("médiane       : {:.1} ms", percentile(&all_ms, 0.50));
    println!("p90           : {:.1} ms", percentile(&all_ms, 0.90));
    println!("max           : {:.1} ms", all_ms[all_ms.len() - 1]);
    println!("moyenne       : {:.1} ms", sum / all_ms.len() as f64);
    println!("rtf moyen     : {:.3}x", (sum / 1000.0) / total_audio_s);
    Ok(())
}
