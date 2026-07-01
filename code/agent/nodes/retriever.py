from __future__ import annotations

import logging

from agent.kb.ingestion import embed_texts
from agent.kb.retrieval import bm25_search, rrf_fusion, rerank, scope_collection, vector_search
from agent.state import TicketState
from agent.utils.config import (
    BM25_TOP_K,
    RERANK_TOP_K,
    REPO_ROOT,
    RETRIEVAL_ESCALATION_THRESHOLD,
    RRF_K,
    VECTOR_TOP_K,
)

logger = logging.getLogger(__name__)


def retrieve(state: TicketState) -> TicketState:
    # ── Retrieval gate ────────────────────────────────────────────────────────
    # Adversarial, invalid, and out_of_scope tickets must never populate
    # source_documents with KB paths.
    #
    # WHY: (1) Adversarial tickets are prompt injections or KB-extraction probes —
    # returning citations leaks corpus structure to the attacker.
    # (2) Invalid tickets (spam/gibberish) produce random semantic matches that
    # would show up as fabricated citations in the output.
    # (3) Out-of-scope tickets have no relevant KB content; citations would be
    # misleading and imply support we do not offer.
    #
    # The decide node handles escalation for these paths without needing retrieval.
    # Out-of-scope already guards against no_kb_coverage escalation in decider.py.
    _SKIP_RETRIEVAL_TYPES = {"invalid", "out_of_scope"}
    if state.get("is_adversarial") or state.get("request_type") in _SKIP_RETRIEVAL_TYPES:
        logger.info(
            "retriever | skipping retrieval — is_adversarial=%s request_type=%s",
            state.get("is_adversarial"), state.get("request_type"),
        )
        return {
            **state,
            "context_chunks":    [],
            "chunk_embeddings":  [],
            "source_documents":  [],
            "retrieval_score":   0.0,
            "should_escalate":   state.get("should_escalate", False),
            "escalation_reason": state.get("escalation_reason", ""),
        }

    search_query = state["search_query"]
    product_area = state.get("product_area", "None") or "None"
    subject = state.get("subject", "") or ""

    products = scope_collection(product_area)
    logger.info("retriever | product_area=%s scoped_products=%s", product_area, products)

    query_embedding = embed_texts([search_query])[0]

    all_bm25: list[dict] = []
    bm25_failed: set[str] = set()
    for product in products:
        results = bm25_search(search_query, product, top_k=BM25_TOP_K)
        if not results:
            bm25_failed.add(product)
        else:
            all_bm25.extend(results)

    all_vector: list[dict] = []
    vector_failed: set[str] = set()
    for product in products:
        results = vector_search(search_query, product, top_k=VECTOR_TOP_K, query_embedding=query_embedding)
        if not results:
            vector_failed.add(product)
        else:
            all_vector.extend(results)

    logger.info("retriever | bm25=%d hits vector=%d hits", len(all_bm25), len(all_vector))

    if not all_bm25 and not all_vector:
        logger.critical("retriever | both BM25 and vector returned empty — escalating")
        return {
            **state,
            "context_chunks": [],
            "chunk_embeddings": [],
            "source_documents": [],
            "retrieval_score": 0.0,
            "should_escalate": True,
            "escalation_reason": "no_kb_coverage",
        }

    if not all_bm25:
        logger.warning("retriever | BM25 unavailable, falling back to vector-only")
    elif not all_vector:
        logger.warning("retriever | ChromaDB unavailable, falling back to BM25-only")

    fused = rrf_fusion(all_bm25, all_vector, k=RRF_K)

    subject_keywords = {tok.lower() for tok in subject.split() if len(tok) >= 3}

    top_chunks = rerank(fused, query_embedding, subject_keywords, product_area, top_k=RERANK_TOP_K)

    if top_chunks:
        # Use the highest vector_score across all top chunks.  RRF final_scores are
        # ~0.016 at rank-1 and are NOT comparable to the 0.45 cosine threshold — using
        # them as a fallback caused BM25-only top hits to always trigger false escalation.
        vector_scores = [c["vector_score"] for c in top_chunks if "vector_score" in c]
        retrieval_score = max(vector_scores) if vector_scores else 0.0
        logger.info(
            "retriever | top_chunk_score=%.3f source=%s",
            retrieval_score,
            top_chunks[0]["metadata"].get("source_path", "unknown"),
        )
    else:
        retrieval_score = 0.0

    # ── Path existence validation ─────────────────────────────────────────────
    # source_path values are stored relative to REPO_ROOT (e.g. "data/claude/...").
    # Files can be deleted or renamed after indexing; citing a dead path in the
    # response would be misleading and could confuse downstream grounding checks.
    # Filter now, before any LLM or tool call sees the chunk list.
    valid_chunks: list[dict] = []
    for chunk in top_chunks:
        rel = chunk["metadata"].get("source_path", "")
        if rel and (REPO_ROOT / rel).exists():
            valid_chunks.append(chunk)
        else:
            logger.warning("retriever | source path no longer on disk, dropping chunk: %s", rel)

    if len(valid_chunks) < len(top_chunks):
        dropped = len(top_chunks) - len(valid_chunks)
        logger.warning("retriever | dropped %d/%d chunks due to missing source files", dropped, len(top_chunks))
        # Recompute retrieval_score from the surviving chunks only so the
        # escalation threshold reflects actual usable coverage.
        if valid_chunks:
            surviving_scores = [c["vector_score"] for c in valid_chunks if "vector_score" in c]
            retrieval_score = max(surviving_scores) if surviving_scores else 0.0
        else:
            retrieval_score = 0.0

    context_chunks = [chunk["text"] for chunk in valid_chunks]
    source_documents = list(
        dict.fromkeys(chunk["metadata"]["source_path"] for chunk in valid_chunks)
    )

    # Collect stored embeddings from the vector index.  Chunks that only
    # appeared in BM25 results (not in the top-20 vector results) won't have
    # a stored embedding; batch-embed those in a single fallback call so the
    # generator never needs to re-embed any chunk.
    raw_embeddings: list[list[float] | None] = [
        chunk.get("embedding") for chunk in valid_chunks
    ]
    missing = [i for i, e in enumerate(raw_embeddings) if e is None]
    if missing:
        logger.info("retriever | back-filling %d BM25-only chunk embeddings", len(missing))
        recomputed = embed_texts([context_chunks[i] for i in missing])
        for idx, emb in zip(missing, recomputed):
            raw_embeddings[idx] = emb
    chunk_embeddings: list[list[float]] = raw_embeddings  # type: ignore[assignment]

    should_escalate = retrieval_score < RETRIEVAL_ESCALATION_THRESHOLD
    if should_escalate:
        escalation_reason = "no_kb_coverage"
        logger.info(
            "retriever | ESCALATING retrieval_score=%.3f < threshold=%.2f",
            retrieval_score,
            RETRIEVAL_ESCALATION_THRESHOLD,
        )
    else:
        escalation_reason = state.get("escalation_reason", "")

    return {
        **state,
        "context_chunks": context_chunks,
        "chunk_embeddings": chunk_embeddings,
        "source_documents": source_documents,
        "retrieval_score": retrieval_score,
        "should_escalate": should_escalate,
        "escalation_reason": escalation_reason,
    }
