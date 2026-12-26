use async_nats::Client;
use futures::StreamExt;
use serde::{Deserialize, Serialize};
use std::{borrow::Cow, sync::Arc, time::{SystemTime, UNIX_EPOCH}};
use tokio::sync::mpsc;
use tracing::{error, info, instrument, warn, Level};
use tracing_subscriber::FmtSubscriber;
use uuid::Uuid;

// --- External Payloads (Boundary Contracts) ---

#[derive(Serialize)]
struct PromptPayload {
    prompt: String,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    images: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    audio: Option<String>,
    correlation_id: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    source: Option<String>,
    channel: String,
    /// Le canal d'entrée (`text` ou `voice`), même quand `channel` vaut `broadcast` : le
    /// lobe_frontal en tire l'étiquette [écrit] ou [vocal] du prompt.
    origin: &'static str,
}

#[derive(Serialize)]
struct InteractionStartedPayload {
    correlation_id: String,
    source: String,
}

#[derive(Serialize)]
struct ContextBuildPayload {
    prompt: String,
    correlation_id: String,
    n_history: usize,
}

#[derive(Deserialize, Debug)]
struct FragmentPayload<'a> {
    sequence: usize,
    #[serde(borrow)]
    text: Cow<'a, str>,
    is_last: bool,
}

#[derive(Deserialize, Debug)]
struct UserMsgPayload {
    text: String,
    #[serde(default)]
    images: Vec<String>,
    #[serde(default)]
    channel: Option<String>,
}

/// `io.user.speak` et `io.user.speak.draft` ont la même forme.
#[derive(Deserialize, Debug)]
struct TranscriptPayload {
    text: String,
    #[serde(default)]
    speaker: Option<String>,
}

#[derive(Deserialize, Debug)]
struct ProactiveTriggerPayload {
    prompt: String,
    #[serde(default)]
    source: Option<String>,
    #[serde(default)]
    channel: Option<String>,
}

/// Les canaux d'une interaction (NATS_TOPICS.md, `cortex.prompt`). Le canal dit par où le
/// message est arrivé, donc par où la réponse repart : `text` vers les modules texte, `voice`
/// vers les modules voix, `broadcast` vers tous.
const CHANNELS: [&str; 3] = ["text", "voice", "broadcast"];

/// Le canal demandé par le publieur s'il est connu, sinon le canal par défaut du sujet.
fn channel_or(requested: &Option<String>, default: &str) -> String {
    match requested.as_deref() {
        Some(c) if CHANNELS.contains(&c) => c.to_string(),
        _ => default.to_string(),
    }
}

/// Étiquette de traçabilité pour `cortex.interaction.started` : "proactive" si le
/// dispatch vient de `limbic.proactive.trigger`, "user" pour toute autre origine.
fn interaction_source_label(source: &Option<String>) -> String {
    source.clone().unwrap_or_else(|| "user".to_string())
}

/// Text riding alongside a raw-audio `PromptInbound` so the LLM knows who it's
/// hearing (`io_oreilles --discord` mode tags each segment with a speaker name);
/// empty when the audio has no attached identity (local mic).
fn voice_prompt_text(speaker: &Option<String>) -> String {
    speaker
        .as_ref()
        .map(|name| format!("{} said (voice):", name))
        .unwrap_or_default()
}

/// Prompt text for a transcribed voice segment: the transcript, prefixed with the
/// speaker's name when io_oreilles could attribute it (`--discord`); bare transcript
/// for local mic audio, which carries no identity.
fn transcript_prompt_text(speaker: &Option<String>, text: &str) -> String {
    match speaker {
        Some(name) => format!("{name}: {text}"),
        None => text.to_string(),
    }
}

