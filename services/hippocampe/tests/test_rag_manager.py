"""RAGManager sans serveur : un faux encodeur et un faux client Qdrant."""

import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import rag_manager as rag_module  # noqa: E402
from embedder import DOCUMENT_PREFIX, QUERY_PREFIX, _parse  # noqa: E402
from rag_manager import CollectionMismatch, RAGManager  # noqa: E402


class FakeEncoder:
    def __init__(self, dim=4, fail=False):
        self.dim, self.fail, self.seen = dim, fail, []

    async def __call__(self, texts):
        self.seen.extend(texts)
        if self.fail:
            raise ConnectionError("llama-server-embed absent")
        return [[1.0] + [0.0] * (self.dim - 1) for _ in texts]


class FakeQdrant:
    def __init__(self, collections=None, hits=(), fail=False):
        self.collections = dict(collections or {})   # nom -> dimension
        self.hits, self.fail, self.upserts = list(hits), fail, []

    async def get_collections(self):
        return SimpleNamespace(collections=[SimpleNamespace(name=n) for n in self.collections])

    async def get_collection(self, name):
        size = self.collections[name]
        return SimpleNamespace(config=SimpleNamespace(params=SimpleNamespace(vectors=SimpleNamespace(size=size))))

    async def create_collection(self, collection_name, vectors_config):
        self.collections[collection_name] = vectors_config.size

    async def upsert(self, collection_name, points):
        if self.fail:
            raise RuntimeError("Qdrant absent")
        self.upserts.extend(points)

    async def search(self, collection_name, query_vector, limit):
        if self.fail:
            raise RuntimeError("Qdrant absent")
        return self.hits[:limit]


def hit(score, content):
    return SimpleNamespace(score=score, payload={"content": content})


def manager(encoder=None, client=None, dim=4, threshold=0.75):
    return RAGManager(encoder=encoder or FakeEncoder(dim), client=client or FakeQdrant(),
                      collection="c", dim=dim, score_threshold=threshold)


def run(coro):
    return asyncio.run(coro)


def test_start_cree_la_collection_a_la_dimension_de_lencodeur():
    client = FakeQdrant()
    run(manager(client=client).start(retries=1, delay=0))
    assert client.collections == {"c": 4}


def test_start_refuse_une_collection_dune_autre_dimension():
    """Le cas de la migration : l'ancienne collection MiniLM en 384 d."""
    with pytest.raises(CollectionMismatch):
        run(manager(client=FakeQdrant({"c": 384})).start(retries=1, delay=0))


def test_start_refuse_un_encodeur_dune_autre_dimension():
    with pytest.raises(CollectionMismatch):
        run(manager(encoder=FakeEncoder(dim=8), dim=4).start(retries=1, delay=0))


def test_start_echoue_si_lencodeur_ne_repond_jamais():
    with pytest.raises(RuntimeError):
        run(manager(encoder=FakeEncoder(fail=True)).start(retries=2, delay=0))


def test_le_seuil_filtre_les_resultats():
    client = FakeQdrant(hits=[hit(0.86, "a"), hit(0.76, "b"), hit(0.70, "c")])
    assert run(manager(client=client).query_memory_async("q")) == "a\nb"
    assert run(manager(client=client).query_memory_async("q", threshold=0.3)) == "a\nb\nc"


def test_tout_sous_le_seuil_donne_une_chaine_vide():
    client = FakeQdrant(hits=[hit(0.70, "c")])
    assert run(manager(client=client).query_memory_async("q")) == ""


def test_les_prefixes_de_tache_sont_ajoutes():
    enc = FakeEncoder()
    m = manager(encoder=enc, client=FakeQdrant(hits=[hit(0.9, "x")]))
    run(m.query_memory_async("bonjour"))
    run(m.add_memory_async("Milo aime le café"))
    assert enc.seen == [QUERY_PREFIX + "bonjour", DOCUMENT_PREFIX + "Milo aime le café"]


def test_le_souvenir_garde_le_texte_et_le_modele():
    client = FakeQdrant()
    run(manager(client=client).add_memory_async("un fait"))
    assert client.upserts[0].payload["content"] == "un fait"
    assert client.upserts[0].payload["embed_model"]


def test_un_encodeur_en_panne_ne_leve_pas():
    """Avant, l'exception sortait du handler et le lobe_frontal attendait 5 s."""
    m = manager(encoder=FakeEncoder(fail=True))
    assert run(m.query_memory_async("q")) == ""
    assert run(m.add_memory_async("x")).startswith("Error saving memory")


def test_qdrant_en_panne_ne_leve_pas():
    m = manager(client=FakeQdrant(fail=True))
    assert run(m.query_memory_async("q")) == ""
    assert run(m.add_memory_async("x")).startswith("Error saving memory")


def test_un_contenu_vide_nest_pas_encode():
    enc = FakeEncoder()
    m = manager(encoder=enc)
    assert run(m.add_memory_async(None)).startswith("Error saving memory")
    assert run(m.query_memory_async("")) == ""
    assert enc.seen == []


def test_parse_normalise_et_garde_lordre():
    body = {"data": [{"index": 1, "embedding": [0.0, 2.0]}, {"index": 0, "embedding": [3.0, 4.0]}]}
    assert _parse(body, 2) == [[0.6, 0.8], [0.0, 1.0]]


def test_parse_refuse_un_nan():
    with pytest.raises(ValueError):
        _parse({"data": [{"index": 0, "embedding": [float("nan"), 1.0]}]}, 1)


class FakeRemote(FakeQdrant):
    """Remplace AsyncQdrantClient : retient les options et la fermeture."""

    grpc_answers = True

    def __init__(self, **options):
        super().__init__({"c": 4})
        self.options, self.closed = options, False

    async def get_collections(self):
        if self.options.get("prefer_grpc") and not self.grpc_answers:
            raise ConnectionError("port gRPC fermé")
        return await super().get_collections()

    async def close(self):
        self.closed = True


def start_without_injected_client(monkeypatch, grpc_answers):
    created = []

    def factory(**options):
        remote = FakeRemote(**options)
        remote.grpc_answers = grpc_answers
        created.append(remote)
        return remote

    monkeypatch.setattr(rag_module, "AsyncQdrantClient", factory)
    m = RAGManager(encoder=FakeEncoder(), collection="c", dim=4)
    run(m.start(retries=1, delay=0))
    return m, created


def test_start_passe_en_grpc_quand_le_port_repond(monkeypatch):
    m, (rest, grpc_client) = start_without_injected_client(monkeypatch, grpc_answers=True)
    assert m.client is grpc_client
    assert grpc_client.options["prefer_grpc"] is True
    assert grpc_client.options["grpc_port"] == rag_module.QDRANT_GRPC_PORT
    assert rest.closed and not grpc_client.closed


def test_start_garde_rest_quand_le_port_grpc_ne_repond_pas(monkeypatch):
    m, (rest, grpc_client) = start_without_injected_client(monkeypatch, grpc_answers=False)
    assert m.client is rest
    assert grpc_client.closed and not rest.closed
