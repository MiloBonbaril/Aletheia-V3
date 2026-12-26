# Audit: the hippocampe and its embedding model — 2026-12-08

Date: 2026-12-08. Mode: read only. The subject is the `hippocampe` service, and mainly its
embedding model. The goal is to list what uses the current model (`all-MiniLM-L6-v2`), and what
changes when `unsloth/embeddinggemma-2-GGUF` (`embeddinggemma-2-Q8_0.gguf`) replaces it.

The audit ran no benchmark. NATS, PostgreSQL and Qdrant did not operate (`docker ps` shows
`searxng` and `portainer` only, and `curl localhost:6333` gives no answer). Thus the state of the
live Qdrant collection comes from the last export, `services/hippocampe/data/exploitation_data.json`
(this folder is in `.gitignore`). The facts about the new model come from its model card and from
the Hugging Face API (`/api/models/unsloth/embeddinggemma-2-GGUF`), read on 2026-12-08.

## 1. Scope

### 1.1 In scope

| Item | Kind | Role |
|---|---|---|
| `services/hippocampe/rag_manager.py` | code | the encoder, the Qdrant collection, the threshold |
| `services/hippocampe/main.py` | code | the four NATS handlers |
| `services/hippocampe/database.py` | code | the history read (parallel to the RAG search) |
| `services/hippocampe/export_data.py`, `import_data.py` | code | the backup and the restore of the vectors |
| `services/hippocampe/requirements.txt`, `docker-compose.yml` | config | `sentence-transformers==3.0.1`, `qdrant-client==1.9.1`, `qdrant/qdrant:latest` |
| `services/hippocampe/tests/` | tests | what the tests cover |
| `services/lobe_frontal/main.py` (lines 93-121, 310-335) | code | the RAG callers and the context timeouts |
| `services/lobe_frontal/eval/dump_history.py` | code | imports `rag_manager` to make the bench fixtures |
| `services/lobe_frontal/synth/main.py`, `tests/test_synth.py` | code | the copy of the production RAG for the synthetic data |
| `services/cortex/src/main.rs` (lines 31-35, 224-238) | code | the publisher of `hippocampe.context.build` |
| `services/terminal/services.toml` | config | the `hippocampe` and `datastores` entries, the used ports |
| `NATS_TOPICS.md`, `CLAUDE.md`, `AGENTS.md`, `services/hippocampe/README.md` | docs | the claims about the RAG |
| `/home/milo/.local/bin/llama-server` (build 12062) | external | the runtime for a GGUF embedding model |

### 1.2 Out of scope

- The PostgreSQL schema and the Alembic migrations. The embedding change does not touch them.
- The image, video and audio encoders of EmbeddingGemma 2. The GGUF text file has no vision and no
  audio tower (they are in the separate `mmproj-*.gguf` files). This audit covers the text path
  only.
- The `.env` file of the hippocampe. The tool permissions refused the read. See Q4.

### 1.3 What is present now

| Fact | Value | Evidence |
|---|---|---|
| Model | `all-MiniLM-L6-v2`, 22 M parameters, an English model | `rag_manager.py:17` |
| Runtime | `sentence-transformers` (PyTorch), on the CPU, in the process | `rag_manager.py:5`, `rag_manager.py:15-17` |
| Dimension | 384, read from the model at the start | `rag_manager.py:20`; export: 26 points, 384-d, norm 1.0 |
| Distance | cosine | `rag_manager.py:34` |
| Collection | `aletheia_memory`, one name, no version | `rag_manager.py:9`, `export_data.py:35`, `import_data.py:37` |
| Payload | `{"content": text}` only. No model name, no date. | `rag_manager.py:54`; export payload keys: `['content']` |
| Points | 26 in the last export (25 in the June export). Text length 29 to 236 characters. | `data/exploitation_data.json` |
| Passive recall | top 3, threshold `RAG_SCORE_THRESHOLD` (0.5 by default) | `rag_manager.py:10`, `rag_manager.py:62-79` |
| Active recall (`get_from_memory`) | top 3, threshold 0.1, hardcoded | `main.py:114` |
| Text sent to the encoder | the raw text, with no prefix | `rag_manager.py:44`, `rag_manager.py:64` |
| Encoder cost | 9.9 ms on CPU, 6.1 ms on GPU (hand measurement in a comment) | `rag_manager.py:15-16` |