/// L'événement d'une transcription, provisoire (`draft`) ou finale ; `None` si le texte est vide.
/// Les deux passent par ici : le lobe_frontal n'adopte un brouillon que si le final a le même
/// prompt.
fn transcript_event(payload: &TranscriptPayload, draft: bool) -> Option<EventPayload> {
    if payload.text.trim().is_empty() {
        return None;
    }
    Some(EventPayload::PromptInbound {
        text: transcript_prompt_text(&payload.speaker, &payload.text),
        images: vec![],
        audio: None,
        source: None,
        channel: "voice".to_string(),
        origin: "voice",
        draft,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn proactive_source_is_kept_as_is() {
        assert_eq!(interaction_source_label(&Some("proactive".to_string())), "proactive");
    }

    #[test]
    fn absent_source_defaults_to_user() {
        assert_eq!(interaction_source_label(&None), "user");
    }

    #[test]
    fn voice_prompt_text_includes_speaker_name() {
        assert_eq!(voice_prompt_text(&Some("Alice".to_string())), "Alice said (voice):");
    }

    #[test]
    fn voice_prompt_text_empty_without_speaker() {
        assert_eq!(voice_prompt_text(&None), "");
    }

    #[test]
    fn transcript_prompt_text_prefixes_speaker() {
        assert_eq!(
            transcript_prompt_text(&Some("Alice".to_string()), "salut ça va"),
            "Alice: salut ça va"
        );
    }

    #[test]
    fn channel_keeps_a_known_value() {
        assert_eq!(channel_or(&Some("broadcast".to_string()), "text"), "broadcast");
    }

    #[test]
    fn channel_falls_back_on_absent_or_unknown_value() {
        assert_eq!(channel_or(&None, "voice"), "voice");
        assert_eq!(channel_or(&Some("smoke".to_string()), "text"), "text");
    }

    #[test]
    fn transcript_prompt_text_bare_without_speaker() {
        assert_eq!(transcript_prompt_text(&None, "salut ça va"), "salut ça va");
    }

    /// (prompt, channel, origin, pas d'image ni d'audio ni de source, brouillon)
    fn transcript_fields(speaker: Option<&str>, text: &str, draft: bool) -> (String, String, &'static str, bool, bool) {
        let payload = TranscriptPayload { text: text.to_string(), speaker: speaker.map(str::to_string) };
        match transcript_event(&payload, draft) {
            Some(EventPayload::PromptInbound { text, images, audio, source, channel, origin, draft }) => {
                (text, channel, origin, images.is_empty() && audio.is_none() && source.is_none(), draft)
            }
            other => panic!("PromptInbound attendu, reçu {other:?}"),
        }
    }

    #[test]
    fn draft_matches_final_with_and_without_speaker() {
        for (speaker, prompt) in [(Some("Alice"), "Alice: salut ça va"), (None, "salut ça va")] {
            let draft = transcript_fields(speaker, "salut ça va", true);
            let last = transcript_fields(speaker, "salut ça va", false);
            assert_eq!(draft, (prompt.to_string(), "voice".to_string(), "voice", true, true));
            assert_eq!(last, (prompt.to_string(), "voice".to_string(), "voice", true, false));
        }
    }

    #[test]
    fn empty_transcript_gives_nothing() {
        for draft in [true, false] {
            let payload = TranscriptPayload { text: "  \n".to_string(), speaker: Some("Alice".to_string()) };
            assert!(transcript_event(&payload, draft).is_none());
        }
    }
}

// --- Internal Architectural Contracts (The Blueprint) ---

#[derive(Debug, Clone)]
pub struct EventEnvelope {
    pub correlation_id: Uuid,
    pub session_id: String,
    pub timestamp_ms: u128,
    pub payload: EventPayload,
}

#[derive(Debug, Clone)]
pub enum EventPayload {
    /// `draft` : transcription provisoire (`io.user.speak.draft`). Ce n'est pas une interaction.
    PromptInbound { text: String, images: Vec<String>, audio: Option<String>, source: Option<String>, channel: String, origin: &'static str, draft: bool },
    LobeFragment { sequence: usize, text: String, is_last: bool },
    FatalSystemError(String),
}

pub struct SessionContext {
    pub start_time: u128,
    pub total_fragments: usize,
}

pub struct CortexDispatcher {
    pub active_sessions: Arc<dashmap::DashMap<String, SessionContext>>,
    pub nats: Client,
    pub ingestion_tx: mpsc::Sender<EventEnvelope>,
}

#[async_trait::async_trait]
pub trait NeuralRouter {
    async fn ingest_event(&self, event: EventEnvelope);
    async fn flush_session(&self, session_id: &str);
}

impl CortexDispatcher {
    pub fn new(nats: Client, ingestion_tx: mpsc::Sender<EventEnvelope>) -> Self {
        Self {
            active_sessions: Arc::new(dashmap::DashMap::new()),
            nats,
            ingestion_tx,
        }
    }

    #[instrument(skip(self, payload), fields(correlation_id = %correlation_id))]
    pub async fn process_envelope(&self, correlation_id: Uuid, session_id: &str, payload: EventPayload) {
        let timestamp_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis();

        let event = EventEnvelope {
            correlation_id,
            session_id: session_id.to_string(),
            timestamp_ms,
            payload,
        };

        // Inject into the central nervous system (with backpressure via mpsc)
        if let Err(e) = self.ingestion_tx.send(event).await {
            error!("💀 FATAL: Central ingestion queue is completely saturated or dead: {}", e);
        }
    }
}

// --- Dispatcher Worker ---

async fn run_dispatcher_worker(
    mut rx: mpsc::Receiver<EventEnvelope>,
    nats: Client,
    active_sessions: Arc<dashmap::DashMap<String, SessionContext>>,
) {
    info!("🧠 Cortex Dispatcher (Actor) is online and ready for processing.");
    
    while let Some(event) = rx.recv().await {
        let span = tracing::info_span!(
            "dispatch",
            corr = %event.correlation_id,
            session = %event.session_id,
        );
        let _guard = span.enter();

        match event.payload {
            EventPayload::PromptInbound { text, images, audio, source, channel, origin, draft } => {
                info!("📥 Routing inbound prompt (length: {}, images: {}, has_audio: {}, source: {:?}, channel: {}, draft: {})", text.len(), images.len(), audio.is_some(), source, channel, draft);

                // Track session start
                if !draft {
                    active_sessions.insert(event.session_id.clone(), SessionContext {
                        start_time: event.timestamp_ms,
                        total_fragments: 0,
                    });
                }
                let prompt_subject = if draft { "cortex.prompt.draft" } else { "cortex.prompt" };

                let corr_id = event.correlation_id.to_string();

                let prompt_msg = PromptPayload {
                    prompt: text.clone(),
                    images,
                    audio,
                    correlation_id: corr_id.clone(),
                    source: source.clone(),
                    channel,
                    origin,
                };

                let context_msg = ContextBuildPayload {
                    prompt: text,
                    correlation_id: corr_id,
                    n_history: 20,
                };

                // Dispatch parallèle vers le Lobe Frontal ET l'Hippocampe
                let prompt_bytes = serde_json::to_vec(&prompt_msg);
                let context_bytes = serde_json::to_vec(&context_msg);

                match (prompt_bytes, context_bytes) {
                    (Ok(pb), Ok(cb)) => {
                        let (r1, r2) = tokio::join!(
                            nats.publish(prompt_subject, pb.into()),
                            nats.publish("hippocampe.context.build", cb.into())
                        );
                        if let Err(e) = r1 { error!("⚠️ Failed to emit to Lobe Frontal: {}", e); }
                        if let Err(e) = r2 { error!("⚠️ Failed to emit to Hippocampe: {}", e); }
                        info!("📤 Prompt + Context build dispatched in parallel.");

                        // Un brouillon ne démarre pas d'interaction.
                        if !draft {
                            // Signal léger : une interaction démarre, quelle que soit son origine.
                            let interaction_msg = InteractionStartedPayload {
                                correlation_id: event.correlation_id.to_string(),
                                source: interaction_source_label(&source),
                            };
                            match serde_json::to_vec(&interaction_msg) {
                                Ok(ib) => {
                                    if let Err(e) = nats.publish("cortex.interaction.started", ib.into()).await {
                                        error!("⚠️ Failed to emit cortex.interaction.started: {}", e);
                                    }
                                }
                                Err(e) => error!("⚠️ Serialization error (interaction.started): {}", e),
                            }
                        }
                    }
                    (Err(e), _) | (_, Err(e)) => {
                        error!("⚠️ Serialization error: {}", e);
                    }
                }
            }
            EventPayload::LobeFragment { sequence, text, is_last } => {
                // Update session state
                if let Some(mut ctx) = active_sessions.get_mut(&event.session_id) {
                    ctx.total_fragments += 1;
                }

                info!("🧩 Routed fragment n°{} (len: {})", sequence, text.len());

                if is_last {
                    info!("✅ Session {} complete (End of transmission).", event.session_id);
                    // In a more complex setup, we could flush caching or trigger other events here.
                    active_sessions.remove(&event.session_id);
                }
            }
            EventPayload::FatalSystemError(err) => {
                error!("💀 PANIC EVENT within the stream: {}", err);
            }
        }
    }
    
    warn!("Cortex Dispatcher worker loop terminated.");
}

/// Démarre l'acteur et tous les abonnements sur un client NATS connecté ; rend la tâche de l'acteur.
/// Séparé de `main` pour les tests, qui donnent le client d'un faux serveur.
async fn start(nats_client: Client) -> Result<tokio::task::JoinHandle<()>, Box<dyn std::error::Error>> {
    // 3. Backpressure & Rate Limiting (MPSC channel lock-free borné)
    let (tx, rx) = mpsc::channel::<EventEnvelope>(1000); 
    let active_sessions = Arc::new(dashmap::DashMap::new());

    let dispatcher = Arc::new(CortexDispatcher {
        active_sessions: active_sessions.clone(),
        nats: nats_client.clone(),
        ingestion_tx: tx,
    });

    // 4. Spawn Actor Dispatcher
    let nats_clone = nats_client.clone();
    let sessions_clone = active_sessions.clone();
    let dispatcher_handle = tokio::spawn(async move {
        run_dispatcher_worker(rx, nats_clone, sessions_clone).await;
    });

    // 5. Ingestion IO -> Dispatcher
    let mut user_msg_subscriber = nats_client.subscribe("io.user.msg.text").await?;
    let dispatcher_io = dispatcher.clone();
    let _io_handle = tokio::spawn(async move {
        info!("👂 Cortex Ingress Listening on 'io.user.msg.text'...");
        while let Some(msg) = user_msg_subscriber.next().await {
            let (prompt_text, images, channel) = if let Ok(payload) = serde_json::from_slice::<UserMsgPayload>(&msg.payload) {
                (payload.text, payload.images, channel_or(&payload.channel, "text"))
            } else if let Ok(text_slice) = std::str::from_utf8(&msg.payload) {
                (text_slice.to_string(), vec![], "text".to_string())
            } else {
                warn!("⚠️ Ingression Error: Unsupported message format.");
                continue;
            };

            let corr_id = Uuid::new_v4();
            let session_id = "global_session".to_string(); // Extension point: parser depuis metadata nats plus tard

            dispatcher_io.process_envelope(
                corr_id,
                &session_id,
                EventPayload::PromptInbound { text: prompt_text, images, audio: None, source: None, channel, origin: "text", draft: false }
            ).await;
        }
    });

    // 5a. Ingestion Déclencheur Proactif (Limbic) -> Dispatcher
    let mut proactive_subscriber = nats_client.subscribe("limbic.proactive.trigger").await?;
    let dispatcher_proactive = dispatcher.clone();
    let _proactive_handle = tokio::spawn(async move {
        info!("👂 Cortex Ingress Listening on 'limbic.proactive.trigger'...");
        while let Some(msg) = proactive_subscriber.next().await {
            let (prompt_text, trigger_source, channel) = if let Ok(payload) = serde_json::from_slice::<ProactiveTriggerPayload>(&msg.payload) {
                // Le déclencheur exige un salon vocal occupé (io.presence.discord_voice) : Aletheia parle.
                (payload.prompt, payload.source, channel_or(&payload.channel, "voice"))
            } else if let Ok(text_slice) = std::str::from_utf8(&msg.payload) {
                (text_slice.to_string(), None, "voice".to_string())
            } else {
                warn!("⚠️ Ingression Error: Unsupported proactive trigger format.");
                continue;
            };

            let corr_id = Uuid::new_v4();
            let session_id = "global_session".to_string();

            dispatcher_proactive.process_envelope(
                corr_id,
                &session_id,
                EventPayload::PromptInbound {
                    text: prompt_text,
                    images: vec![],
                    audio: None,
                    source: Some(trigger_source.unwrap_or_else(|| "proactive".to_string())),
                    channel,
                    origin: "voice",
                    draft: false,
                }
            ).await;
        }
    });

    // 5b. Ingestion Parole transcrite (brouillon et final) -> Dispatcher
    // Un seul abonnement pour les deux sujets : avec deux tâches, un brouillon pourrait passer
    // après son final. `io.user.>` est le seul joker qui couvre les deux.
    let mut speak_subscriber = nats_client.subscribe("io.user.>").await?;
    let dispatcher_speak = dispatcher.clone();
    let _speak_handle = tokio::spawn(async move {
        info!("👂 Cortex Ingress Listening on 'io.user.speak' and 'io.user.speak.draft'...");
        while let Some(msg) = speak_subscriber.next().await {
            let draft = match msg.subject.as_str() {
                "io.user.speak" => false,
                "io.user.speak.draft" => true,
                _ => continue,
            };
            if let Ok(payload) = serde_json::from_slice::<TranscriptPayload>(&msg.payload) {
                if let Some(event) = transcript_event(&payload, draft) {
                    dispatcher_speak.process_envelope(Uuid::new_v4(), "global_session", event).await;
                }
            } else {
                warn!("⚠️ Ingression Error: Unsupported transcription format.");
            }
        }
    });

    // 5c. Ingestion Raw Audio -> Dispatcher
    let mut raw_audio_subscriber = nats_client.subscribe("io.user.speak.raw").await?;
    let dispatcher_audio = dispatcher.clone();
    let _audio_handle = tokio::spawn(async move {
        #[derive(Deserialize)]
        struct RawAudioPayload {
            audio: String,
            #[serde(default)]
            _format: String,
            #[serde(default)]
            speaker: Option<String>,
        }

        info!("👂 Cortex Ingress Listening on 'io.user.speak.raw'...");
        while let Some(msg) = raw_audio_subscriber.next().await {
            if let Ok(payload) = serde_json::from_slice::<RawAudioPayload>(&msg.payload) {
                let corr_id = Uuid::new_v4();
                let session_id = "global_session".to_string();
                let text = voice_prompt_text(&payload.speaker);

                dispatcher_audio.process_envelope(
                    corr_id,
                    &session_id,
                    EventPayload::PromptInbound {
                        text,
                        images: vec![],
                        audio: Some(payload.audio),
                        source: None,
                        channel: "voice".to_string(),
                        origin: "voice",
                        draft: false,
                    }
                ).await;
            } else {
                warn!("⚠️ Ingression Error: Unsupported raw audio format.");
            }
        }
    });

    // 6. Ingestion Lobe -> Dispatcher
    let mut lobe_subscriber = nats_client.subscribe("lobe.fragment_stream").await?;
    let dispatcher_lobe = dispatcher.clone();
    let _lobe_handle = tokio::spawn(async move {
        info!("👂 Cortex Egress Listening on 'lobe.fragment_stream'...");
        while let Some(msg) = lobe_subscriber.next().await {
            match serde_json::from_slice::<FragmentPayload>(&msg.payload) {
                Ok(fragment) => {
                    let corr_id = Uuid::new_v4();
                    let session_id = "global_session".to_string(); 
                    
                    dispatcher_lobe.process_envelope(
                        corr_id,
                        &session_id,
                        EventPayload::LobeFragment {
                            sequence: fragment.sequence,
                            text: fragment.text.to_string(),
                            is_last: fragment.is_last,
                        }
                    ).await;
                },
                Err(e) => {
                    let err_msg = format!("JSON Parsing Failed: {}", e);
                    let corr_id = Uuid::new_v4();
                    dispatcher_lobe.process_envelope(
                        corr_id,
                        "system",
                        EventPayload::FatalSystemError(err_msg)
                    ).await;
                }
            }
        }
    });

    Ok(dispatcher_handle)
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    // 1. Initialiser le tracing (Observabilité industrielle)
    let subscriber = FmtSubscriber::builder()
        .with_max_level(Level::INFO)
        .finish();
    tracing::subscriber::set_global_default(subscriber).expect("tracing init failed");

    info!("🚀 Initializing Cortex Hub Runtime (Chaos Optimized)...");

    // 2. NATS Connection (Résilience implicite via loop interne)
    let nats_client = async_nats::ConnectOptions::new()
        .name("cortex")
        .connect("nats://localhost:4222")
        .await?;
    info!("✅ Cortex connected to the NATS nervous system.");

    let dispatcher_handle = start(nats_client.clone()).await?;

    // 7. Graceful Shutdown
    tokio::signal::ctrl_c().await?;
    info!("🛑 SIGINT/CTRL+C received. Commencing graceful shutdown of Cortex...");
    
    info!("Draining pipelines...");
    let _ = nats_client.flush().await; // Attendre que NATS écoule les queues
    
    dispatcher_handle.abort(); // Tuer l'acteur
    info!("📴 Cortex Hub safely powered down.");
    
    Ok(())
}

/// Le contrat du bus, de bout en bout : un message entre par un sujet, on regarde ce qui sort.
#[cfg(test)]
mod bus_tests {
    use super::*;
    use serde_json::{json, Value};
    use std::{sync::Mutex, time::Duration};
    use tokio::{
        io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
        net::TcpListener,
        sync::watch,
    };

    /// Un faux serveur NATS sur un port libre. Jamais `localhost:4222` : sur la machine de
    /// production, un message de test y ferait parler Aletheia et entrerait dans sa mémoire.
    struct FakeBus {
        client: Client,
        out: mpsc::UnboundedSender<Vec<u8>>,
        subscriptions: Arc<Mutex<Vec<(String, String)>>>, // (sujet, sid)
        count: watch::Receiver<usize>,
        published: mpsc::UnboundedReceiver<(String, Value)>,
    }

    impl FakeBus {
        async fn new() -> Self {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let address = listener.local_addr().unwrap();
            let (out, mut to_write) = mpsc::unbounded_channel::<Vec<u8>>();
            let (publish, published) = mpsc::unbounded_channel();
            let (counter, count) = watch::channel(0);
            let subscriptions = Arc::new(Mutex::new(Vec::new()));
            let (replies, subs) = (out.clone(), subscriptions.clone());
            tokio::spawn(async move {
                let (read, mut write) = listener.accept().await.unwrap().0.into_split();
                let info = json!({"server_id": "test", "server_name": "test", "version": "2.10.0", "go": "",
                                  "host": "127.0.0.1", "port": address.port(), "headers": true,
                                  "max_payload": 1_048_576, "proto": 1});
                write.write_all(format!("INFO {info}\r\n").as_bytes()).await.unwrap();
                tokio::spawn(async move {
                    while let Some(bytes) = to_write.recv().await {
                        if write.write_all(&bytes).await.is_err() { break; }
                    }
                });
                let (mut read, mut line) = (BufReader::new(read), String::new());
                while read.read_line(&mut line).await.unwrap_or(0) > 0 {
                    let words: Vec<&str> = line.split_whitespace().collect();
                    match words.first().copied() {
                        Some("PING") => { let _ = replies.send(b"PONG\r\n".to_vec()); }
                        Some("SUB") => {
                            let mut subs = subs.lock().unwrap();
                            subs.push((words[1].to_string(), words[words.len() - 1].to_string()));
                            counter.send_replace(subs.len());
                        }
                        Some("PUB") => {
                            let mut body = vec![0; words[words.len() - 1].parse::<usize>().unwrap() + 2];
                            read.read_exact(&mut body).await.unwrap();
                            body.truncate(body.len() - 2);
                            let _ = publish.send((words[1].to_string(), serde_json::from_slice(&body).unwrap()));
                        }
                        _ => {}
                    }
                    line.clear();
                }
            });
            let client = async_nats::connect(address.to_string()).await.unwrap();
            Self { client, out, subscriptions, count, published }
        }

        /// Un cortex complet, ses cinq abonnements en place.
        async fn with_cortex() -> Self {
            let mut bus = Self::new().await;
            start(bus.client.clone()).await.unwrap();
            tokio::time::timeout(Duration::from_secs(5), bus.count.wait_for(|n| *n == 5)).await
                .expect("le cortex s'abonne à cinq sujets").unwrap();
            bus
        }

        fn deliver(&self, subject: &str, body: impl AsRef<[u8]>) {
            let body = body.as_ref();
            for (pattern, sid) in self.subscriptions.lock().unwrap().iter() {
                if pattern == subject || pattern.strip_suffix('>').is_some_and(|p| subject.starts_with(p)) {
                    let mut message = format!("MSG {subject} {sid} {}\r\n", body.len()).into_bytes();
                    message.extend_from_slice(body);
                    message.extend_from_slice(b"\r\n");
                    self.out.send(message).unwrap();
                }
            }
        }

        async fn next(&mut self) -> (String, Value) {
            tokio::time::timeout(Duration::from_secs(5), self.published.recv()).await
                .expect("une publication attendue").unwrap()
        }

        /// Les trois publications d'une interaction : (prompt, contexte, interaction).
        async fn interaction(&mut self) -> (Value, Value, Value) {
            let mut found = std::collections::HashMap::new();
            for _ in 0..3 {
                let (subject, body) = self.next().await;
                found.insert(subject, body);
            }
            (found.remove("cortex.prompt").unwrap(), found.remove("hippocampe.context.build").unwrap(),
             found.remove("cortex.interaction.started").unwrap())
        }
    }

    #[tokio::test]
    async fn a_text_message_asks_for_the_answer_and_its_context_with_one_correlation_id() {
        let mut bus = FakeBus::with_cortex().await;
        bus.deliver("io.user.msg.text", r#"{"text": "Milo: salut"}"#);
        let (prompt, context, started) = bus.interaction().await;
        let id = prompt["correlation_id"].as_str().unwrap();
        assert!(Uuid::parse_str(id).is_ok());
        // Ni `images`, ni `audio`, ni `source` : les champs vides ne partent pas.
        assert_eq!(prompt, json!({"prompt": "Milo: salut", "correlation_id": id, "channel": "text", "origin": "text"}));
        assert_eq!(context, json!({"prompt": "Milo: salut", "correlation_id": id, "n_history": 20}));
        assert_eq!(started, json!({"correlation_id": id, "source": "user"}));
    }

    #[tokio::test]
    async fn a_text_message_keeps_its_images_and_the_channel_it_asks_for() {
        let mut bus = FakeBus::with_cortex().await;
        bus.deliver("io.user.msg.text", r#"{"text": "regarde", "images": ["https://x/a.png"], "channel": "broadcast"}"#);
        let (prompt, ..) = bus.interaction().await;
        assert_eq!(prompt["images"], json!(["https://x/a.png"]));
        assert_eq!((&prompt["channel"], &prompt["origin"]), (&json!("broadcast"), &json!("text")));
    }

    #[tokio::test]
    async fn a_text_message_that_is_not_json_is_the_prompt_itself() {
        let mut bus = FakeBus::with_cortex().await;
        bus.deliver("io.user.msg.text", "salut");
        assert_eq!(bus.interaction().await.0["prompt"], "salut");
    }

    #[tokio::test]
    async fn a_draft_starts_no_interaction_and_its_final_has_the_same_prompt() {
        let mut bus = FakeBus::with_cortex().await;
        let transcript = r#"{"text": "salut ça va", "speaker": "Alice"}"#;
        bus.deliver("io.user.speak.draft", transcript);
        bus.deliver("io.user.speak", transcript);

        let (subject, draft) = bus.next().await;
        assert_eq!(subject, "cortex.prompt.draft");
        let (subject, context) = bus.next().await;
        assert_eq!(subject, "hippocampe.context.build");
        assert_eq!(context["correlation_id"], draft["correlation_id"]);
        // La publication suivante appartient au final : le brouillon n'a rien annoncé d'autre.
        let (last, _, started) = bus.interaction().await;
        for prompt in [&draft, &last] {
            assert_eq!(prompt["prompt"], "Alice: salut ça va");
            assert_eq!((&prompt["channel"], &prompt["origin"]), (&json!("voice"), &json!("voice")));
        }
        assert_ne!(draft["correlation_id"], last["correlation_id"]);
        assert_eq!(started["correlation_id"], last["correlation_id"]);
    }

    #[tokio::test]
    async fn a_proactive_trigger_is_spoken_and_keeps_its_source() {
        let mut bus = FakeBus::with_cortex().await;
        bus.deliver("limbic.proactive.trigger", r#"{"prompt": "Parle du chat."}"#);
        let (prompt, _, started) = bus.interaction().await;
        assert_eq!((&prompt["channel"], &prompt["source"]), (&json!("voice"), &json!("proactive")));
        assert_eq!(started["source"], "proactive");
    }

    #[tokio::test]
    async fn raw_audio_goes_through_with_the_name_of_the_speaker() {
        let mut bus = FakeBus::with_cortex().await;
        bus.deliver("io.user.speak.raw", r#"{"audio": "UklGRg==", "speaker": "Alice"}"#);
        let (prompt, ..) = bus.interaction().await;
        assert_eq!((&prompt["prompt"], &prompt["audio"]), (&json!("Alice said (voice):"), &json!("UklGRg==")));
        assert_eq!(prompt["channel"], "voice");
    }

    #[tokio::test]
    async fn a_bad_message_is_dropped_and_the_next_one_still_passes() {
        let mut bus = FakeBus::with_cortex().await;
        for (subject, body) in [("io.user.speak", "pas du json"), ("io.user.speak", r#"{"text": "  "}"#),
                                ("io.user.speak.raw", "{}"), ("lobe.fragment_stream", "{"),
                                ("io.user.inconnu", r#"{"text": "x"}"#)] {
            bus.deliver(subject, body);
        }
        bus.deliver("io.user.speak", r#"{"text": "toujours là"}"#);
        assert_eq!(bus.interaction().await.0["prompt"], "toujours là");
    }

    #[tokio::test]
    async fn a_session_opens_on_a_prompt_and_closes_on_the_last_fragment() {
        let prompt = |draft| EventPayload::PromptInbound {
            text: "salut".into(), images: vec![], audio: None, source: None,
            channel: "voice".into(), origin: "voice", draft,
        };
        let fragment = |is_last| EventPayload::LobeFragment { sequence: 0, text: "Oui.".into(), is_last };
        for (events, open, fragments) in [
            (vec![prompt(true)], false, 0), // un brouillon n'est pas une interaction
            (vec![prompt(false)], true, 0),
            (vec![prompt(false), fragment(false)], true, 1),
            (vec![prompt(false), fragment(false), fragment(true)], false, 0),
            (vec![fragment(true)], false, 0), // une réponse sans session connue
        ] {
            let bus = FakeBus::new().await;
            let (tx, rx) = mpsc::channel(10);
            let dispatcher = CortexDispatcher::new(bus.client.clone(), tx);
            let sessions = dispatcher.active_sessions.clone();
            for event in events {
                dispatcher.process_envelope(Uuid::new_v4(), "s", event).await;
            }
            drop(dispatcher); // ferme la file : l'acteur la vide, puis s'arrête
            run_dispatcher_worker(rx, bus.client.clone(), sessions.clone()).await;
            assert_eq!(sessions.contains_key("s"), open);
            assert_eq!(sessions.get("s").map_or(0, |s| s.total_fragments), fragments);
        }
    }
}
