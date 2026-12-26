# CLAUDE.md

This file gives guidance to Claude Code (claude.ai/code) for work in this repository.

Write all documentation in this repository in ASD-STE100 Simplified Technical English: simple
present tense, active voice, short sentences, one instruction per sentence, and the same word for
the same thing.

## Project overview

Aletheia (internal codename "Nexus-V") is an autonomous, real-time virtual entity (a VTuber). It
hears, sees, thinks, remembers and speaks. It is an event-driven microservice system. The services
never block each other: the I/O services publish events and react when the results become
available.

This is a hard real-time system. The targets are a time to first audio below 300 ms, and an LLM time
to first token below 200 ms, on consumer hardware. Measure each latency-sensitive change with
`services/benchmark`. Do not measure by hand. See `docs/audits/pipeline-latency-2026-12-25.md` for
the measured latency and its limits.

The services communicate only through a central **NATS** bus. It is fire-and-forget publish and
subscribe, plus request-reply for three topics (`hippocampe.rag.query`, `hippocampe.rag.add`,
`lobe.topic.generate`). There is no direct call between two services.

Read `NATS_TOPICS.md` for the full topic and payload contract, and `PROMPTING.md` for the XML schema
of the system prompt, before you change a flow between services. `CONCEPT.md` gives the architecture
reasons.

## Architecture

The services are in `services/<name>`. Their names come from a brain metaphor.

- **cortex** (`services/cortex`, Rust) — the central orchestrator and router. It subscribes to the
  ingress topics (`io.user.msg.text`, `io.user.speak`, `io.user.speak.raw`,
  `limbic.proactive.trigger`), dispatches `cortex.prompt` and `hippocampe.context.build` in
  parallel, publishes `cortex.interaction.started`, and tracks the sessions with `correlation_id`
  and `session_id`. It also listens to `lobe.fragment_stream` to close a session. The sessions are
  in memory only. From `io.user.speak.draft`, it dispatches `cortex.prompt.draft` and
  `hippocampe.context.build`. A draft is not an interaction.