### 1.4 What the new model is

| Fact | Value | Evidence |
|---|---|---|
| File | `embeddinggemma-2-Q8_0.gguf`, 309 855 520 bytes | HF `resolve` headers (`x-linked-size`) |
| Text model | 270 M parameters (130 M transformer and 140 M embedding table) | model card |
| GGUF architecture | `gemma-embedding2`, non-causal, `pooling_type` 1 (mean) | HF API, `gguf` field |
| Output dimension | 768. Matryoshka truncation to 512, 256 or 128 is possible, with a new L2 normalization. | model card |
| Languages | more than 100, French included | model card |
| Task prefixes | query: `task: search result \| query: {q}`; document: `title: none \| text: {content}` | model card, "Task Instruction Prefixes" |
| Precision | bfloat16 or float32. float16 gives NaN or degraded vectors with no error. | model card, "Numerical Precision" |
| Runtime | a GGUF does not load in `sentence-transformers`. The local `llama-server` knows the architecture. | `strings llama-server` gives `llama_model_gemma_embedding2` |

## 2. Verdicts

| Lens | Verdict | Evidence |
|---|---|---|
| Contract | OK | The NATS payloads do not change with the model. `correlation_id` stays in `hippocampe.context.ready` (`main.py:73-78`). `NATS_TOPICS.md` gives no model, no dimension and no score. |
| Latency | UNKNOWN | The encoder is on the hot path before the LLM first token (`main.py:59-63`). The new model is about 12 times larger. No benchmark number exists. See F6 and Q1. |
| Failure — collection dimension | RISK | `ensure_collection` checks the name, not the size (`rag_manager.py:31`). The errors are caught and logged only (`rag_manager.py:59`, `rag_manager.py:88`). See F1. |
| Failure — old vectors | RISK | Two models never share one vector space. `import_data.py:126` and `:160` copy the dump vectors as they are. See F2. |
| Failure — encoder unavailable | RISK | The encode call is outside the `try` (`rag_manager.py:44`, `:64`). The two request-reply handlers have no `try` and no fallback reply (`main.py:110-126`). See F4. |
| Failure — float16 | RISK | The model card forbids float16. The llama.cpp CUDA path can use float16. See F7. |
| Concurrency | RISK | `encode` is synchronous inside `async` methods (`rag_manager.py:44`, `:64`). It blocks the event loop of all four handlers. See F8. |
| Config — threshold | RISK | 0.5 (`rag_manager.py:10`) and 0.1 (`main.py:114`) are calibrated for MiniLM. See F3. |
| Config — prefixes | RISK | No prefix now. The new model needs one prefix for the queries and one for the documents. See F5. |
| Config — hardcoded values | RISK | Model name (`rag_manager.py:17`), collection name (three files), limit 3 and threshold 0.1 (`main.py:114`), NATS address (`main.py:28`). The new model adds a URL and a dimension. See F9. |
| Config — `.env` | UNKNOWN | The read was refused. See Q4. |
| Tests | RISK | `tests/test_history_audio.py` tests `_strip_audio_blobs` only. Nothing tests `rag_manager.py`: no test of the dimension, of the threshold filter, of the error path. See F10. |
| Docs | RISK | `README.md:19` names `sentence-transformers`. `CLAUDE.md:63` and `AGENTS.md:63` name `all-MiniLM-L6-v2` for `synth/`. `README.md:13-14` says "publishes an empty context" when one source fails; the code publishes the history with an empty recall (`main.py:66-71`). `rag_manager.py:18` says "ONNX"; the model is PyTorch. See F11. |
| Dead code | OK | `context_summary` is an empty stub (`main.py:77`), documented in `NATS_TOPICS.md`. No dead path touches the embedding. |
| Downstream — synth | RISK | `synth/main.py:72` and `:234` copy the model, the threshold and the limit. The training data of the LoRA models comes from the MiniLM recall behaviour. See F12. |
| Downstream — eval | RISK | `eval/dump_history.py:75` imports `rag_manager`. It loads the encoder, thus it needs the new runtime. The existing fixtures hold MiniLM recall results. See F13. |
| Infra — Qdrant version | RISK | `docker-compose.yml` uses `qdrant/qdrant:latest`; the client is pinned at 1.9.1 and uses `client.search` (`rag_manager.py:68`), which newer clients remove. See F14. |

