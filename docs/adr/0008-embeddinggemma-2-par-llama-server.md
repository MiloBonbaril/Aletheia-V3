# The RAG memory uses EmbeddingGemma 2, served by a llama-server on the CPU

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
