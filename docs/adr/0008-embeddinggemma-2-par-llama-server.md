# The RAG memory uses EmbeddingGemma 2, served by a llama-server on the CPU

*Amended on 2026-12-25: the encoder runs on the GPU. See the end of this file.*

The hippocampe encoded the memories with `all-MiniLM-L6-v2`, an English model of 22 M parameters,
in the process, through `sentence-transformers`. The memories and the queries are in French. The
generator `synth/` recorded the effect: a memory that shares a first name passed the threshold,
and the correct memory, said in other words, did not. We replace it by **EmbeddingGemma 2**
(`unsloth/embeddinggemma-2-GGUF`, file `embeddinggemma-2-Q8_0.gguf`, 768 dimensions), a
multilingual model. The audit `docs/audits/hippocampe-embedding-2026-12-08.md` lists the impacts.

**Decisions:**

- **A separate `llama-server --embedding --pooling mean`, on port 8082** (`llama-server-embed` in
  `services/terminal/services.toml`). A GGUF does not load in `sentence-transformers`. The local
  llama.cpp build knows the `gemma-embedding2` architecture. `embedder.py` calls
  `/v1/embeddings` with an async HTTP client, thus the encoding does not block the event loop.
- **On the CPU (`-ngl 0`).** The model card forbids float16: it gives NaN or bad vectors with no
  error. The CPU path of llama.cpp computes in float32. The CPU also keeps the VRAM for the LLM,
  Whisper and the TTS. A `context.build` with the recall takes 22 to 28 ms (hand measurement,
  idle machine, 2026-12-08). `embedder.py` refuses a NaN vector.
- **The task prefixes are in the client.** Query: `task: search result | query: `. Memory:
  `title: none | text: `. A change of prefix needs a new encoding of all the memories.
- **768 dimensions, no Matryoshka cut.** The memory holds some tens of points; the storage gain has
  no value.
- **A versioned collection, `aletheia_memory_eg2_768`.** The old collection `aletheia_memory`
  (384 d) stays untouched for a rollback. `migrate_embeddings.py` copied its 31 points with a new
  encoding and the same IDs. The start stops when the collection or the encoder does not have
  `EMBED_DIM`: before, a dimension error emptied `<recall>` with no visible error.
- **New thresholds.** The scores of this model are higher than the MiniLM scores: an unrelated
  query gets 0.63 to 0.73, a paraphrase of the correct memory 0.75 to 0.87. The passive threshold
  goes from 0.5 to 0.75. The active threshold (`get_from_memory`) goes from 0.1 to 0.3, by the
  choice of the user; at 0.3, the active recall gives the top 3 for almost each query.

**Rollback:** stop `llama-server-embed`, restore the old `rag_manager.py` from git, and set
`RAG_COLLECTION=aletheia_memory`. The memories saved after the switch are only in the new
collection.

**Considered options:**

- `sentence-transformers` with `google/embeddinggemma-2` in bfloat16. Rejected: it is not the Q8_0
  file, and it needs newer `sentence-transformers` and `transformers` in the `venv/` that all the
  Python services share.
- The encoder on the GPU. Rejected for now: the float16 paths of llama.cpp CUDA are not verified
  for this model, and the gain is some milliseconds.

**Consequences:** the hippocampe needs one more process, `llama-server-embed`. The generator
`synth/` and the LoRA models of Aletheia stay on MiniLM: their samples have the recall of the old
model. The next data generation must use the same encoder as the production.
`eval/dump_history.py` imports `rag_manager`, thus it needs `llama-server-embed` too.

## Amendment 2026-12-25: the encoder runs on the GPU

This amendment replaces the decision "On the CPU (`-ngl 0`)". The text above stays as the record of
the first decision. The option "The encoder on the GPU" was rejected because nobody had verified the
float16 paths of llama.cpp CUDA for this model. We measured them.

**Decision:** `llama-server-embed` runs with `-ngl all`. All the other flags stay the same.

**The old premise was wrong.** `-ngl 0` was not a pure CPU path. The server held 646 MiB of VRAM and
ran the long inputs on CUDA. At 203 tokens it took 30 ms, against 137 ms with `--device none`. At
1503 tokens it took 50 ms, against 1253 ms.

**Method.** Three servers, the same GGUF: the production server (`-ngl 0`), a pure CPU server
(`-ngl 0 --device none`) and a GPU server (`-ngl all`). Data: the 41 memories of
`aletheia_memory_eg2_768` (read only) and 48 French queries, with and without a relation to a memory.

**GPU query against the stored vectors, reference = production server:**

- No NaN. The lengths go from 1 word to 2000 tokens, and the batches from 2 to 99 texts.
- Lowest cosine, GPU against production: 0.99976 (queries), 0.99974 (memories), 0.99971 (one word).
- Thresholds 0.75 and 0.3: no change of side on 1968 query and memory pairs. The largest change of a
  score is 0.0026.
- Top 3, compared by text: one query of 48 differs. For "Quel est le sujet de ton premier live ?",
  the third place goes to an other memory. The two memories are 0.0001 apart, and both are below the
  passive threshold. Thus `<recall>` does not change. The third result of `get_from_memory` (0.3)
  changes for this query.

**Control, CPU against CPU.** The same criteria give the same class of difference with no GPU:

| Comparison | Lowest cosine | Top 3 that differ (of 48) | Threshold changes |
|---|---|---|---|
| Pure CPU, same requests again | 1.00000 | 0 | 0 |
| Pure CPU, one text against batches of 16 | 0.99986 | 1 (the same "premier live" query) | 0 |
| Pure CPU against production `-ngl 0` | 0.99984 | 2 | 0 |
| Pure CPU against GPU | 0.99982 | 3 | 0 |
| Production `-ngl 0` against GPU | 0.99976 | 1 | 0 |

The first criterion for this change was an identical top 3. The CPU does not satisfy this criterion
against itself, thus this criterion cannot separate the GPU from the numeric noise. The GPU is
accepted on that basis. The table gives the values of the queries.

**Latency of one query** (the LLM server was loaded on the same GPU):

| Server | Back to back, p50 | After 3 s idle, p50 | After 8 s idle, p50 |
|---|---|---|---|
| `-ngl 0` | 23.9 ms | 28.7 ms | 30.2 ms |
| `-ngl all` | 4.2 ms | 8.1 ms | 11.1 ms |

**Cost:** 734 MiB of VRAM, thus 88 MiB more than with `-ngl 0`.

**No new encoding of the collection.** The model, the file, the prefixes and the pooling do not
change. The stored vectors and the GPU queries are in the same space: the measurements above compare
exactly these two.

`embedder.py` still refuses a NaN vector. A new GGUF file, a new quantization or a new llama.cpp
build needs this comparison again.

**Rollback:** set `-ngl 0` again in `services.toml`. Add `--device none` for a pure CPU path with no
VRAM. A long input then takes up to 1.3 s, and `EMBED_TIMEOUT_SECONDS` is 2 s.