- **lobe_frontal** (`services/lobe_frontal`, Python) — the LLM engine. It waits for
  `hippocampe.context.ready` before the inference. It builds the XML system prompt with
  `src/prompt_builder.py`. It cuts the answer at punctuation marks and streams the fragments on
  `lobe.fragment_stream`. It controls the function calling (`save_to_memory`, `get_from_memory`,
  `stay_silent`, `set_mood`, and `play_sound` while `io_voix` announces its soundboard). It answers
  `lobe.topic.generate` for the proactivity of `limbic`.
  It answers one message at a time, from a queue where **the last message wins**: the messages that
  arrive while it is busy wait; when it is free, it answers the last user message only and writes
  the others to the history with no answer. It stays busy until Aletheia stops speaking
  (`io.voice.speak.end` with `is_last`). A proactive prompt gives its place to a user message, and a
  proactive prompt that waited is dropped. `src/turn_queue.py` holds the choice; `NATS_TOPICS.md`
  (`cortex.prompt`) gives the rules. Each message has a **channel** (`text`, `voice` or
  `broadcast`), and the answer goes back by the same channel: a voice answer never goes to the text
  modules, and a text answer is never spoken. `src/channels.py` holds the rule, and
  `NATS_TOPICS.md` ("Channels") gives the contract. The system prompt explains the channel tags
  (`<channels>`) and the 2D avatar (`<avatar>`): see `PROMPTING.md`. An
  embedded Textual TUI (`tui.py`) shows the prompt, the output and the tool activity. The persona,
  the knowledge and the user data are Markdown files in `config/` (`PERSONA.md`, `MEMORY.md`,
  `USER.md`). An edit changes the behavior with no code change and with no restart:
  `PromptBuilder` compares the date of each file before each prompt, and it reads the file again
  only when the date changes. The `Config` tab of `services/terminal` edits the three files.
  On `cortex.prompt.draft`, it starts the inference before the turn of speech ends, with no side
  effect. It uses the result only when the final `cortex.prompt` has the same text
  (`src/draft_turn.py`). When the draft calls `get_from_memory` or `set_mood`, it also starts the
  second inference: it reads the memory, but the mood changes only in the real turn. Between two turns, it warms the prompt cache of llama-server
  (`src/cache_warmer.py`).
  - The inference goes to a local llama.cpp server through `OpenAI/interface.py`. `main.py` selects
    this interface at import time. The `Groq/` and `Mistral/` interfaces and the `INTERFACE`
    environment variable are not connected. This is a decision, not a defect: see
    `docs/adr/0002-lobe-frontal-stays-llama-cpp-only.md`. Do not "repair" it.
  - `eval/` is an isolated multi-model bench. It speaks HTTP directly to `llama-server`. It does not
    use NATS. Run it on an idle GPU. Run `python eval/dump_history.py` first, or the bench measures
    the `froid` scenario only.
  - `synth/` is an offline generator of synthetic training data for a student model (LFM3-1.7B).
    It does not use NATS. It uses `PromptBuilder` and copies the tool loop, the queue, the
    history and the old RAG (`all-MiniLM-L6-v2`, threshold 0.5) of the production: the production
    now uses EmbeddingGemma 2, see `docs/adr/0008`. Gemma 4 12B on vLLM
    (`127.0.0.1:8000`) plays Aletheia and the regular users of `synth/personas.json`. The teacher
    gets a reflection protocol: a short French reflection before each answer and each tool call.
    The protocol never goes into the samples; the reflection goes into `reasoning_content`. The
    native thinking of Gemma does not follow the protocol, thus it is off. Each turn of Aletheia
    gives one sample in `synth/out/*.jsonl`. `synth/out/stats.json` gives the counters of the run.
    `synth/out/memory_bank.json` is the memory of the generator: the real memories, the past
    `save_to_memory` calls, the facts of the system prompt and memories that Gemma writes.
    `python -m synth.to_sft` keeps the samples with no reject, in the format of LFM3.
- **hippocampe** (`services/hippocampe`, Python) — the memory. PostgreSQL (`database.py`) keeps the
  conversation history. Qdrant (`rag_manager.py`) keeps the vector memory. The RAG recall is
  **passive**: it runs automatically for each `hippocampe.context.build` request, in parallel with
  the history read, and goes into the `<recall>` section of the prompt. It runs only when the prompt
  is not empty, thus a voice-only message skips it. `get_from_memory` and `save_to_memory` stay
  available as active LLM tools. The encoder is EmbeddingGemma 2 (Q8_0, 768 dimensions), served on
  the GPU by `llama-server-embed` (port 8082); `embedder.py` adds the task prefixes. The collection
  is `aletheia_memory_eg2_768`. The start stops when the encoder is absent or when a dimension does
  not match. `migrate_embeddings.py` encodes the memories again after a change of model. See
  `docs/adr/0008-embeddinggemma-2-par-llama-server.md`. This service has its own
  `docker-compose.yml` for PostgreSQL and Qdrant. The root file starts NATS only.
- **limbic** (`services/limbic`, Python) — the mood and the proactivity. It owns the mood state
  (`limbic.mood.set` in, `limbic.mood.update` out, with a decay to a neutral baseline). It holds a
  boredom gauge that starts a proactive interaction (`limbic.proactive.trigger`) behind a presence
  gate and a time gate. It asks the lobe_frontal for the subject.
