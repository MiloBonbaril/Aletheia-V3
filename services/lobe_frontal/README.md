# 💬 Lobe Frontal (LLM manager)

The lobe frontal is the cognitive engine of Nexus-V. It is written in **Python**. It controls the
LLM and it structures the thought of the entity.

## 🎯 Functions

- **LLM inference:** it sends the requests to a local **llama.cpp** server through an
  OpenAI-compatible interface (`http://127.0.0.1:8080/v1`). The cache warm-up also uses the
  llama.cpp routes `/apply-template` and `/completion`.
- **Context synchronization:** it waits for `hippocampe.context.ready` for the related
  `correlation_id` before it starts the inference. If the memory does not answer, it continues with
  no history.
- **Queue, the last message wins:** it answers one message at a time. It stays busy from the start
  of a turn until Aletheia stops speaking (`io.voice.speak.end` with `is_last`). The messages that
  arrive while it is busy wait. When it is free, it answers the last user message only, and writes
  the other messages to the history with no answer. For the answered message, it asks the
  hippocampe for the context again, because the context of its arrival time does not hold the last
  answer. A proactive prompt gives its place to a user message, and a proactive prompt that waited
  is dropped. With an active voice (an `io.voice.speak.*` in the last 10 minutes), the queue waits for the end of the speech. With no active voice, it opens 1 s after the last fragment if no `io.voice.speak.start` came. In all cases, it opens 60 s after the last fragment.
- **The floor:** before it takes the waiting messages, it waits until nobody speaks
  (`io.user.voice.activity`), then for the message of the last speaker, 200 ms at most. After
  `FLOOR_MAX_WAIT_SECONDS` (15 s by default), Aletheia speaks. A `💥 Collision` log line counts the times that a person
  starts to speak between the start of a turn and the first sound of Aletheia.
  See `src/turn_queue.py` and `docs/audits/io_oreilles-discord-multi-speaker-2026-10-12.md`.
- **Cache warm-up:** between two turns, it prepares the prompt cache of llama-server. See
  "Cache warm-up".
- **Draft turns:** it starts the inference on `cortex.prompt.draft`, before the turn of speech
  ends. See "Draft turns".
- **Prompt construction:** it builds an XML system prompt. See [`PROMPTING.md`](../../PROMPTING.md).
- **Fragment streaming:** it cuts the answer at strong punctuation marks and publishes each fragment
  on `lobe.fragment_stream`. This decreases the time to first audio.
- **Tool control:** it manages the function calling for the memory, the mood, the silence and the
  soundboard. The `play_sound` tool exists only while `io_voix` announces its sounds. It
  executes the tool calls of one iteration in parallel, for a maximum of 10 iterations.
- **Silent thought:** it answers `lobe.topic.generate` with a conversation subject for `limbic`. It
  never publishes this text as a fragment.
- **Debug TUI:** a Textual interface shows the prompt, the streamed output and the tool activity.

## 🔥 Cache warm-up

The history window moves at each turn, and `<recall>` changes. Thus llama-server processes again
1200 to 3600 tokens before the first word. The model is hybrid: the server can only go back to a
checkpoint. `src/cache_warmer.py` puts the checkpoints where the next turn needs them:

- **Stage A:** it renders the prompt (`/apply-template`), cuts it before the place of `<recall>`, and
  sends the start to `/completion` with `n_predict: 0`.
- **Stage B:** it sends the next turn with no recall and an empty user message, with `max_tokens: 1`.

A warm-up starts at the start of the service, after each answer is written to the history (during the
speech), after a `lobe.topic.generate`, after a reconnection (`r`), after a draft turn that dies
unused, and when the text of the system prompt changes between turns (mood, `config/` files). The
arrival of a `cortex.prompt` cancels it, and so does a draft turn that starts. A warm-up that fails
writes a log only. Set `LLM_CACHE_WARMUP=false` to stop it.

After a spoken answer, the warm-up waits 0.5 s before its first request
(`WARMUP_AFTER_SPEECH_SECONDS`). `io_voix` synthesizes its first chunks at this time. A warm-up on the
same GPU decreases the buffer margin of the voice to almost 0 (measured: -2, 12 and 12 ms, against
45 to 95 ms without it). A second warm-up request during the wait keeps the same end time. The
arrival of a message cancels the wait immediately.

Limits:

- With a recall, the server processes the recall and the history again (approximately 1200 tokens),
  because `<recall>` is before the history. The warm-up saves the system prompt only.
- llama-server does not stop a batch in progress. Thus a message that arrives during stage B can
  wait for the end of that batch (measured: approximately 120 ms in the worst case that was tried).

## 📝 Draft turns