## 3. Findings

Most severe first.

### F1 — RISK (high): a 768-d model on the 384-d collection fails with no visible error

`ensure_collection` creates `aletheia_memory` only when the name is absent (`rag_manager.py:31`). The
collection exists with `size=384`. With the new model, each `upsert` and each `search` sends a 768-d
vector, and Qdrant refuses it. The code catches the error:

- The passive recall logs `[RAG] Error querying memories` and returns `""` (`rag_manager.py:88-90`).
  The `<recall>` block disappears from each prompt. Aletheia continues and forgets everything.
- `save_to_memory` returns the text `Error saving memory: ...` to the LLM as a tool result
  (`rag_manager.py:59-60`). No new memory is saved.

Nothing stops the start, and nothing alerts the user. The failure stays until somebody reads the
logs.

### F2 — RISK (high): the 26 existing vectors are not compatible with the new model

A MiniLM vector and an EmbeddingGemma 2 vector are in two different spaces. A mix of the two in one
collection gives scores with no meaning. The text of each memory is in `payload.content`, thus a
new encoding of the 26 points is possible. Nothing does it now.

The backup path keeps the old space: `import_data.py:126` creates the collection with the dimension
of the first dump vector, and `import_data.py:160` writes the dump vectors as they are. A restore of
`exploitation_data.json` after the change creates a 384-d collection again, and F1 occurs. The
export (`export_data.py:97`) saves the vectors but not the model name, thus a dump does not tell
which model made it.

### F3 — RISK (high): the thresholds are calibrated for MiniLM

The cosine score distribution changes with each model, and the task prefixes (F5) change it again.
The passive threshold 0.5 (`rag_manager.py:10`) and the active threshold 0.1 (`main.py:114`) have no
meaning for EmbeddingGemma 2. Two results are possible:

- The threshold is too high: `<recall>` stays empty, as with F1, but with no error in the logs.
- The threshold is too low: `<recall>` fills on each turn with memories that are not related. The
  prompt becomes longer (prefill cost) and the LLM uses wrong facts.

The comment of `synth/main.py:332-335` records the current problem: MiniLM is an English model, and
on French text a memory that shares a first name passes the threshold while the correct memory does
not. The new model is multilingual, thus the recall can be better. Only a calibration on real
queries shows it.

### F4 — RISK (high): an encoder outside the process makes a lost reply possible

The GGUF needs `llama-server --embedding` (or `llama-cpp-python`). Thus the encoder becomes a
network dependency that can be absent, slow or in error. The current code is not ready for that:

- `add_memory_async` calls the encoder before its `try` (`rag_manager.py:44`, `try` at `:47`).
  `query_memory_async` does the same (`:64`, `try` at `:67`).
- `rag_query_handler` and `rag_add_handler` have no `try` (`main.py:110-126`). An exception gives no
  reply. The lobe_frontal waits its full timeout of 5 s (`lobe_frontal/main.py:95`, `:103`) inside a
  turn, before the LLM continues.
- `context_build_handler` is safe: `asyncio.gather(..., return_exceptions=True)` catches the error
  (`main.py:59-71`).

Also, `rag_manager` loads at import time (`rag_manager.py:92`). If the encoder server is not ready
at the start, the warm-up fails and the service does not start. The `services/terminal` manifest
has no `ready_tcp` dependency for that (`services.toml:286-292`).

This defect exists now for a bad payload (`content` absent gives `encode([None])`). The change
makes it more probable.

### F5 — RISK (medium): no task prefix

The model card says that the prefixes improve the quality, and that a text with no prefix gives
lower precision. The recall is an asymmetric search: a short user message against short stored
facts. The prefixes must be:

- query (`query_memory_async`): `task: search result | query: {prompt}`
- document (`add_memory_async` and the new encoding of F2): `title: none | text: {content}`

`llama-server` does not add a prefix. The client must add it. If the query prefix and the document
prefix change later, all the documents need a new encoding again.

### F6 — RISK / UNKNOWN (medium): the latency on the hot path