- **io_oreilles** (Rust) — STT: microphone capture → Silero VAD → transcribe.cpp (ggml) and
  Parakeet TDT 0.6B v3 → `io.user.speak`. The model is the GGUF in Q8_0
  (`model/parakeet-tdt-0.6b-v3/`). It replaced Nemotron 3.5 ASR: on real Discord speech, it gives
  a third of the errors (see the README of the service). The service transcribes each VAD segment
  on the offline path. During a pause of an open turn, it also publishes `io.user.speak.draft`.
  The default language is `fr-FR`, and the service adapts it to the table of
  the model (`fr` for Parakeet). `config/VOCABULARY.txt` holds the words that the model must
  recognize (one term on each line, `!` after a term that is near a common word). The service
  reads it again when it changes, and the `Config` tab of `services/terminal` edits it. With `--discord`, it processes the per-speaker PCM audio from `io_discord` instead
  of the local microphone, with one VAD pipeline for each speaker. A speaker with no frame for 1 s
  has left: the service closes the open turn of that speaker and publishes it. The GPU build
  (`--features cuda`) is necessary for real-time speech.
  `src/bin/bench_stt.rs` measures the STT alone. See `docs/audits/io_oreilles-2026-09-07.md`.
- **io_voix** (Python) — TTS with Audio8 TTS Preview 0.6B on the GPU (torch, INT8 weight-only). It
  consumes `lobe.fragment_stream`. It publishes the audio on `io.voice.speak.audio`, and the time
  references on `io.voice.speak.start` and `.end` only when it plays the sound itself: with
  `MUTE_LOCAL_PLAYBACK` (the `discord` profile), `io_discord` plays it and publishes them. With
  `MUTE_LOCAL_PLAYBACK`, it also publishes each chunk on `io.voice.speak.chunk`. It
  downloads the model (approximately 1.3 GB)
  into `models/audio8-tts-0.6b/` at the first start. The model is autoregressive, thus `engine.py`
  gives the audio of one fragment in chunks. The first chunk is short, and the next chunks become
  longer, up to a fixed size. The measured time to first audio of the service is 36 ms. The
  real-time factor is approximately 0.2. The GPU is necessary, and the CUDA graphs of
  `engine.py` are necessary too: without them the real-time factor is 2.2 and the service holds no
  target. The service handles one fragment at a time, because the KV caches and the captured graphs
  are shared. The output is 44.1 kHz. The voice comes from a reference recording (`A8_VOICE_WAV`,
  `A8_VOICE_TEXT`), because Audio8 has no voice presets. Without a reference the model
  invents a new voice for each fragment: give one.
  It owns the **soundboard** (`soundboard.py`): `config/SOUNDBOARD.toml` declares the sounds, and
  `sounds/` holds the files (not in git). It reads the file again when it changes, and it announces
  the enabled sounds on `io.voice.soundboard.state` every 5 s. The lobe_frontal offers the
  `play_sound` tool only while this announcement lives. A sound is a fragment with a `sound` field:
  it keeps its place between two sentences. See `docs/adr/0012`.
- **io_discord** (Python) — the Discord gateway (`bot.py`, cogs in `cogs/`). It bridges Discord and
  `io.user.msg.text` / `lobe.fragment_stream`. It also streams the voice audio in the two
  directions, publishes the voice presence, and holds an independent bets function. It publishes
  `io.voice.speak.start` and `.end` around its own playback of Aletheia's voice. It plays
  `io.voice.speak.chunk` as the chunks arrive, with no `ffmpeg`.
- **io_text** — a terminal CLI that injects `io.user.msg.text` events. It is a multi-line editor
  with the `:w`, `:q` and `:c` commands.
- **benchmark** (`services/benchmark`) — it subscribes passively to NATS with an event graph
  (`graphs/E2E.json`, `graphs/T2T.json`) and rebuilds the end-to-end latency of a message. It
  matches the events to a request with the `correlation_id`, thus two requests that overlap do not
  mix.
