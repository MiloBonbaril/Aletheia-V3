#!/usr/bin/env python3
"""
Transfère les souvenirs RAG vers la collection du modèle d'embedding actuel.

Deux modèles ne partagent jamais un espace vectoriel : le script relit le texte
de chaque souvenir (`payload.content`), l'encode avec embedder.py (préfixe
document) et l'écrit dans la collection cible avec le même ID de point. La
source n'est pas modifiée. Un point déjà présent dans la cible est ignoré : le
script peut tourner plusieurs fois.

Usage:
    python migrate_embeddings.py                         # source: collection aletheia_memory
    python migrate_embeddings.py --source autre_coll     # une autre collection
    python migrate_embeddings.py --from-dump data/x.json # un export de export_data.py

Prérequis : Qdrant et llama-server-embed démarrés.
"""

import argparse
import json

from dotenv import load_dotenv
from qdrant_client import QdrantClient
from qdrant_client.http.models import Distance, PointStruct, VectorParams

load_dotenv()

from embedder import EMBED_MODEL, document_text, encode_sync  # noqa: E402
from rag_manager import COLLECTION_NAME, EMBED_DIM, QDRANT_PORT, QDRANT_URL  # noqa: E402

BATCH = 16


def scroll_all(client: QdrantClient, collection: str, with_payload=True) -> list:
    points, offset = [], None
    while True:
        result, offset = client.scroll(collection_name=collection, limit=100, offset=offset,
                                       with_vectors=False, with_payload=with_payload)
        points.extend(result)
        if offset is None:
            return points


def load_source(client: QdrantClient, args) -> list[tuple[str, dict]]:
    if args.from_dump:
        with open(args.from_dump, encoding="utf-8") as f:
            points = json.load(f).get("qdrant", {}).get("points", [])
        return [(str(p["id"]), p.get("payload") or {}) for p in points]
    names = [c.name for c in client.get_collections().collections]
    if args.source not in names:
        raise SystemExit(f"Collection source '{args.source}' introuvable.")
    return [(str(p.id), p.payload or {}) for p in scroll_all(client, args.source)]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", default="aletheia_memory", help="collection source")
    parser.add_argument("--from-dump", help="lire les souvenirs depuis un export JSON")
    parser.add_argument("--target", default=COLLECTION_NAME, help="collection cible")
    args = parser.parse_args()

    client = QdrantClient(host=QDRANT_URL, port=QDRANT_PORT)
    source = load_source(client, args)
    print(f"📦 {len(source)} souvenirs dans la source.")

    names = [c.name for c in client.get_collections().collections]
    if args.target not in names:
        client.create_collection(collection_name=args.target,
                                 vectors_config=VectorParams(size=EMBED_DIM, distance=Distance.COSINE))
        print(f"   Collection '{args.target}' créée ({EMBED_DIM}d).")
    else:
        size = client.get_collection(args.target).config.params.vectors.size
        if size != EMBED_DIM:
            raise SystemExit(f"La cible '{args.target}' a {size} d, EMBED_DIM vaut {EMBED_DIM}.")
    existing = {str(p.id) for p in scroll_all(client, args.target, with_payload=False)}

    todo, skipped, empty = [], 0, 0
    for pid, payload in source:
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            empty += 1
        elif pid in existing:
            skipped += 1
        else:
            todo.append((pid, payload, content))

    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        vectors = encode_sync([document_text(c) for _, _, c in batch])
        client.upsert(collection_name=args.target, points=[
            PointStruct(id=pid, vector=v, payload={**payload, "embed_model": EMBED_MODEL})
            for (pid, payload, _), v in zip(batch, vectors)
        ])

    total = client.count(collection_name=args.target, exact=True).count
    print(f"✅ {len(todo)} transférés, {skipped} déjà présents, {empty} sans texte ignorés.")
    print(f"   '{args.target}' contient {total} points ({EMBED_MODEL}, {EMBED_DIM}d).")


if __name__ == "__main__":
    main()
