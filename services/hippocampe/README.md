# 📚 Hippocampe (the memory)

The hippocampe holds the persistent data of the entity. It is written in **Python**.

## 🎯 Functions

- **Episodic memory:** a PostgreSQL connector that keeps the raw message history (`role`,
  `content`, `timestamp`).
- **Semantic memory (RAG):** a Qdrant vector store. The passive recall and the function calling
  (`save_to_memory` and `get_from_memory`) fill it and read it.
- **Context construction:** for each `hippocampe.context.build` request, the service reads the
  history and does the RAG search **in parallel**. Then it publishes `hippocampe.context.ready`.
- **Failure behavior:** if one source fails, the service publishes the other source with an empty
  part (for example the history with no recall). If the publication fails, it publishes an empty
  context. The lobe_frontal continues. It does not wait. The `hippocampe.rag.query` and
  `hippocampe.rag.add` handlers always reply, also on an error.

The RAG search starts only if the prompt is not empty. A voice message that carries audio only has
an empty prompt. Thus it does not pay the cost of an embedding search.

### Embeddings

The encoder is **EmbeddingGemma 2** (`embeddinggemma-2-Q8_0.gguf`, 768 dimensions). A separate
`llama-server --embedding` serves it on the GPU, on port 8082: the `llama-server-embed` entry of
`services/terminal/services.toml`. `embedder.py` is the client. It adds the task prefixes of the
model: `task: search result | query: ` before a query, `title: none | text: ` before a memory. See
`docs/adr/0008-embeddinggemma-2-par-llama-server.md`.

The collection name is `aletheia_memory_eg2_768`: it holds the model and the dimension, because
two models never share one vector space. Each point keeps `content` and `embed_model` in its
payload. The old MiniLM collection, `aletheia_memory` (384 dimensions), stays untouched for a
rollback.

At the start, the service waits for the encoder (15 tries, 2 s apart). It stops with an error when
the encoder does not answer, or when the collection does not have the dimension of the encoder.

To copy the memories of an other collection or of an export into the current collection, encode
them again:

```bash
python migrate_embeddings.py                              # from aletheia_memory
python migrate_embeddings.py --from-dump data/export.json # from an export
```

The script keeps the point IDs and skips the points that are already present. Run it again after
each change of model or of prefix.

### Qdrant transport

At the start, the service tries the gRPC port of Qdrant. It uses gRPC when the port answers in 2 s.
If not, it uses REST for all the life of the process, and it writes one line in the log. A search and
a write have a time limit of 5 s. `migrate_embeddings.py`, `export_data.py` and `import_data.py` use
REST.

## ⚙️ Configuration and start

### Datastores

```bash
docker compose up -d      # PostgreSQL on 5432, Qdrant on 6333 and 6334
```

This `docker-compose.yml` file is separate from the file at the root of the repository. The root
file starts NATS only.

### Start

```bash
pip install -r requirements.txt
python main.py
```

The NATS address is `nats://localhost:4222` in the source code. The service does not read
`NATS_URL`.

### Environment variables (`.env`)

| Variable | Default | Function |
|---|---|---|
| `POSTGRES_URL` | `postgresql+asyncpg://aletheia:aletheia_password@localhost:5432/hippocampe` | The full database URL. |
| `QDRANT_URL` | `localhost` | The Qdrant host. |
| `QDRANT_PORT` | `6333` | The Qdrant REST port. |
| `QDRANT_GRPC_PORT` | `6334` | The Qdrant gRPC port. |
| `RAG_SCORE_THRESHOLD` | `0.75` | The minimum similarity score for a passive recall (`<recall>`). |
| `RAG_ACTIVE_SCORE_THRESHOLD` | `0.3` | The minimum similarity score for `get_from_memory`. |
| `RAG_COLLECTION` | `aletheia_memory_eg2_768` | The Qdrant collection. |
| `EMBED_URL` | `http://127.0.0.1:8082` | The `llama-server` of the encoder. |
| `EMBED_DIM` | `768` | The dimension of the vectors. The start fails on a different value. |
| `EMBED_TIMEOUT_SECONDS` | `2.0` | The timeout of one encoder request. |

The thresholds come from a measurement on the migrated collection (2026-12-08). With
EmbeddingGemma 2, a query with no relation to a memory gets a score of 0.63 to 0.73, and a
paraphrase of the correct memory gets 0.75 to 0.87. Thus a threshold below 0.73 gives the top 3
memories for almost each query. Measure again when the memory grows.

The `export_data.py` and `import_data.py` scripts use `POSTGRES_HOST`, `POSTGRES_PORT`,
`POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB`. An export writes `embed_model` and `dim`.
`import_data.py` encodes the memories again when the export comes from an other model (an export
with no `embed_model` comes from MiniLM).

## 🗄️ PostgreSQL schema and migrations

The schema of the `messages` table is in `database.py` only, as the SQLAlchemy model `Message`.
**Alembic** (`migrations/`) keeps the version history. No other file must define this schema.

- **First start, or a new database:** `python main.py` applies the migrations automatically at the
  start. The `init_db()` function calls `alembic upgrade head`. You can also do it manually:
  ```bash
  alembic upgrade head
  ```
- **A database that is older than Alembic**, where the schema is already present: mark it as
  current. Do not run the DDL again:
  ```bash
  alembic stamp head
  ```
- **To change the schema:** edit the `Message` model in `database.py`, then create the migration:
  ```bash
  alembic revision --autogenerate -m "description of the change"
  alembic upgrade head
  ```

The `export_data.py` and `import_data.py` scripts do not create the table. `import_data.py` verifies
that the table exists. If it does not exist, the script tells you to run `alembic upgrade head`.

The history read removes the audio data from the messages before it sends them. A base64 audio blob
in the history makes the `hippocampe.context.ready` message larger than the NATS `max_payload`
limit.

## 🧪 Tests

```bash
pytest tests/
```

The tests cover the removal of the audio blobs from the history, and `rag_manager.py` with a fake
encoder and a fake Qdrant client: the thresholds, the prefixes, the dimension checks at the start,
and the encoder and Qdrant failures. They also cover the write of a message, with a fake session. They
need no server.

## 🔌 NATS interface

- **Subscribes to:** `hippocampe.context.build`, `hippocampe.history.add`, `hippocampe.rag.query`
  (request-reply), `hippocampe.rag.add` (request-reply)
- **Publishes on:** `hippocampe.context.ready`