- **terminal** (`services/terminal`, Python) — the local control panel. A **daemon** (aiohttp) owns
  the processes of the other services and serves a **console** (Preact, no build step) on
  `127.0.0.1:7420`. It starts, stops, rebuilds and monitors each service, and it keeps a buffer of
  2000 log lines for each one in memory. `services.toml` is the manifest: it declares the command,
  the group, the start order, the named profiles and the text files that the `Config` tab edits.
  The console has five tabs: `Services`, `Chat`, `Avatar`, `Kanban` and `Config`. The `Services`
  tab opens on a scene: Aletheia in the middle, drawn by a light copy of the engine of
  `../2D_Aletheia` (`portrait.py`, `docs/adr/0011`), and the services around her. A new service needs
  a role, an organ and a silk in `web/organs.js`. The `Config` tab writes the
  three prompt files of `lobe_frontal`, and it has one switch for each sound of `SOUNDBOARD.toml`. The `Kanban` tab has two boards: `Tickets` reads and writes
  the `tickets/` folder, and `Issues` reads the GitHub issues through `gh`. Some manifest entries
  come in pairs that must never run together, because they share a device or a port:
  `io_oreilles` / `io_oreilles_discord`, `io_voix` / `io_voix_muet`, `io_yeux` / `io_yeux_lfm`, and the six entries `llama-server`,
  `llama-server-qwen`, `llama-server-bonsai`, `llama-server-luth`, `llama-server-aletheia`, `llama-server-aletheia-qwen` and `llama-server-aletheia-qwen-dpo` (port 8080). `llama-server-embed` (port 8082, GPU) serves the
  embeddings of the hippocampe and runs with all of them. `llama-server-lfm3-vl` (port 8081) runs with
  `llama-server-luth`, `llama-server-aletheia` or `llama-server-aletheia-qwen` and serves `io_yeux_lfm`. `llama-server-aletheia` serves the
  LFM3 1.7B model with the Aletheia LoRA, `llama-server-aletheia-qwen` the Qwen3.5 4B model with the Aletheia LoRA (QAT Q4_K_M), `llama-server-aletheia-qwen-dpo` the same after DPO (candidate): set `TEMPERATURE=0.1` in the `.env` of `lobe_frontal` for them. The key `takes` of
  `services.toml` names the shared device, and the daemon refuses to start a service while another
  one holds it. `tests/test_terminal.py` checks the profiles against these groups. The daemon kills every service when it
  stops, and it never restarts a crashed one. It reads the bus figures through the monitoring
  endpoint of NATS (`/varz`, `/connz`), never through a subscription. A `Chat` tab does the work of
  `io_text` from the browser: it is the only part that touches the bus, and it uses two topics only
  (`io.user.msg.text` out, `lobe.fragment_stream` in). See
  `docs/adr/0003-terminal-superviseur-de-processus-local.md` and
  `docs/adr/0004-le-terminal-publie-et-ecoute-un-seul-sujet.md`.
- **io_yeux** (`services/io_yeux`, Python) — the vision of the screen. It captures the active
  screen once each second through the KWin D-Bus interface `ScreenShot2`, in memory only. It
  compares a 160×90 grayscale copy with the reference, which is the capture of the last successful
  observation. Above the threshold, it sends the screen (JPEG, 1920×1080) to `llama-server` with a
  fixed `json_schema`, and it publishes the description on `io.vision.state`. The `lobe_frontal`
  injects the last state in a `<vision>` block at the start of the last user message, not in the
  system prompt, to keep the prefix cache. No image goes into the conversation. During an
  interaction, the service makes no observation, because `llama-server` runs with `--parallel 1`.
  The service operates on KDE Plasma only, and it is in no profile of `services/terminal`. See
  `docs/adr/0006-io-yeux-capture-par-kwin-screenshot2.md`.
- **io_visage** — The 2D avatar. Its code is in the sibling repository `../2D_Aletheia`, and
  `services/io_visage/` holds its README only. It shows the mood, the lip-sync of the voice and a
  listening posture. It publishes nothing. See `docs/adr/0007-io-visage-vit-dans-2d-aletheia.md`.
- **io_chat** — Twitch and YouTube chat aggregation. It contains a README file only. There is no
  source code.

Each service starts independently. Each one has its own `requirements.txt` (Python) or `Cargo.toml`
(Rust). There is no shared build system and no workspace.

## Commands

