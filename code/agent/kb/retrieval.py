from __future__ import annotations

import logging
import pickle

import numpy as np
from chromadb.api.types import IncludeEnum

from agent.kb.ingestion import embed_texts, get_collection
from agent.utils.config import BM25_CACHE_DIR

logger = logging.getLogger(__name__)


def scope_collection(product_area: str) -> list[str]:
    if product_area in ("Claude", "DevPlatform", "Visa"):
        return [product_area]
    return ["Claude", "DevPlatform", "Visa"]


def bm25_search(query: str, product: str, top_k: int = 20) -> list[dict]:
    pkl_path = BM25_CACHE_DIR / f"bm25_{product.lower()}.pkl"
    if not pkl_path.exists():
        logger.warning("bm25_search | pickle not found: %s", pkl_path)
        return []
    try:
        with open(pkl_path, "rb") as f:
            cache = pickle.load(f)
        bm25 = cache["bm25"]
        texts = cache["texts"]
        metadatas = cache["metadatas"]

        query_tokens = query.lower().split()
        scores = bm25.get_scores(query_tokens)
        top_indices = np.argsort(scores)[::-1][:top_k]

        results = []
        for idx in top_indices:
            if scores[idx] <= 0.0:
                continue
            results.append({
                "text": texts[idx],
                "metadata": metadatas[idx],
                "bm25_score": float(scores[idx]),
            })
        return results
    except Exception as exc:
        logger.warning("bm25_search | error loading %s: %s", pkl_path, exc)
        return []


def vector_search(
    query: str,
    product: str,
    top_k: int = 20,
    query_embedding: list[float] | None = None,
) -> list[dict]:
    try:
        collection = get_collection(product)
        query_vector = query_embedding if query_embedding is not None else embed_texts([query])[0]
        result = collection.query(
            query_embeddings=[query_vector],
            n_results=top_k,
            include=[
                IncludeEnum.documents,
                IncludeEnum.metadatas,
                IncludeEnum.distances,
                IncludeEnum.embeddings,
            ],
        )
        documents = (result["documents"] or [[]])[0]
        metadatas = (result["metadatas"] or [[]])[0]
        distances = (result["distances"] or [[]])[0]
        embeddings = (result["embeddings"] or [[]])[0]

        results = []
        for doc, meta, dist, emb in zip(documents, metadatas, distances, embeddings):
            similarity = 1.0 - dist
            if similarity < 0.0:
                continue
            results.append({
                "text": doc,
                "metadata": meta,
                "vector_score": similarity,
                "embedding": emb,
            })
        return results
    except Exception as exc:
        logger.warning("vector_search | error for product %s: %s", product, exc)
        return []


def rrf_fusion(bm25_results: list[dict], vector_results: list[dict], k: int = 60) -> list[dict]:
    scores: dict[str, float] = {}
    chunks_by_id: dict[str, dict] = {}
    # Track the best vector_score per chunk separately so it survives even when
    # the BM25 version (which lacks vector_score) is stored first in chunks_by_id.
    vector_scores: dict[str, float] = {}
    # Track stored embeddings per chunk separately for the same reason.
    stored_embeddings: dict[str, list[float]] = {}

    for ranked_list in (bm25_results, vector_results):
        for rank, item in enumerate(ranked_list, start=1):
            chunk_id = item["metadata"]["chunk_id"]
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
            if chunk_id not in chunks_by_id:
                chunks_by_id[chunk_id] = item
            if "vector_score" in item:
                vs = item["vector_score"]
                if vs > vector_scores.get(chunk_id, -1.0):
                    vector_scores[chunk_id] = vs
            if "embedding" in item and chunk_id not in stored_embeddings:
                stored_embeddings[chunk_id] = item["embedding"]

    sorted_ids = sorted(scores, key=lambda cid: scores[cid], reverse=True)
    fused = []
    for cid in sorted_ids:
        item = dict(chunks_by_id[cid])
        item["rrf_score"] = scores[cid]
        if cid in vector_scores:
            item["vector_score"] = vector_scores[cid]
        if cid in stored_embeddings:
            item["embedding"] = stored_embeddings[cid]
        fused.append(item)
    return fused


def rerank(
    candidates: list[dict],
    query_embedding: list[float],
    subject_keywords: set[str],
    product_area: str,
    top_k: int = 5,
) -> list[dict]:
    # vector_score (cosine similarity, 0–1) is the primary semantic signal.
    # rrf_score is ~0.016 at rank-1 — it acts only as a tiebreaker.
    # Previously using rrf_score as the base made the +0.10 product-area bonus
    # the dominant term (6× the base), which caused BM25-keyword-matched chunks
    # with weak semantic relevance to outscore genuinely relevant chunks.
    for item in candidates:
        vector_score = item.get("vector_score", 0.0)
        score = vector_score + item["rrf_score"]
        if item["metadata"].get("product") == product_area:
            score += 0.02
        chunk_lower = item["text"].lower()
        if any(kw in chunk_lower for kw in subject_keywords):
            score += 0.01
        item["final_score"] = score

    candidates.sort(key=lambda x: x["final_score"], reverse=True)
    return candidates[:top_k]