The RAG search runs in parallel with the PostgreSQL read, before `hippocampe.context.ready`
(`main.py:59-63`). The lobe_frontal waits for this context with a timeout of 0.5 s
(`lobe_frontal/main.py:319`, `:326`). After the timeout, it cancels the generation. Thus the
encoding time adds to the time to first token, and a very slow encoder cancels the turn.

- MiniLM: 9.9 ms on CPU (`rag_manager.py:15-16`, a hand measurement, thus not a verdict).
- EmbeddingGemma 2 text: 270 M parameters. The 140 M embedding table is a lookup, so the compute is
  in the 130 M transformer, about 6 times MiniLM. Plus one HTTP round trip to `llama-server`.
- The first request after the server start is slower (model load, graph allocation).

No number exists for the new model. Q1 gives the measurement.

### F7 — RISK (medium): float16 on the GPU gives NaN or bad vectors with no error

The model card forbids float16. On the CPU, llama.cpp computes the activations in float32 with Q8_0
weights. On CUDA, some llama.cpp paths use float16 (the cuBLAS path, the float16 KV cache with
flash attention). The audit did not read these paths in build 12062. A NaN vector in Qdrant gives
no error at the write; it gives bad scores at each later search.

The GPU also holds the LLM, Whisper and the TTS (16 GiB in total, `nvidia-smi`). The comment
`rag_manager.py:15-16` records the earlier decision: the CPU, because a CUDA context costs 414 MiB
of VRAM for 3 ms.

### F8 — RISK (low): the synchronous encoder blocks the event loop

`self.encoder.encode(...)` is a synchronous call inside an `async` method (`rag_manager.py:44`,
`:64`). During the encode, no other handler runs: a `hippocampe.history.add` with an ack (timeout
0.5 s, `lobe_frontal/main.py:305`) waits. With 10 ms this is small. If the new encoder runs in the
process (`llama-cpp-python`) and takes longer, the block grows. If it runs behind HTTP with an async
client, the block disappears.

### F9 — RISK (low): the values that the change touches are hardcoded

The model name (`rag_manager.py:17`), the collection name (`rag_manager.py:9`, `export_data.py:35`,
`import_data.py:37`), the active threshold and the limit (`main.py:114`). The change adds an encoder
URL, a dimension (768, or a Matryoshka size) and the two prefixes. Each one in the code means one
more edit at the next change of model.

### F10 — RISK (medium): no test of the RAG code

`tests/test_history_audio.py` covers `_strip_audio_blobs` only. These branches have no test:

- the threshold filter (`rag_manager.py:79`);
- the empty result (`:74`, `:81`);
- the Qdrant error and the encoder error (`:59`, `:88`, and F4);
- the dimension check (absent, F1);
- the prefixes (absent, F5).

### F11 — RISK (low): docs drift

- `services/hippocampe/README.md:19-20` names `sentence-transformers` and no model.
- `README.md:13-14` says that a failed source gives an empty context. The code gives the history
  and an empty recall (`main.py:66-71`). Only the publish failure gives an empty context
  (`main.py:83-89`).
- `CLAUDE.md:63` and `AGENTS.md:63` give `all-MiniLM-L6-v2` and threshold 0.5 for `synth/`.
- `CLAUDE.md:230` and `AGENTS.md:230` list the env variables of the hippocampe. New variables
  must go there.
- `rag_manager.py:18` says "modèle ONNX". The model runs in PyTorch.

### F12 — RISK (medium): the synthetic data and the LoRA models depend on MiniLM

`synth/main.py:72` copies `RAG_MODEL, RAG_THRESHOLD, RAG_LIMIT = "all-MiniLM-L6-v2", 0.5, 3`, and
`make_encoder` loads it (`synth/main.py:233-241`). The comment at `synth/main.py:255-257` measures
the recall fill rate with this model: 28 % of the turns with the 26 real memories, 87 % with the full
bank. The comment at `:332-335` describes a workaround for the English model (the target memory
goes first).

The LoRA models (`llama-server-aletheia`, `-aletheia-qwen`, `-aletheia-qwen-dpo`) learned from these
samples. A new encoder changes how often `<recall>` is full, and which memories it holds. The
student models then see a distribution that they did not see in training. `tests/test_synth.py`
uses a fake encoder (`fake_encode`), so the tests stay green and show nothing.

### F13 — RISK (low): the eval bench fixtures