The `terminal` service starts and stops everything else from one web page. Prefer it to the manual
commands below:

```bash
cd services/terminal && ../../venv/bin/python main.py   # then open http://127.0.0.1:7420
```

It owns the processes it starts, thus it kills every service when you stop it.

Start the event bus. All the other services need it:

```bash
docker compose up -d          # NATS: 4222 (clients), 8222 (monitoring)
```

Start the datastores of the hippocampe:

```bash
cd services/hippocampe && docker compose up -d   # PostgreSQL 5432, Qdrant 6333/6334
```

Start a Python service. Each one has its own `requirements.txt`, but in practice they all run
from the single virtual environment at the root, `venv/`, which holds every dependency:

```bash
cd services/<name>
pip install -r requirements.txt
python main.py     # bot.py for io_discord
```

Start a Rust service:

```bash
cd services/cortex        # or services/io_oreilles
cargo run --release
```

Run the benchmark on a live pipeline (NATS and the services must operate):

```bash
cd services/benchmark
pip install -r requirements.txt
python main.py                       # default graph: graphs/E2E.json
python main.py /path/to/graph.json   # a different event graph
```

Stop everything:

```bash
docker compose down
```

### Tests

There is no repository-level test runner, no linter and no formatter. Each service has its own
tests. They need no bus, no database, no model and no GPU. The Rust tests are in `src/`. The tests of
the `cortex` start their own fake NATS server on a free port. A test must never connect to
`localhost:4222`: on the machine of production, that is the live bus.

`.github/workflows/ci.yml` runs all the tests on each push to `main` and on each pull request. It
installs each service from its own `requirements.txt`: add each new import there, because `venv/`
hides a missing package.

```bash
cd services/<name> && pytest tests/     # benchmark, hippocampe, io_discord, io_text, io_voix, io_yeux, limbic, lobe_frontal
cd services/cortex && cargo test        # cortex (also io_oreilles)
cd services/terminal && ../../venv/bin/python -m pytest tests/   # terminal
```

### Key environment variables

Each service reads its own `.env` file. The Python services use `python-dotenv`.

**Important:** only `benchmark`, `io_oreilles`, `io_yeux` and `limbic` read `NATS_URL`. The other services have
the address `nats://localhost:4222` in their source code.

- lobe_frontal: `LLM_MODEL`, `TEMPERATURE`, `TOP_P`, `REASONING_EFFORT`, `MAX_CONCURRENT_INFERENCE`,
  `FLOOR_MAX_WAIT_SECONDS` (15 s by default: the maximum wait for the free floor),
  `BROADCAST_OUTPUT` (false by default: each answer goes to all the modules when true),
  `LLM_CACHE_WARMUP` (true by default: the cache warm-up between turns), `LLM_DRAFT_TURNS` (true by
  default: the inference on `cortex.prompt.draft`).
  Keep `MAX_CONCURRENT_INFERENCE` at 1: llama-server runs with `--parallel 1`, and the value 2 lets
  a `lobe.topic.generate` run during a turn.
- hippocampe: `POSTGRES_URL`, `QDRANT_URL`, `QDRANT_PORT`, `QDRANT_GRPC_PORT` (6334),
  `RAG_SCORE_THRESHOLD` (0.75), `RAG_ACTIVE_SCORE_THRESHOLD` (0.3), `RAG_COLLECTION`, `EMBED_URL`,
  `EMBED_DIM`, `EMBED_TIMEOUT_SECONDS`. The
  `export_data.py` and `import_data.py` scripts read `POSTGRES_HOST`, `POSTGRES_PORT`,
  `POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB` instead of `POSTGRES_URL`.
- limbic: `MOOD_DECAY_RATE`, `TICK_INTERVAL_SECONDS`, `BOREDOM_INCREMENT_RATE`, `BOREDOM_THRESHOLD`,
  `PROACTIVE_GATE_START_HOUR`, `PROACTIVE_GATE_END_HOUR`
