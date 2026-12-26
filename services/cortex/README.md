# 🧠 Cortex (the orchestrator)

The cortex is the central nervous system of Nexus-V. It is written in **Rust**. It routes the event
flows between the I/O services and the cognitive core.

## 🎯 Functions

- **Event routing:** it receives the ingress messages, and it dispatches `cortex.prompt` and
  `hippocampe.context.build` in parallel. It does not wait for the memory.
- **Session tracking:** it follows each interaction with a `correlation_id` and a `session_id`. All
  ingress events use the session `global_session`. The sessions are in memory only.
- **Speculative transcription:** it receives `io.user.speak.draft` during the pause that may end a
  voice turn. It dispatches `cortex.prompt.draft` and `hippocampe.context.build` with a new
  `correlation_id`. The prompt has the same format as the final prompt. A draft is not an
  interaction: the cortex publishes no `cortex.interaction.started`, and it opens no session.
- **Message order:** one subscription (`io.user.>`) reads `io.user.speak` and
  `io.user.speak.draft`. Thus a draft does not overtake a final message.
- **Speaker attribution:** it puts the name of the speaker in front of a voice transcript. For raw
  audio, it builds the text `"<name> said (voice):"`, or an empty text if the name is unknown. An
  empty prompt tells the hippocampe to skip the RAG search.
- **Proactivity:** it processes `limbic.proactive.trigger` exactly as a user message. It keeps the
  `source` field to identify the origin.
- **Interaction signal:** it publishes `cortex.interaction.started` for each dispatch of an
  interaction. The `limbic`
  service uses this signal to reset its boredom gauge.
- **Fragment monitoring:** it receives `lobe.fragment_stream` and counts the fragments of the
  session.

## ⚙️ Configuration and start

### Prerequisites

- A [NATS server](https://nats.io/) on `localhost:4222`.
- The Rust toolchain (Cargo), edition 2021.

### Configuration

The NATS address is `nats://localhost:4222` in the source code (`src/main.rs`). The service reads no
environment variable. Change the address in the code if your broker is at a different address.

Use `RUST_LOG` to select the quantity of log output, for example `RUST_LOG=debug`.

### Start

```bash
cargo run --release
```

## 🧪 Tests

```bash
cargo test
```

The tests cover the pure functions: the label of the interaction source, the channel selection, the
construction of the prompt text for a voice message with or without a speaker name, and the event of
a draft or final transcript.

The tests of the bus start `start()` with the client of a fake NATS server, on a free port. They send
a message on an input topic, and they read what the cortex publishes: a text message, a draft and its
final, a proactive trigger, a raw audio message and a bad message. They also cover the life of a
session. They never connect to `localhost:4222`.

## 🔌 NATS interface

- **Subscribes to:** `io.user.msg.text`, `io.user.speak`, `io.user.speak.draft`,
  `io.user.speak.raw`, `limbic.proactive.trigger`, `lobe.fragment_stream`
- **Publishes on:** `cortex.prompt`, `cortex.prompt.draft`, `hippocampe.context.build`,
  `cortex.interaction.started`