`eval/dump_history.py:75` imports `rag_manager`, thus a dump needs the new encoder runtime. It uses
`threshold=None` (the production value) and `threshold=0.0` for the `charge` scenario
(`dump_history.py:88-92`). The current fixtures hold MiniLM results. A comparison of two bench runs
across the change mixes two recall sets.

### F14 — RISK (low): the Qdrant server version is not pinned

`docker-compose.yml` uses `qdrant/qdrant:latest`, and the client is `qdrant-client==1.9.1`. The code
uses `AsyncQdrantClient.search` (`rag_manager.py:68`). Newer clients remove `search` for
`query_points`. If the change upgrades the packages of the shared `venv/`, this call can break.

## 4. Proposals

### P-main — the migration plan (covers F1, F2, F4, F5, F6, F7, F9)

Two runtimes are possible.

**Option A (recommended): a separate `llama-server` in embedding mode, on the CPU.**

- Add a `llama-server-embed` entry to `services/terminal/services.toml`:
  `llama-server -m <path>/embeddinggemma-2-Q8_0.gguf --embedding --pooling mean --port 8082
  -ngl 0 -c 2048 -b 2048 -ub 2048 --threads 8`, with `ready_tcp = "127.0.0.1:8082"`. Make
  `hippocampe` depend on it. Port 8082 is free: 8080 is the LLM and 8081 is `llama-server-lfm3-vl`.
- In `rag_manager.py`, replace `SentenceTransformer` with an async HTTP client (`httpx.AsyncClient`
  or `aiohttp`) on `POST /v1/embeddings`. Add the prefixes of F5 there. Read the dimension from the
  first warm-up answer.
- New env variables: `EMBED_URL` (default `http://127.0.0.1:8082`), `EMBED_DIM` (default 768),
  `RAG_ACTIVE_SCORE_THRESHOLD`. Put them in the README and in `CLAUDE.md` / `AGENTS.md`.
- Size: about 60 lines in `rag_manager.py`, 15 lines in `services.toml`.
- New risk: one more process to start, and a network failure mode (F4 must land first).
- `sentence-transformers` and `torch` leave the hippocampe, but other services of the shared `venv/`
  still use them. Do not uninstall them.

**Option B: `sentence-transformers` with `google/embeddinggemma-2` (safetensors, bfloat16 or
float32).**

- Smaller code change: the model name, the prompts (`prompt_name="SearchQuery"` / `"Document"`),
  `config_kwargs={"vision_config": None, "audio_config": None}`.
- It does not use the Q8_0 GGUF, thus it is not the requested model. It needs a newer
  `sentence-transformers` and `transformers` in the shared `venv/`, which other services
  (`lobe_frontal/synth`, `io_voix`) also use. That upgrade has its own risk.

Recommend option A: it uses the requested file, it removes the block of F8, and it keeps the shared
`venv/` as it is.

**Steps of the change, in order:**

1. F4 first: put the encode calls inside the `try`, and give `rag_query_handler` and
   `rag_add_handler` a `try` that always replies (`{"result": "..."}`). Test: a unit test with an
   encoder that raises; the handler replies in less than 100 ms.
2. Export the data: `python export_data.py avant-embeddinggemma2`.
3. Versioned collection: use `aletheia_memory_eg2_768` (the name holds the model and the
   dimension). Keep `aletheia_memory` untouched for a rollback. In `ensure_collection`, read
   `get_collection(...).config.params.vectors.size` and stop the start with a clear message when it
   is not `EMBED_DIM`. This closes F1.
4. A one-shot script `reembed.py`: scroll the old collection, encode each `payload.content` with the
   document prefix, upsert into the new collection with the same point ID. Add
   `"embed_model": "embeddinggemma-2-Q8_0"` to each payload. 26 points: a few seconds. This closes F2.
5. `export_data.py`: write the model name and the dimension in the dump header. `import_data.py`:
   refuse a dump whose dimension is not the dimension of the target collection.
6. Keep 768 dimensions. With 26 points the storage gain of Matryoshka (section 1.4) has no value. If a
   truncation comes later, normalize again after the cut.