- io_discord: `DISCORD_TOKEN`, `DISCORD_USER_ID`, `DISCORD_GUILD_ID`, `TEXT_CHANNEL_ID`,
  `COMMAND_PREFIX`
- io_voix: `A8_QUANT`, `A8_VOICE_WAV`, `A8_VOICE_TEXT`, `A8_CHUNK_SCHEDULE`, `A8_MODEL_DIR`,
  `A8_TEMPERATURE`, `A8_TOP_P`, `A8_TOP_K`, `A8_MAX_FRAMES`, `MUTE_LOCAL_PLAYBACK`
- io_oreilles: `STT_LANGUAGE`, `STT_MODEL_PATH`, `STT_VOCABULARY_PATH`, `RAW_AUDIO`, `ORT_DYLIB_PATH`,
  `STT_DRAFT_SILENCE_MS` (192 by default, 0 disables the drafts)
- io_yeux: `IO_YEUX_SCREEN`, `IO_YEUX_CAPTURE_FPS`, `IO_YEUX_CHANGE_THRESHOLD`,
  `IO_YEUX_HEARTBEAT_SECONDS`, `IO_YEUX_IDENTICAL_THRESHOLD`, `IO_YEUX_MAX_TOKENS`,
  `IO_YEUX_REASONING_BUDGET`, `IO_YEUX_LLAMA_URL`, `IO_YEUX_DEBUG_DIR`

## Work between services

The services interact only through NATS. When you change a payload or add a topic:

1. Update `NATS_TOPICS.md` to keep the contract correct.
2. Update each publisher and each subscriber of that topic. Use `grep` on the topic name in
   `services/`, because there is no shared schema package between Rust and Python.
3. Keep the `correlation_id`. The benchmark service and the session tracking of the cortex use it to
   rebuild the life cycle of a request.

## Repository rules

This repository is public. Do not commit real conversation data. The history dumps of the eval bench
(`services/lobe_frontal/eval/fixtures/`) and the measurement results
(`services/lobe_frontal/eval/results/`) are in `.gitignore`. The synthetic data
(`services/lobe_frontal/synth/out/`) is in `.gitignore` too: it contains real names and real
memories. Keep them there.

## Agent skills

`AGENTS.md` is the copy of this file for Codex. When you change this file, make the same change in
`AGENTS.md`. The skills follow the same rule: `.claude/skills/` and `.agents/skills/` hold the same
skills. Only the name of the guidance file changes between the two copies.

### Audit

`/audit <subject>` is a read-only audit of one service, one feature or one contract. The user
starts it. It never changes the working tree. It writes one report to
`docs/audits/<subject>-<YYYY-MM-DD>.md`. See `.claude/skills/audit/SKILL.md`.

### Project board

The roadmap is the `tickets/` folder at the root of the repository: one Markdown file for each
ticket, with a flat front matter. Read a ticket with `cat`, find one with `grep`, move one with a
one line edit. The `Kanban` tab of `services/terminal` is a view on the same files. See
`docs/agents/tickets.md`, and `docs/adr/0005-tickets-are-files-in-the-repository.md` for the reason.

### Issue tracker

The issues are GitHub Issues on `MiloBonbaril/Aletheia-V3`. Use the `gh` CLI. They are the door for
a report that comes from outside; `tickets/` holds the roadmap. There is no synchronisation between
the two. See `docs/agents/issue-tracker.md`.

The `Issues` board of the `services/terminal` console is a window on GitHub. It reads the issues
and shows them in a column for each triage state. It writes nothing: it does not close an issue, it
does not apply a label, and it does not copy an issue into `tickets/`. To change an issue, use the
`gh` CLI.

### Triage labels

The label set is `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. There is no
`needs-triage` label: an open issue with no triage label is an issue to triage. Do not create one.
See `docs/agents/triage-labels.md`.

### Domain docs

Single context: `CONTEXT.md` and `docs/adr/` at the root of the repository. See
`docs/agents/domain.md`.
