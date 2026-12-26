use anyhow::{Context, Result};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::Sample;
use rubato::{Resampler, SincFixedIn, SincInterpolationType, SincInterpolationParameters, WindowFunction};
use serde::Serialize;
use tokio::sync::mpsc;
use tracing::{info, error};

use std::path::PathBuf;

mod segmenter;
use segmenter::{FrameOutcome, SegmentKind, VadSegmenter};

mod stt;
mod vocabulary;

mod discord_audio;
use discord_audio::{stereo_i16_to_mono_f32, DiscordVoiceFrame, SpeakerPipeline};

#[derive(Serialize)]
struct TranscriptionEvent {
    text: String,
    /// Nom du locuteur Discord ; absent pour le micro local (pas d'identité attachée).
    #[serde(skip_serializing_if = "Option::is_none")]
    speaker: Option<String>,
}

/// `io.user.voice.activity` : un locuteur prend la parole ou la rend (voir NATS_TOPICS.md).
/// Un locuteur Discord : son identifiant (stable, la clé) et son nom affiché (le contexte, qui
/// peut changer). `None` pour le micro local, qui n'a pas d'identité.
type Speaker = Option<(String, String)>;

/// Un morceau d'audio des fils VAD vers le fil STT.
struct SpeechChunk {
    audio: Vec<f32>,
    /// `None` pour le micro local.
    speaker: Speaker,
    kind: SegmentKind,
}

/// Envoie un morceau au fil STT. Un brouillon n'attend jamais : file pleine, il est perdu, et
/// le fil VAD continue d'écouter. Un vrai morceau attend sa place.
fn send_chunk(tx: &mpsc::Sender<SpeechChunk>, chunk: SpeechChunk) {
    if chunk.kind == SegmentKind::Draft {
        // File fermée : le prochain vrai morceau arrête le service avec sa cause.
        let _ = tx.try_send(chunk);
    } else if let Err(e) = tx.blocking_send(chunk) {
        fatal("le fil STT ne reçoit plus les segments", e);
    }
}

/// Le prochain morceau à transcrire. Un brouillon ne passe que si rien n'attend derrière lui :
/// il ne doit pas retarder un vrai segment. `None` quand la file est fermée.
fn next_chunk(rx: &mut mpsc::Receiver<SpeechChunk>) -> Option<SpeechChunk> {
    let mut chunk = rx.blocking_recv()?;
    while chunk.kind == SegmentKind::Draft {
        match rx.try_recv() {
            Ok(newer) => chunk = newer,
            Err(_) => break,
        }
    }
    Some(chunk)
}

/// Le texte d'un brouillon : le texte retenu du tour (coupes forcées), puis celui du morceau.
/// Le texte retenu ne change pas.
fn draft_text(held: Option<&Vec<String>>, text: &str) -> String {
    let mut parts: Vec<&str> = held.into_iter().flatten().map(String::as_str).collect();
    if !text.is_empty() {
        parts.push(text);
    }
    parts.join(" ")
}

#[derive(Serialize)]
struct VoiceActivityEvent {
    #[serde(skip_serializing_if = "Option::is_none")]
    speaker_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    speaker: Option<String>,
    speaking: bool,
}

/// Le message (sujet, payload) d'un changement de parole, prêt pour la boucle de publication.
fn voice_activity(speaker: Speaker, speaking: bool) -> (&'static str, Vec<u8>) {
    let (speaker_id, speaker) = speaker.unzip();
    let event = VoiceActivityEvent { speaker_id, speaker, speaking };
    // ponytail: un struct de deux champs simples ne peut pas échouer à la sérialisation.
    ("io.user.voice.activity", serde_json::to_vec(&event).expect("VoiceActivityEvent"))
}

/// Le mode brut (audio non transcrit sur `io.user.speak.raw`) ne dépend que de
/// `RAW_AUDIO`. `--discord` ne l'implique plus : l'audio brut d'un salon vocal
/// finissait dans l'historique Postgres et faisait dépasser le `max_payload`
/// NATS sur `hippocampe.context.ready`, bloquant tout le pipeline.
fn is_raw_mode(raw_audio_env: Option<&str>) -> bool {
    matches!(raw_audio_env, Some("true") | Some("1"))
}