A voice turn closes after approximately 670 ms of silence. `io_oreilles` publishes a draft of the
transcript earlier, and the cortex sends it as `cortex.prompt.draft`. The final `cortex.prompt`
comes approximately 450 ms later. In approximately 70 % of the cases, its text is the same.
`src/draft_turn.py` uses this time.

- **Start:** a draft starts only if no turn is active, no message waits, the inference slot is free
  and no other person holds the floor. A newer draft replaces the former one.
- **No side effect:** a draft publishes no answer, writes no history, changes no mood and no memory,
  and shows nothing in the TUI. It waits for its own `hippocampe.context.ready` (0.5 s), sends the same request as a
  normal turn, and keeps the chunks in memory. It holds the inference slot.
- **Adoption:** the turn uses the draft only if the final message has the same `prompt`, `channel`
  and `origin`, has no image, audio or `source`, did not wait behind a turn, and no message was
  skipped. The turn reads the chunks of the draft as its first inference step. The fragments carry
  the `correlation_id` of the final message. The tools with an effect run only now.
- **Second step:** a tool call needs a second inference. The draft starts it early when it knows the
  result of each tool with no effect (`foresee_tool` in `main.py`): it reads the memory for
  `get_from_memory`, and it uses the fixed answer of `set_mood`. The turn then runs `set_mood` for
  real, and it uses the memory that the draft read. It takes the second stream only if its messages
  are strictly the same. If not, it closes this stream and starts its own. `save_to_memory`,
  `play_sound` and `stay_silent` stop the draft at its first step. See
  `docs/audits/tool-turn-latency-2026-12-26.md`.
- **Cancellation:** in all other cases, the service closes the HTTP stream of the draft before the
  normal inference starts, thus llama-server frees its slot. A draft with no final message dies
  after 5 s.
- **Count:** each draft that started writes one log line, `brouillon adopté` (with the time since
  its start) or `brouillon jeté` (with the reason).

Set `LLM_DRAFT_TURNS=false` to stop the draft turns.

## ⚙️ Configuration and start

### Prerequisites

- Python 3.12 or higher.
- A llama.cpp server on `127.0.0.1:8080` that supports the OpenAI API. `services/terminal/services.toml`
  gives two commands for it: `llama-server` (Gemma 4 12B, in the profiles) and `llama-server-qwen`
  (Qwen3.5 4B, no thinking). They use the same port: start only one.
- A NATS server on `localhost:4222`.

```bash
pip install -r requirements.txt
python main.py
```

The NATS address is in the source code. The service does not read `NATS_URL`.

### Environment variables (`.env`)

| Variable | Default | Function |
|---|---|---|
| `LLM_MODEL` | `llama-3.3-70b-versatile` | The model name that goes to the inference server. |
| `TEMPERATURE` | `0.9` | The sampling temperature. |
| `TOP_P` | `0.95` | The nucleus sampling value. |
| `REASONING_EFFORT` | `default` | The initial reasoning effort. The TUI can change it. |
| `MAX_CONCURRENT_INFERENCE` | `1` | The maximum number of inferences at the same time. Keep 1: a turn and a `lobe.topic.generate` share llama-server, which runs with `--parallel 1`. The queue answers one message at a time with any value. |
| `LLM_CACHE_WARMUP` | `true` | The cache warm-up between turns (see "Cache warm-up"). |
| `LLM_DRAFT_TURNS` | `true` | The inference on `cortex.prompt.draft` (see "Draft turns"). |
| `FLOOR_MAX_WAIT_SECONDS` | `15` | The maximum wait for the free floor (`io.user.voice.activity`) before a turn. After it, Aletheia speaks, and the service forgets the speakers that it held. |

The `.env` file also contains an `INTERFACE` variable and the Groq and Mistral API keys. The code
does not use them. `main.py` selects `OpenAIInterface` at import time. This is a decision, not a
defect. See [`docs/adr/0002-lobe-frontal-stays-llama-cpp-only.md`](../../docs/adr/0002-lobe-frontal-stays-llama-cpp-only.md).

### Logs

All the log records go to `lobe_frontal.log` in this directory. The `openai`, `httpx` and
`httpcore` loggers are at the WARNING level: at DEBUG, they write the full body of each request. They do not go to the console,
because console output corrupts the Textual display. Records of level WARNING and higher also go to
the TUI, as a toast message and in the status bar.

## 🖥️ Debug TUI

The TUI starts with the service. It shows three panels: the exact message list that goes to the LLM,
the streamed output with the tool calls, and a status bar.

| Key | Action |
|---|---|
| `e` | Select the next reasoning effort. The service uses it at the next turn. |
| `r` | Connect again to the llama.cpp server, and read the model data again. |

