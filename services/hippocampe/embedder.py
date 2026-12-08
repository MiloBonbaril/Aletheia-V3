"""L'encodeur de la mémoire RAG : EmbeddingGemma 2 (Q8_0) servi par llama-server.

Le GGUF ne se charge pas dans sentence-transformers : un llama-server en mode
`--embedding` le sert sur EMBED_URL (entrée `llama-server-embed` de
services/terminal/services.toml, sur CPU). Voir docs/adr/0008.

Le modèle attend un préfixe de tâche (fiche du modèle, « Task Instruction
Prefixes ») : la recherche est asymétrique, un préfixe pour les requêtes et un
autre pour les souvenirs. llama-server ne les ajoute pas. Changer un préfixe
impose de ré-encoder toute la collection (migrate_embeddings.py).
"""

import math
import os

import httpx

EMBED_URL = os.getenv("EMBED_URL", "http://127.0.0.1:8082").rstrip("/")
EMBED_MODEL = "embeddinggemma-2-Q8_0"
EMBED_TIMEOUT_SECONDS = float(os.getenv("EMBED_TIMEOUT_SECONDS", "2.0"))

QUERY_PREFIX = "task: search result | query: "
DOCUMENT_PREFIX = "title: none | text: "


def query_text(text: str) -> str:
    return QUERY_PREFIX + text


def document_text(text: str) -> str:
    return DOCUMENT_PREFIX + text


def _parse(body: dict, expected: int) -> list[list[float]]:
    """Les vecteurs dans l'ordre des entrées, normalisés (L2), sans NaN."""
    data = sorted(body["data"], key=lambda d: d["index"])
    if len(data) != expected:
        raise ValueError(f"{len(data)} vecteurs reçus pour {expected} textes")
    vectors = []
    for item in data:
        v = item["embedding"]
        norm = math.sqrt(sum(x * x for x in v))
        # Un NaN passe l'écriture Qdrant sans erreur et fausse toutes les recherches.
        if not math.isfinite(norm) or norm == 0:
            raise ValueError("vecteur invalide (NaN ou nul) renvoyé par l'encodeur")
        vectors.append([x / norm for x in v])
    return vectors


class AsyncEmbedder:
    """Client asynchrone : n'occupe pas la boucle pendant l'encodage."""

    def __init__(self, url: str = EMBED_URL, timeout: float = EMBED_TIMEOUT_SECONDS):
        self.url = url
        self._client = httpx.AsyncClient(timeout=timeout)

    async def __call__(self, texts: list[str]) -> list[list[float]]:
        r = await self._client.post(f"{self.url}/v1/embeddings", json={"input": texts})
        r.raise_for_status()
        return _parse(r.json(), len(texts))


def encode_sync(texts: list[str], url: str = EMBED_URL, timeout: float = 30.0) -> list[list[float]]:
    """Version synchrone, pour les scripts (migration, import)."""
    r = httpx.post(f"{url}/v1/embeddings", json={"input": texts}, timeout=timeout)
    r.raise_for_status()
    return _parse(r.json(), len(texts))