7. Calibrate the thresholds (F3): see P3.
8. Prove the precision (F7): run the server with `-ngl 0`. Compare 20 vectors from `llama-server`
   with the vectors of `google/embeddinggemma-2` in float32 (`sentence-transformers`, run once, out
   of the service). Each cosine must be above 0.99, and no vector holds a NaN. If a GPU placement is
   wanted later, do the same check with `-ngl 99`.
9. Measure (F6): see Q1.

### P3 — calibrate the thresholds (F3)

- Write a small labelled set: for each of the 26 memories, two or three real French queries that
  must find it, and ten queries that must find nothing. Keep it out of the repository (real names,
  as `synth/out/`).
- Encode with the prefixes, and plot the score of the correct pairs and of the wrong pairs. Choose
  the passive threshold where the wrong pairs stop. Choose the active threshold lower (the LLM asks
  for it on purpose).
- Put the two values in env variables (F9).
- Cost: one script of about 50 lines, one hour of labelling. Proof: the recall and the precision on
  the set, written in the PR.

### P8 — the event loop (F8)

Option A closes it (async HTTP). With option B, wrap `encode` in `asyncio.to_thread`. Proof: a test
that sends a `hippocampe.history.add` with an ack during a slow encode; the ack arrives first.

### P10 — tests (F10)

Add `tests/test_rag_manager.py` with a fake encoder and a fake Qdrant client: the threshold filter,
the empty result, the encoder error, the Qdrant error, the dimension mismatch at the start, the
prefixes. No server needed. Cost: about 100 lines. Make `RAGManager` take the encoder and the client
as arguments, so that the module-level instance (`rag_manager.py:92`) does not load a model in the
tests.

### P11 — docs (F11)

Update `services/hippocampe/README.md` (runtime, model, prefixes, collection name, env variables,
the correct failure behaviour), `CLAUDE.md` and `AGENTS.md` (the same edit in the two files, lines 63
and 230). Write an ADR `docs/adr/0008-embeddinggemma-2-par-llama-server.md`: the choice of the
runtime, of the CPU, of the dimension, and of the versioned collection. No change to
`NATS_TOPICS.md`: the contract does not change.

### P12 — synth and the LoRA models (F12)

Two choices:

- Keep `synth/` on MiniLM and write it in the ADR: the existing data stays reproducible, but the
  production and the generator diverge.
- Move `synth/` to the same encoder (option A: the same HTTP call; the `Memory` class keeps its
  interface) and update `RAG_MODEL` and the thresholds. The workaround at `synth/main.py:332` can
  then go, after a check.

Recommend the second choice for the next data generation, and keep the current samples. Before the
production switch, run the `eval/` bench with the current LoRA model and the two encoders, to see
if the new recall distribution changes the answers.

### P13 — eval fixtures (F13)

After the switch, run `python eval/dump_history.py` again, and write the encoder name in the
fixture. Do not compare a run before the switch with a run after it on the recall.

### P14 — Qdrant version (F14)

Pin the Qdrant image to the version that runs now (`docker inspect` on the container when it
operates). Do not upgrade `qdrant-client` in the same change. If it changes later, replace
`search` with `query_points`.

## 5. Open questions

- **Q1 — latency (F6).** Start the full pipeline with `llama-server-embed` on the CPU, then run
  `cd services/benchmark && python main.py` with `graphs/E2E.json`, before and after the switch, on
  an idle GPU. Compare the interval `hippocampe.context.build` → `hippocampe.context.ready`. The
  target: the context arrives before the LLM needs it, and far under the 0.5 s timeout of the
  lobe_frontal.
- **Q2 — the CPU thread count.** `nproc` gives 32. Measure the encoding time of one short query with
  `--threads` 4, 8 and 16, during an LLM inference, because the threads compete with the other
  services.
- **Q3 — the float16 paths on CUDA (F7).** Only needed for a GPU placement. Run the comparison of
  P-main step 8 with `-ngl 99`.
- **Q4 — the `.env` of the hippocampe.** The tool permissions refused the read. Look at
  `services/hippocampe/.env` for `RAG_SCORE_THRESHOLD`: if it overrides 0.5, P3 must replace that
  value too.
- **Q5 — the live collection.** The audit used the export of `data/exploitation_data.json` (26
  points). Start the datastores and run
  `curl localhost:6333/collections/aletheia_memory` to get the real point count and the real size
  before the migration.