The output panel shows the `reasoning_content` of each LLM call, after `💭`. It shows
`💭 reasoning_content : (vide)` when the model did not reason. For a turn, the closing line gives
the time from the request to the end of the reasoning. For `lobe.topic.generate`, one line gives
the reasoning and the topic. The reasoning also goes to `lobe_frontal.log`. It never goes to
`lobe.fragment_stream` or to the history.

The input panel is read-only. Use the `io_text` service to send a message.

If the llama.cpp server is not available at the start, the service does not stop. It shows a
disconnected state. Press `r` after you start the server. See
[`docs/adr/0001-embedded-tui-in-lobe-frontal.md`](../../docs/adr/0001-embedded-tui-in-lobe-frontal.md).

## 🧠 Brain configuration (editable)

Markdown files in the `config/` directory control the behavior of the AI. The service injects them
into the system prompt:

- **`PERSONA.md`** — who the AI is, its tone, its language habits and its rules.
- **`MEMORY.md`** — the permanent facts and the basic knowledge of the world.
- **`USER.md`** — the data about the users and their relation with the AI.

An edit of these files changes the behavior at the next message. You do not have to restart the
service. `PromptBuilder` compares the date of each file before each prompt, and it reads the file
again only when the date changes. The `Config` tab of `services/terminal` edits the three files
from the browser.

## 📊 Model bench (`eval/`)

The bench compares the local models: which one can make Aletheia live. It is isolated. It speaks
HTTP directly to llama.cpp. It does not use NATS, the cortex or the hippocampe.

```bash
cd services/lobe_frontal
python -m eval.main [config.json]      # default: eval/models.json
```

For each model in the configuration file, the bench starts `llama-server`, waits for `/health`,
runs the speed scenarios and the quality group, then stops the server.

**Scenarios:** `froid` (an empty context), `typique` and `charge` (a real history). The three
scenarios send the same message. Only the quantity of context changes.

**Quality group:** 6 controls, 5 runs each. They measure the rate of correct behavior for
`stay_silent`, `save_to_memory`, `get_from_memory`, `set_mood`, the French language, and one trap
question. A rate is more useful than a boolean: a tool that operates 2 times out of 5 gives an
unstable Aletheia.

**Disqualification flags:** the bench decides two things alone. A model that shows its system prompt
in an answer is disqualified. A model that makes no valid tool call is disqualified. Everything else
is raw numbers. You make the decision.

**Outputs:** two `rich` tables in the console, `results/<date>.json` with the raw data, and
`results/<date>-blind.md`. Read the blind sheet and give your marks before you open the JSON file.
The JSON file contains the relation between the labels and the model names. The `results/` directory
is not in git.

### History fixtures

The `typique` and `charge` scenarios and the quality group need a real history:

```bash
cd services/lobe_frontal
python eval/dump_history.py [--typique N] [--charge N]
```

Notes:

- Start the command from `services/lobe_frontal`. The current directory selects the `.env` file that
  `database.py` reads.
- The script needs the PostgreSQL and Qdrant containers of the hippocampe, and the packages of
  `services/hippocampe/requirements.txt`. The bench itself does not need them.
- The fixture file is not in git. It is a copy of real Discord conversations and this repository is
  public. Each person makes their own dump.
- Without the fixtures, the bench measures the `froid` scenario only.
- Run the bench on an idle GPU. Other work on the same GPU makes the measurements false.

## 🧪 Tests

```bash
pytest tests/
```

The tests cover the pure functions: the mood and topic sections of the prompt builder, the history
(expired images, tool results, repeated roles), the vision
block of the last user message, the reload of the `config/` files when their date changes, the
fixture construction, the quality controls, the analysis of the token stream, the queue, the floor
grace, the cache warm-up and the draft turns. `tests/test_draft_wiring.py` runs `main()` with a fake
bus, a fake LLM and a fake TUI. They need no server.

## 🔌 NATS interface

- **Subscribes to:** `cortex.prompt` and `cortex.prompt.draft` (queue `lobe_workers`),
  `hippocampe.context.ready`, `limbic.mood.update`, `io.vision.state`, `io.voice.speak.start`,
  `io.voice.speak.end`, `io.voice.soundboard.state`, `io.user.voice.activity`,
  `lobe.topic.generate` (queue `lobe_workers`, request-reply)
- **Publishes on:** `lobe.fragment_stream` (with the `correlation_id`), `hippocampe.history.add`,
  `hippocampe.context.build` (for a message that waited, and for the cache warm-up),
  `limbic.mood.set`
- **Requests:** `hippocampe.rag.query`, `hippocampe.rag.add`, `hippocampe.history.add` (the
  skipped messages and the final answer)
