import asyncio
import os
import uuid
from qdrant_client import AsyncQdrantClient
from qdrant_client.http.models import Distance, VectorParams, PointStruct

from embedder import EMBED_MODEL, AsyncEmbedder, document_text, query_text

QDRANT_URL = os.getenv("QDRANT_URL", "localhost")
QDRANT_PORT = int(os.getenv("QDRANT_PORT", "6333"))
QDRANT_GRPC_PORT = int(os.getenv("QDRANT_GRPC_PORT", "6334"))
# Le client gRPC de qdrant-client n'a pas d'échéance par défaut : on garde les 5 s de REST.
QDRANT_TIMEOUT_SECONDS = 5.0
GRPC_PROBE_TIMEOUT_SECONDS = 2.0
# Le nom porte le modèle et la dimension : deux modèles ne partagent jamais un espace
# vectoriel. L'ancienne collection MiniLM (`aletheia_memory`, 384 d) reste intacte.
COLLECTION_NAME = os.getenv("RAG_COLLECTION", "aletheia_memory_eg2_768")
EMBED_DIM = int(os.getenv("EMBED_DIM", "768"))
# Seuils mesurés sur la collection migrée (2026-12-08) : avec EmbeddingGemma 2, une
# requête sans rapport obtient déjà 0,63 à 0,73, une paraphrase du bon souvenir 0,75 à
# 0,87. Le 0,5 de MiniLM remplirait <recall> à chaque tour.
RAG_SCORE_THRESHOLD = float(os.getenv("RAG_SCORE_THRESHOLD", "0.75"))
# Le rappel actif (get_from_memory) : le LLM le demande exprès, d'où un seuil bas.
RAG_ACTIVE_SCORE_THRESHOLD = float(os.getenv("RAG_ACTIVE_SCORE_THRESHOLD", "0.3"))
RAG_LIMIT = 3


class CollectionMismatch(RuntimeError):
    """La collection existe avec une autre dimension que l'encodeur."""


class RAGManager:
    def __init__(self, encoder=None, client=None, collection: str = COLLECTION_NAME,
                 dim: int = EMBED_DIM, score_threshold: float = RAG_SCORE_THRESHOLD):
        # L'encodeur est un appel asynchrone list[str] -> list[list[float]] (normalisés).
        self.encoder = encoder or AsyncEmbedder()
        self.client = client or AsyncQdrantClient(host=QDRANT_URL, port=QDRANT_PORT)
        # Un client injecté (tests) reste tel quel : start() ne cherche gRPC que sans lui.
        self._prefer_grpc = client is None
        self.collection = collection
        self.dim = dim
        self.score_threshold = score_threshold

    async def start(self, retries: int = 15, delay: float = 2.0):
        """Chauffe l'encodeur (attend llama-server), vérifie sa dimension, puis la collection.
        Lève une exception si l'encodeur ne répond pas ou si une dimension ne concorde pas :
        un démarrage silencieux donnait un <recall> toujours vide (audit 2026-12-08, F1)."""
        for i in range(retries):
            try:
                vector = (await self.encoder([query_text("warmup")]))[0]
                break
            except Exception as e:
                print(f"L'encodeur n'est pas encore prêt ({e})... ({i + 1}/{retries})")
                await asyncio.sleep(delay)
        else:
            raise RuntimeError("Encodeur d'embeddings injoignable (llama-server-embed est-il lancé ?)")
        if len(vector) != self.dim:
            raise CollectionMismatch(f"L'encodeur renvoie {len(vector)} d, EMBED_DIM vaut {self.dim}.")
        print(f"✅ Encodeur {EMBED_MODEL} prêt (dim={self.dim})")
        await self.connect_qdrant()
        await self.ensure_collection()

    async def connect_qdrant(self):
        """Passe Qdrant en gRPC (environ trois fois plus rapide que REST). Garde le client
        REST si le port gRPC ne répond pas. Le choix se fait une fois, au démarrage."""
        if not self._prefer_grpc:
            return
        grpc_client = None
        try:
            grpc_client = AsyncQdrantClient(host=QDRANT_URL, port=QDRANT_PORT,
                                            grpc_port=QDRANT_GRPC_PORT, prefer_grpc=True)
            await asyncio.wait_for(grpc_client.get_collections(), GRPC_PROBE_TIMEOUT_SECONDS)
        except Exception as e:
            print(f"[RAG] gRPC indisponible sur le port {QDRANT_GRPC_PORT} ({type(e).__name__}), repli sur REST.")
            if grpc_client is not None:
                await grpc_client.close()
            return
        await self.client.close()
        self.client = grpc_client
        print(f"✅ Qdrant en gRPC (port {QDRANT_GRPC_PORT})")

    async def ensure_collection(self):
        """Crée la collection si elle manque ; refuse une collection d'une autre dimension."""
        collections = await self.client.get_collections()
        names = [coll.name for coll in collections.collections]
        if self.collection not in names:
            await self.client.create_collection(
                collection_name=self.collection,
                vectors_config=VectorParams(size=self.dim, distance=Distance.COSINE),
            )
            print(f"Collection '{self.collection}' created in Qdrant ({self.dim}d).")
            return
        info = await self.client.get_collection(self.collection)
        size = info.config.params.vectors.size
        if size != self.dim:
            raise CollectionMismatch(
                f"La collection '{self.collection}' a {size} d, l'encodeur {self.dim} d. "
                "Lance migrate_embeddings.py ou change RAG_COLLECTION.")
        print(f"Collection '{self.collection}' already exists in Qdrant ({size}d).")

    async def add_memory_async(self, content: str) -> str:
        print(f"[RAG] Adding memory: {content}")
        if not isinstance(content, str) or not content.strip():
            return "Error saving memory: empty content."
        try:
            vector = (await self.encoder([document_text(content)]))[0]
            await asyncio.wait_for(self.client.upsert(
                collection_name=self.collection,
                points=[PointStruct(id=str(uuid.uuid4()), vector=vector,
                                    payload={"content": content, "embed_model": EMBED_MODEL})],
            ), QDRANT_TIMEOUT_SECONDS)
            return f'Successfully saved: "{content}" in the RAG memory.'
        except Exception as e:
            print(f"[RAG] Error saving memory: {e}")
            return f"Error saving memory: {e}"

    async def query_memory_async(self, prompt: str, limit: int = RAG_LIMIT, threshold: float = None) -> str:
        print(f"[RAG] Querying memory for: {prompt}")
        if not isinstance(prompt, str) or not prompt.strip():
            return ""
        if threshold is None:
            threshold = self.score_threshold
        try:
            vector = (await self.encoder([query_text(prompt)]))[0]
            search_result = await asyncio.wait_for(self.client.search(
                collection_name=self.collection,
                query_vector=vector,
                limit=limit,
            ), QDRANT_TIMEOUT_SECONDS)
        except Exception as e:
            print("[RAG] Error querying memories: ", e)
            return ""

        if not search_result:
            print("[RAG] No relevant recent memories found.")
            return ""

        # Filtrage par score de pertinence
        filtered = [hit for hit in search_result if hit.score >= threshold]
        if not filtered:
            print(f"[RAG] All results below threshold ({threshold}).")
            return ""

        results = [hit.payload['content'] for hit in filtered]
        print(f"[RAG] {len(filtered)} results (threshold={threshold}): {results}")
        return "\n".join(results)


rag_manager = RAGManager()