/// Arrête le processus sur une panne qui rend l'écoute impossible.
///
/// Les fils de fond (VAD, STT, pont Discord) ne peuvent pas remonter d'erreur : un `unwrap`
/// ou un `expect` y tuait le fil et laissait le processus vivant, connecté à NATS, et sourd.
/// Rien sur le bus, rien dans les logs après coup : le service avait l'air en bonne santé.
/// On préfère mourir avec une cause lisible — un superviseur redémarre, l'opérateur sait quoi
/// réparer.
///
/// ponytail: `process::exit`, pas de canal d'arrêt. Pas de destructeur à faire tourner ici
/// (NATS est en fire-and-forget, rien n'est en attente d'écriture) et `tracing` écrit sur
/// stderr sans tampon, donc le message sort. Passer à un canal si un jour il faut vidanger.
fn fatal(what: &str, err: impl std::fmt::Display) -> ! {
    error!("FATAL — {what} : {err}");
    error!("io_oreilles s'arrête : sans ce composant le service n'entend plus rien.");
    std::process::exit(1);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn raw_mode_only_when_env_set() {
        assert!(is_raw_mode(Some("1")));
        assert!(is_raw_mode(Some("true")));
    }

    #[test]
    fn discord_mode_transcribes_by_default() {
        // Le drapeau --discord n'entre plus dans la décision : sans RAW_AUDIO, on transcrit.
        assert!(!is_raw_mode(None));
        assert!(!is_raw_mode(Some("0")));
        assert!(!is_raw_mode(Some("false")));
    }

    #[test]
    fn transcription_event_omits_speaker_for_local_mic() {
        let json = serde_json::to_string(&TranscriptionEvent {
            text: "bonjour".to_string(),
            speaker: None,
        })
        .unwrap();
        assert_eq!(json, r#"{"text":"bonjour"}"#);
    }

    #[test]
    fn voice_activity_carries_the_id_and_the_name() {
        let (subject, payload) = voice_activity(Some(("42".to_string(), "Milo".to_string())), true);
        assert_eq!(subject, "io.user.voice.activity");
        assert_eq!(payload, br#"{"speaker_id":"42","speaker":"Milo","speaking":true}"#);
        let (_, payload) = voice_activity(None, false);
        assert_eq!(payload, br#"{"speaking":false}"#);
    }

    fn chunk(kind: SegmentKind, first: f32) -> SpeechChunk {
        SpeechChunk { audio: vec![first], speaker: None, kind }
    }

    #[test]
    fn a_draft_never_waits_in_front_of_a_newer_chunk() {
        let (tx, mut rx) = mpsc::channel(8);
        for (kind, n) in [
            (SegmentKind::Draft, 1.0),
            (SegmentKind::Draft, 2.0),
            (SegmentKind::Final, 3.0),
            (SegmentKind::Partial, 4.0),
            (SegmentKind::Draft, 5.0),
        ] {
            send_chunk(&tx, chunk(kind, n));
        }
        drop(tx);
        let seen: Vec<f32> =
            std::iter::from_fn(|| next_chunk(&mut rx)).map(|c| c.audio[0]).collect();
        assert_eq!(seen, [3.0, 4.0, 5.0]);
    }

    #[test]
    fn a_draft_is_dropped_when_the_queue_is_full() {
        let (tx, mut rx) = mpsc::channel(1);
        send_chunk(&tx, chunk(SegmentKind::Final, 1.0));
        send_chunk(&tx, chunk(SegmentKind::Draft, 2.0)); // must not block
        drop(tx);
        assert_eq!(next_chunk(&mut rx).map(|c| c.audio[0]), Some(1.0));
        assert!(next_chunk(&mut rx).is_none());
    }

    #[test]
    fn a_draft_joins_the_held_text_without_changing_it() {
        let held = vec!["un".to_string(), "deux".to_string()];
        assert_eq!(draft_text(Some(&held), "trois"), "un deux trois");
        assert_eq!(draft_text(Some(&held), ""), "un deux");
        assert_eq!(draft_text(None, "trois"), "trois");
        assert_eq!(draft_text(None, ""), "");
        assert_eq!(held.len(), 2);
    }

    #[test]
    fn transcription_event_carries_discord_speaker() {
        let json = serde_json::to_string(&TranscriptionEvent {
            text: "bonjour".to_string(),
            speaker: Some("Milo".to_string()),
        })
        .unwrap();
        assert_eq!(json, r#"{"text":"bonjour","speaker":"Milo"}"#);
    }

    #[test]
    fn wav_header_matches_its_samples() {
        let wav = create_wav_data(&[0.0, 1.0, -1.0, 2.0]);
        assert_eq!(wav.len(), 44 + 4 * 2);
        assert_eq!((&wav[0..4], &wav[8..16], &wav[36..40]), (&b"RIFF"[..], &b"WAVEfmt "[..], &b"data"[..]));
        let u32_at = |i: usize| u32::from_le_bytes(wav[i..i + 4].try_into().unwrap());
        let i16_at = |i: usize| i16::from_le_bytes(wav[i..i + 2].try_into().unwrap());
        assert_eq!((u32_at(4), u32_at(40)), (36 + 8, 8)); // tailles : fichier, données
        assert_eq!((i16_at(20), i16_at(22), i16_at(34)), (1, 1, 16)); // PCM, mono, 16 bits
        assert_eq!((u32_at(24), u32_at(28), i16_at(32)), (16_000, 32_000, 2)); // Hz, octets/s, bloc
        // Un échantillon hors bornes sature, il ne replie pas.
        assert_eq!([i16_at(44), i16_at(46), i16_at(48), i16_at(50)], [0, i16::MAX, i16::MIN, i16::MAX]);
    }
}

fn create_wav_data(samples: &[f32]) -> Vec<u8> {
    let sample_rate = 16000u32;
    let num_channels = 1u16;
    let bits_per_sample = 16u16;
    
    let num_samples = samples.len();
    let data_size = num_samples * 2; // 2 bytes per sample (16-bit)
    let file_size = 36 + data_size;
    
    let mut wav = Vec::with_capacity(44 + data_size);
    
    // RIFF header
    wav.extend_from_slice(b"RIFF");
    wav.extend_from_slice(&(file_size as u32).to_le_bytes());
    wav.extend_from_slice(b"WAVE");
    
    // fmt subchunk
    wav.extend_from_slice(b"fmt ");
    wav.extend_from_slice(&16u32.to_le_bytes()); // subchunk1 size
    wav.extend_from_slice(&1u16.to_le_bytes());  // audio format (1 = PCM)
    wav.extend_from_slice(&num_channels.to_le_bytes());
    wav.extend_from_slice(&sample_rate.to_le_bytes());
    let byte_rate = sample_rate * (num_channels as u32) * (bits_per_sample as u32) / 8;
    wav.extend_from_slice(&byte_rate.to_le_bytes());
    let block_align = num_channels * bits_per_sample / 8;
    wav.extend_from_slice(&block_align.to_le_bytes());
    wav.extend_from_slice(&bits_per_sample.to_le_bytes());
    
    // data subchunk
    wav.extend_from_slice(b"data");
    wav.extend_from_slice(&(data_size as u32).to_le_bytes());
    
    // Write PCM samples (convert f32 to i16)
    for &sample in samples {
        let clamped = sample.clamp(-1.0, 1.0);
        let s = if clamped >= 0.0 {
            (clamped * 32767.0) as i16
        } else {
            (clamped * 32768.0) as i16
        };
        wav.extend_from_slice(&s.to_le_bytes());
    }
    
    wav
}


/// Try to locate libonnxruntime.so for the `ort` crate's `load-dynamic` feature.
fn find_ort_dylib() -> Option<PathBuf> {
    // 1. Ask Python where onnxruntime is installed. The venv of the repository comes first:
    // onnxruntime is there, not in the system Python, and the daemon of `services/terminal`
    // starts this binary with no activated venv.
    let mut pythons: Vec<PathBuf> = Vec::new();
    if let Ok(venv) = std::env::var("VIRTUAL_ENV") {
        pythons.push(PathBuf::from(venv).join("bin/python"));
    }
    if let Ok(exe) = std::env::current_exe() {
        // <repo>/services/io_oreilles/target/release/io_oreilles → <repo>/venv/bin/python
        if let Some(repo) = exe.ancestors().nth(5) {
            pythons.push(repo.join("venv/bin/python"));
        }
    }
    pythons.push(PathBuf::from("python3"));
    for python in pythons {
        if let Some(path) = ort_dylib_from_python(&python) {
            return Some(path);
        }
    }

    // 2. Check alongside the executable
    if let Ok(exe) = std::env::current_exe() {
        let candidate = exe.parent().unwrap().join("libonnxruntime.so");
        if candidate.exists() {
            return Some(candidate);
        }
    }

    None
}

/// The libonnxruntime.so of the onnxruntime package of one Python interpreter, if it has one.
fn ort_dylib_from_python(python: &std::path::Path) -> Option<PathBuf> {
    if let Ok(output) = std::process::Command::new(python)
        .args(["-c", "import onnxruntime; import os; print(os.path.join(os.path.dirname(onnxruntime.__file__), 'capi'))"])
        .output()
    {
        if output.status.success() {
            let capi_dir = String::from_utf8_lossy(&output.stdout).trim().to_string();
            // Find any libonnxruntime.so* in that directory
            if let Ok(entries) = std::fs::read_dir(&capi_dir) {
                for entry in entries.flatten() {
                    let name = entry.file_name();
                    let name_str = name.to_string_lossy();
                    if name_str.starts_with("libonnxruntime.so") && name_str != "libonnxruntime_providers_shared.so" {
                        return Some(entry.path());
                    }
                }
            }
        }
    }
    None
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info,ort=warn,transcribe_cpp=warn")),
        )
        .init();
    info!("Starting io_oreilles service");

    // Auto-detect ORT_DYLIB_PATH if not already set (required for ort load-dynamic)
    if std::env::var("ORT_DYLIB_PATH").is_err() {
        if let Some(path) = find_ort_dylib() {
            info!("Auto-detected ORT_DYLIB_PATH: {}", path.display());
            // SAFETY: called before any threads are spawned
            unsafe { std::env::set_var("ORT_DYLIB_PATH", &path) };
        } else {
            tracing::warn!("ORT_DYLIB_PATH not set and libonnxruntime.so not found. Install onnxruntime via pip or set ORT_DYLIB_PATH manually. The service will block on the first Silero session if the loader does not find the library on its own.");
        }
    }

    // `ort` charge la bibliothèque paresseusement et ne remonte pas un chemin invalide : la
    // première session part en panique dans son initialisation unique, plus rien ne la reprend,
    // et tous les fils finissent en `futex_do_wait`. Mesuré : le service reste vivant, connecté
    // à NATS, silencieux, indéfiniment — exactement la panne muette qu'on cherche à supprimer.
    // Le chemin est une précondition qui nous appartient : on la vérifie avant la session.
    if let Ok(path) = std::env::var("ORT_DYLIB_PATH") {
        anyhow::ensure!(
            std::path::Path::new(&path).is_file(),
            "ORT_DYLIB_PATH points at `{path}`, which is not a readable file.\n\
             Give the path of libonnxruntime.so, or remove the variable so the service finds it \
             on its own (see README). Without this check the service blocks for ever with no \
             message."
        );
    }

    // 1. Setup NATS connection
    let nats_url = std::env::var("NATS_URL").unwrap_or_else(|_| "nats://localhost:4222".to_string());
    let client = async_nats::ConnectOptions::new()
        .name("io_oreilles")
        .connect(&nats_url)
        .await.context("Failed to connect to NATS")?;
    info!("Connected to NATS");

    // --discord disables local mic capture for this run in favour of per-speaker
    // audio streamed over NATS from io_discord (see discord_audio.rs).
    let discord_mode = std::env::args().any(|a| a == "--discord");

    // 2. Setup Thread 2 -> Thread 3 Queue. The identity rides along so downstream
    // (cortex) can attribute the segment to a Discord speaker; local mic audio has none.
    // `SegmentKind` dit ce qu'est le morceau. `Partial` vient d'une coupe forcée : on le
    // transcrit tout de suite, mais on ne publie rien tant que la personne parle encore — sinon
    // Aletheia répondrait à une demi-phrase et lui couperait la parole. `Draft` est la copie du
    // tour pendant une pause : sa transcription part sur `io.user.speak.draft`, au mieux.
    let (tx_speech, mut rx_speech) = mpsc::channel::<SpeechChunk>(32);
    // Lu une seule fois, pour le micro comme pour Discord.
    let draft_frames = segmenter::draft_silence_frames(std::env::var("STT_DRAFT_SILENCE_MS").ok().as_deref());
    // Tout ce que le service publie passe par cette file et une seule boucle : NATS garde
    // l'ordre d'un même client, donc la fin de parole (`speaking: false`) part toujours après
    // le `io.user.speak` du même tour. Le lobe_frontal compte là-dessus pour trouver le
    // dernier message dans son lot.
    let (tx_out, mut rx_out) = mpsc::unbounded_channel::<(&'static str, Vec<u8>)>();
    let tx_out_vad = tx_out.clone();

    // Le flux cpal vit hors du bloc : le détruire à la fin du bloc coupe la capture du micro.
    let mut _mic_stream = None;
    if !discord_mode {
    // 3. Setup Ringbuf for Thread 1 -> Thread 2
    // Arbitrary size: 160_000 samples is 10s at 16kHz, roughly 3.3s at 48kHz.
    let rb = ringbuf::HeapRb::<f32>::new(160_000);
    let (mut prod, mut cons) = rb.split();

    // 4. Setup Thread 1 (OS Audio Callback via CPAL)
    let host = cpal::default_host();
    let device = host.default_input_device().context("No default input device available")?;
    info!("Input device: {}", device.name()?);

    let config = device.default_input_config()?;
    let sample_rate = config.sample_rate().0;
    let channels = config.channels();
    info!("Input config: {} Hz, {} channels", sample_rate, channels);

    let err_fn = |err| error!("an error occurred on stream: {}", err);

    let stream = match config.sample_format() {
        cpal::SampleFormat::F32 => {
            device.build_input_stream(
                &config.into(),
                move |data: &[f32], _: &cpal::InputCallbackInfo| {
                    let mono_data: Vec<f32> = data.iter().step_by(channels as usize).copied().collect();
                    let _ = prod.push_slice(&mono_data);
                },
                err_fn,
                None, // optional timeout
            )?
        }
        cpal::SampleFormat::I16 => {
            device.build_input_stream(
                &config.into(),
                move |data: &[i16], _: &cpal::InputCallbackInfo| {
                    let mono_data: Vec<f32> = data.iter().step_by(channels as usize).map(|&s| s.to_sample::<f32>()).collect();
                    prod.push_slice(&mono_data);
                },
                err_fn,
                None,
            )?
        }
        cpal::SampleFormat::U16 => {
             device.build_input_stream(
                &config.into(),
                move |data: &[u16], _: &cpal::InputCallbackInfo| {
                    let mono_data: Vec<f32> = data.iter().step_by(channels as usize).map(|&s| s.to_sample::<f32>()).collect();
                    prod.push_slice(&mono_data);
                },
                err_fn,
                None,
            )?
        }
        _ => anyhow::bail!("Unsupported sample format"),
    };

    stream.play()?;
    _mic_stream = Some(stream);

    info!("Initializing Silero VAD Model...");
    use silero::{Session, StreamState, SampleRate as SileroSampleRate};
    let mut session = Session::bundled().context("Failed to load Silero VAD model. Is ORT_DYLIB_PATH set? See README.")?;
    let mut stream_state = StreamState::new(SileroSampleRate::Rate16k);
    info!("Silero VAD Model loaded.");

    // Le rééchantillonneur se construit ici, pas dans le fil : une erreur de construction est
    // une panne de démarrage, elle doit sortir par `?` avec sa cause, pas tuer un fil en silence.
    let target_sr = 16_000;
    let mut resampler = if sample_rate != target_sr {
        let params = SincInterpolationParameters {
            sinc_len: 256,
            f_cutoff: 0.95,
            interpolation: SincInterpolationType::Linear,
            oversampling_factor: 256,
            window: WindowFunction::BlackmanHarris2,
        };
        Some(
            SincFixedIn::<f32>::new(target_sr as f64 / sample_rate as f64, 2.0, params, 1024, 1)
                .with_context(|| {
                    format!("Failed to init the resampler for {sample_rate} Hz -> {target_sr} Hz")
                })?,
        )
    } else {
        None
    };

    // 5. Setup Thread 2 (VAD Watcher)
    std::thread::spawn(move || {
        info!("Started VAD Thread (Thread 2)");

        let mut segmenter = VadSegmenter::new().draft_after(draft_frames);
        let mut internal_buf = Vec::new();
        let mut vad_buf = Vec::new();

        // Diagnostic counters
        let mut diag_samples_read: u64 = 0;
        let mut diag_samples_16k: u64 = 0;
        let mut diag_vad_frames: u64 = 0;
        let mut diag_max_prob: f32 = 0.0;
        let mut diag_max_amp: f32 = 0.0;
        let mut diag_last = std::time::Instant::now();

        loop {
            // Read from ringbuf
            let mut chunk = vec![0.0; 4096];
            let read = cons.pop_slice(&mut chunk);
            if read == 0 {
                std::thread::sleep(std::time::Duration::from_millis(5));
                // Still print diagnostics even when idle
                if diag_last.elapsed() > std::time::Duration::from_secs(2) {
                    info!(
                        "[DIAG] ringbuf_read={}, resampled_16k={}, vad_frames={}, max_prob={:.3}, max_amp={:.5}",
                        diag_samples_read, diag_samples_16k, diag_vad_frames, diag_max_prob, diag_max_amp
                    );
                    diag_samples_read = 0;
                    diag_samples_16k = 0;
                    diag_vad_frames = 0;
                    diag_max_prob = 0.0;
                    diag_max_amp = 0.0;
                    diag_last = std::time::Instant::now();
                }
                continue;
            }
            chunk.truncate(read);
            diag_samples_read += read as u64;
            let amp = chunk.iter().fold(0.0_f32, |m, x| m.max(x.abs()));
            if amp > diag_max_amp { diag_max_amp = amp; }
            internal_buf.extend(&chunk);

            // Resample logic
            let chunk_16k = if let Some(r) = &mut resampler {
                let mut required_in = r.input_frames_next();
                let mut out_16k = Vec::new();
                while internal_buf.len() >= required_in {
                    let to_process = internal_buf.drain(0..required_in).collect::<Vec<_>>();
                    let waves_in = vec![to_process];
                    match r.process(&waves_in, None) {
                        // Un canal exactement, fixé à la construction. Si rubato en rend zéro,
                        // son contrat est cassé : mieux vaut le dire que sourdre en silence.
                        Ok(mut out) => match out.pop() {
                            Some(channel) => out_16k.extend(channel),
                            None => fatal("rééchantillonnage du micro", "aucun canal en sortie"),
                        },
                        Err(e) => error!("Resampling error: {}", e),
                    }
                    required_in = r.input_frames_next();
                }
                out_16k
            } else {
                let out = internal_buf.clone();
                internal_buf.clear();
                out
            };

            diag_samples_16k += chunk_16k.len() as u64;
            vad_buf.extend(chunk_16k);

            // Silero expects chunks of length 512 (or 1536).
            while vad_buf.len() >= 512 {
                let frame: Vec<f32> = vad_buf.drain(0..512).collect();
                
                match session.infer_chunk(&mut stream_state, &frame) {
                    Ok(prob) => {
                        diag_vad_frames += 1;
                        if prob > diag_max_prob { diag_max_prob = prob; }
                        match segmenter.push_frame(&frame, prob) {
                            FrameOutcome::SpeechStarted => info!("Speech started (prob: {:.2})", prob),
                            FrameOutcome::SpeechConfirmed => {
                                let _ = tx_out_vad.send(voice_activity(None, true));
                            }
                            FrameOutcome::SpeechEnded(segment) => {
                                info!("Speech ended. Captured {} samples.", segment.len());
                                send_chunk(&tx_speech, SpeechChunk { audio: segment, speaker: None, kind: SegmentKind::Final });
                            }
                            FrameOutcome::SpeechContinues(chunk) => {
                                info!(
                                    "Speech still running: forced cut at {} samples ({} s).",
                                    chunk.len(),
                                    chunk.len() / 16_000
                                );
                                send_chunk(&tx_speech, SpeechChunk { audio: chunk, speaker: None, kind: SegmentKind::Partial });
                            }
                            FrameOutcome::SpeechPaused(audio) => {
                                send_chunk(&tx_speech, SpeechChunk { audio, speaker: None, kind: SegmentKind::Draft });
                            }
                            FrameOutcome::SpeechDiscarded { speech_frames } => info!(
                                "Speech discarded: only {} speech frame(s) (~{} ms), below the minimum.",
                                speech_frames, speech_frames * 32
                            ),
                            FrameOutcome::Speaking | FrameOutcome::Idle => {}
                        }
                    }
                    Err(e) => error!("VAD error: {:?}", e),
                }
            }

            // Periodic diagnostic output
            if diag_last.elapsed() > std::time::Duration::from_secs(2) {
                info!(
                    "[DIAG] ringbuf_read={}, resampled_16k={}, vad_frames={}, max_prob={:.3}, max_amp={:.5}",
                    diag_samples_read, diag_samples_16k, diag_vad_frames, diag_max_prob, diag_max_amp
                );
                diag_samples_read = 0;
                diag_samples_16k = 0;
                diag_vad_frames = 0;
                diag_max_prob = 0.0;
                diag_max_amp = 0.0;
                diag_last = std::time::Instant::now();
            }
        }
    });
    } else {
        // Discord mode: audio arrives per-speaker over NATS instead of from a
        // local device. One VAD thread services every active speaker, each with
        // its own resample/segmenter state so speakers don't interrupt each other.
        info!("Running in DISCORD mode: local microphone capture disabled.");

        let (tx_frame, rx_frame) = std::sync::mpsc::channel::<(String, String, Vec<f32>)>();

        let nats_discord = client.clone();
        tokio::spawn(async move {
            use futures::StreamExt;
            let mut sub = match nats_discord.subscribe("io.discord.voice.frame").await {
                Ok(s) => s,
                // Sans cet abonnement, le mode Discord n'a aucune source audio : le service
                // resterait en vie sans jamais rien entendre.
                Err(e) => fatal("abonnement à io.discord.voice.frame", e),
            };
            info!("👂 Listening for Discord voice frames on 'io.discord.voice.frame'...");
            while let Some(msg) = sub.next().await {
                let frame: DiscordVoiceFrame = match serde_json::from_slice(&msg.payload) {
                    Ok(f) => f,
                    Err(e) => {
                        error!("Failed to parse Discord voice frame: {:?}", e);
                        continue;
                    }
                };
                use base64::Engine;
                let pcm_bytes = match base64::engine::general_purpose::STANDARD.decode(&frame.pcm) {
                    Ok(b) => b,
                    Err(e) => {
                        error!("Failed to decode Discord voice frame PCM: {:?}", e);
                        continue;
                    }
                };
                let mono = stereo_i16_to_mono_f32(&pcm_bytes);
                if let Err(e) = tx_frame.send((frame.speaker_id, frame.speaker_name, mono)) {
                    fatal("le fil VAD Discord ne reçoit plus les trames", e);
                }
            }
        });

        // Comme pour le micro : le modèle se charge ici pour que l'échec sorte par `?` au
        // démarrage, avec sa cause, au lieu de tuer le fil Discord sans un mot.
        let mut session = silero::Session::bundled()
            .context("Failed to load Silero VAD model. Is ORT_DYLIB_PATH set? See README.")?;

        let tx_speech_discord = tx_speech.clone();
        std::thread::spawn(move || {
            use std::collections::hash_map::Entry;
            use std::sync::mpsc::RecvTimeoutError;
            use std::time::{Duration, Instant};

            // ponytail: une seconde sans trame veut dire que le membre est parti.
            // `SilenceGeneratorSink` comble les silences tant qu'il est là, donc un trou ne vient
            // que d'un départ, d'un `/voice leave` ou d'un io_discord mort. Plafond assumé : une
            // coupure réseau de plus d'une seconde ferme le tour trop tôt, et la suite devient
            // un second message.
            const SPEAKER_GONE_AFTER: Duration = Duration::from_secs(1);

            info!("Started Discord per-speaker VAD thread");
            let mut pipelines: std::collections::HashMap<String, (String, SpeakerPipeline, Instant)> =
                std::collections::HashMap::new();

            let send = |audio: Vec<f32>, id: &str, name: &str, kind: SegmentKind| {
                match kind {
                    SegmentKind::Final => info!("Speech ended for {}. Captured {} samples.", name, audio.len()),
                    SegmentKind::Partial => info!("Speech still running for {}. Forced cut at {} samples.", name, audio.len()),
                    SegmentKind::Draft => {}
                }
                let speaker = Some((id.to_string(), name.to_string()));
                send_chunk(&tx_speech_discord, SpeechChunk { audio, speaker, kind });
            };

            loop {
                match rx_frame.recv_timeout(SPEAKER_GONE_AFTER) {
                    Ok((speaker_id, speaker_name, mono_48k)) => {
                        let (name, pipeline, seen) = match pipelines.entry(speaker_id.clone()) {
                            Entry::Occupied(e) => e.into_mut(),
                            Entry::Vacant(e) => match SpeakerPipeline::new() {
                                Ok(p) => e.insert((speaker_name.clone(), p.draft_after(draft_frames), Instant::now())),
                                Err(err) => fatal("initialisation du pipeline d'un locuteur Discord", err),
                            },
                        };
                        *name = speaker_name;
                        *seen = Instant::now();

                        let (confirmed, chunks) = pipeline.push_mono_48k(&mut session, &mono_48k);
                        if confirmed {
                            let _ = tx_out_vad.send(voice_activity(Some((speaker_id.clone(), name.clone())), true));
                        }
                        for (chunk, kind) in chunks {
                            send(chunk, &speaker_id, name, kind);
                        }
                    }
                    Err(RecvTimeoutError::Timeout) => {}
                    Err(RecvTimeoutError::Disconnected) => break,
                }

                // Le pipeline d'un membre parti est fermé puis retiré : son dernier tour sort, et
                // un retour plus tard repart sur un état neuf au lieu de recoller l'ancien audio.
                let gone: Vec<String> = pipelines
                    .iter()
                    .filter(|(_, (_, _, seen))| seen.elapsed() >= SPEAKER_GONE_AFTER)
                    .map(|(id, _)| id.clone())
                    .collect();
                for id in gone {
                    if let Some((name, mut pipeline, _)) = pipelines.remove(&id) {
                        info!("No frame from {} for {:?}: the speaker left.", name, SPEAKER_GONE_AFTER);
                        if let Some(segment) = pipeline.flush() {
                            send(segment, &id, &name, SegmentKind::Final);
                        }
                    }
                }
            }
        });
    }

    let raw_mode = is_raw_mode(std::env::var("RAW_AUDIO").ok().as_deref());

    if raw_mode {
        info!("Running in RAW AUDIO mode. The STT model will NOT be loaded.");
        // ponytail: le mode brut ignore le drapeau et publie chaque morceau. Le plafond de 25 s
        // lui fait du bien : il borne le payload base64, qui dépassait le `max_payload` NATS sur
        // les longs tours de parole. Un tour coupé donne plusieurs messages, pas un tronqué.
        let tx_out_raw = tx_out.clone();
        tokio::spawn(async move {
            while let Some(SpeechChunk { audio: speech, speaker, kind }) = rx_speech.recv().await {
                // Pas de texte en mode brut, donc pas de brouillon.
                if kind == SegmentKind::Draft {
                    continue;
                }
                info!("Received speech chunk of len {} (raw mode)", speech.len());
                let start = std::time::Instant::now();
                let wav_data = create_wav_data(&speech);
                use base64::Engine;
                let b64_wav = base64::engine::general_purpose::STANDARD.encode(&wav_data);

                let mut event = serde_json::json!({
                    "audio": b64_wav,
                    "format": "wav"
                });
                if let Some((_, name)) = &speaker {
                    event["speaker"] = serde_json::json!(name);
                }
                match serde_json::to_vec(&event) {
                    Ok(payload) => {
                        let _ = tx_out_raw.send(("io.user.speak.raw", payload));
                        info!("Raw audio ready in {:?}", start.elapsed());
                    }
                    Err(e) => {
                        error!("Failed to serialize raw audio event: {:?}", e);
                    }
                }
                if kind == SegmentKind::Final {
                    let _ = tx_out_raw.send(voice_activity(speaker, false));
                }
            }
        });
    } else {
        // 6. Thread 3 (STT) inside Tokio Runtime
        info!("Loading STT model...");
        let model_path = std::env::var("STT_MODEL_PATH")
            .unwrap_or_else(|_| stt::DEFAULT_MODEL_PATH.to_string());
        let vocabulary_path = std::env::var("STT_VOCABULARY_PATH")
            .unwrap_or_else(|_| stt::DEFAULT_VOCABULARY_PATH.to_string());
        // Le français par défaut (`fr-FR`), cf. `stt::resolve_language`.
        let language = stt::resolve_language(std::env::var("STT_LANGUAGE").ok().as_deref());
        // Le modèle se charge ici, pas dans le fil : une panne de chargement sort par `?` au
        // démarrage, avec sa cause.
        let mut engine = stt::Stt::load(
            std::path::Path::new(&model_path),
            language,
            vocabulary::Vocabulary::new(vocabulary_path),
        )?;

        // La transcription est du calcul synchrone (CPU ou GPU) : la laisser sur la boucle
        // Tokio bloquait tout le runtime, y compris les publications NATS. En mode Discord,
        // un VAD par locuteur alimente ce même canal, donc plusieurs segments s'enchaînent.
        // On la sort donc sur un thread dédié — un seul, la sérialisation reste voulue
        // (une seule session ; les segments d'un même tour restent ordonnés).
        // ponytail: thread simple plutôt que pool. Plafond assumé : un locuteur B attend la
        // fin de la transcription du locuteur A. Passer à N sessions si ça se voit.
        let tx_out_stt = tx_out.clone();
        std::thread::spawn(move || {
            info!("STT ready (language: {}). Waiting for speech events...",
                engine.language().unwrap_or("auto-detect"));
            // Texte des morceaux déjà transcrits d'un tour de parole en cours, par identifiant de
            // locuteur (clé `None` pour le micro local) : un changement de pseudo au milieu du
            // tour ne coupe pas le texte en deux. On recolle et on publie une seule fois, quand
            // la personne se tait vraiment.
            // ponytail: pas de plafond sur le texte retenu. Un tour d'une heure fait ~60 Ko,
            // loin du `max_payload` NATS de 1 Mo. Le borner si un jour un flux ne se tait plus.
            let mut pending: std::collections::HashMap<Option<String>, Vec<String>> =
                std::collections::HashMap::new();

            while let Some(SpeechChunk { audio: speech, speaker, kind }) = next_chunk(&mut rx_speech) {
                let start = std::time::Instant::now();
                if kind == SegmentKind::Draft {
                    // Ni activité vocale, ni écriture dans `pending` : le segment final est
                    // retranscrit en entier, comme sans brouillon.
                    match engine.transcribe(&speech) {
                        Ok(text) => {
                            let id = speaker.as_ref().map(|(id, _)| id.clone());
                            let text = draft_text(pending.get(&id), &text);
                            info!("Draft in {:?}: {}", start.elapsed(), text);
                            if text.is_empty() {
                                continue;
                            }
                            let event = TranscriptionEvent { text, speaker: speaker.map(|(_, name)| name) };
                            match serde_json::to_vec(&event) {
                                // Boucle de publication fermée : le tour final arrête le service.
                                Ok(payload) => { let _ = tx_out_stt.send(("io.user.speak.draft", payload)); }
                                Err(e) => error!("Failed to serialize draft event: {:?}", e),
                            }
                        }
                        Err(e) => error!("Draft transcription failed: {}", e),
                    }
                    continue;
                }
                info!("Received speech chunk of len {}", speech.len());
                match engine.transcribe(&speech) {
                    Ok(text) => {
                        info!("Transcribed in {:?}: {}", start.elapsed(), text);
                        if !text.is_empty() {
                            pending.entry(speaker.as_ref().map(|(id, _)| id.clone())).or_default().push(text);
                        }
                    }
                    Err(e) => {
                        error!("STT transcription failed: {}", e);
                    }
                }

                // Coupe forcée : on garde le texte et on laisse la personne finir. La sortie du
                // `match` ci-dessus est volontairement hors du `continue` — un morceau qui échoue
                // ne doit pas emporter le texte déjà accumulé pour ce tour.
                if kind == SegmentKind::Partial {
                    continue;
                }
                let full = pending.remove(&speaker.as_ref().map(|(id, _)| id.clone())).unwrap_or_default().join(" ");
                if !full.is_empty() {
                    let event = TranscriptionEvent { text: full, speaker: speaker.as_ref().map(|(_, name)| name.clone()) };
                    match serde_json::to_vec(&event) {
                        Ok(payload) => {
                            if tx_out_stt.send(("io.user.speak", payload)).is_err() {
                                fatal("la boucle de publication ne reçoit plus les transcriptions", "canal fermé");
                            }
                        }
                        Err(e) => error!("Failed to serialize transcription event: {:?}", e),
                    }
                }
                // Toujours, même sans texte : le tour a été confirmé, donc le lobe_frontal
                // attend cette fin pour reprendre la parole.
                let _ = tx_out_stt.send(voice_activity(speaker, false));
            }
        });
    }

    // Seuls les producteurs gardent la file ouverte : si tous meurent, la boucle s'arrête.
    drop(tx_out);
    while let Some((subject, payload)) = rx_out.recv().await {
        if let Err(e) = client.publish(subject.to_string(), payload.into()).await {
            error!("Failed to publish {}: {:?}", subject, e);
        }
    }

    // On ne sort de ces boucles que si la chaîne amont a disparu : plus personne ne peut
    // publier, et rester en vie ne ferait que masquer la panne.
    anyhow::bail!("the transcription pipeline closed: io_oreilles cannot hear any more")
}
