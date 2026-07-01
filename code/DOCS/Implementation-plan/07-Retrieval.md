# Phase 7 — Hybrid Retrieval Node

## Goal
Given `search_query` (from Phase 6) and `product_area` (from Phase 5), return the top-5 most relevant KB chunks using BM25 + vector search fused with RRF, then re-ranked. Set `should_escalate = True` if coverage is insufficient.

---

## Files in scope

| File | Role |
|---|---|
| `code/agent/kb/retrieval.py` | All retrieval helper functions (currently a stub) |
| `code/agent/nodes/retriever.py` | LangGraph node function — orchestrates the helpers (currently a stub) |

**Do not modify** `ingestion.py` — it is already complete and owns the index build. Import from it freely.

---

## What already exists (from ingestion.py)

Before writing anything, understand what the ingestion pipeline produced:

**BM25 cache** — pickled files at `data/.bm25_cache/bm25_{product.lower()}.pkl`
- `product.lower()` is one of: `claude`, `devplatform`, `visa`
- Each pickle is a dict with three keys:
  - `"bm25"` — a `BM25Okapi` instance (from `rank_bm25`)
  - `"texts"` — `list[str]` of raw chunk texts (same order as BM25 corpus)
  - `"metadatas"` — `list[dict]` parallel to `texts`; each dict has `product`, `topic`, `article`, `source_path`, `chunk_id`, `section_title`, `last_updated`

**ChromaDB collections** — persisted at `data/.chromadb/`
- Collection names: `claude_kb`, `devplatform_kb`, `visa_kb`
- Distance metric: cosine (set at creation time as `hnsw:space=cosine`)
- Each document has the same metadata keys as the BM25 metadatas above

**Embed model** — `BAAI/bge-small-en-v1.5` (`EMBED_MODEL` constant), loaded as a `SentenceTransformer` singleton via `get_embed_model()` from `ingestion.py`. Embeddings are L2-normalised, so dot product == cosine similarity.

**Config constants** to import from `agent.utils.config`:
- `BM25_TOP_K = 20` — candidates per BM25 call
- `VECTOR_TOP_K = 20` — candidates per vector call
- `RRF_K = 60` — RRF smoothing constant
- `RERANK_TOP_K = 5` — final chunks to keep
- `RETRIEVAL_ESCALATION_THRESHOLD = 0.45`
- `BM25_CACHE_DIR`, `CHROMA_DIR`, `REPO_ROOT`

**COLLECTION_MAP** — already defined in `ingestion.py`:
```python
{"Claude": "claude_kb", "DevPlatform": "devplatform_kb", "Visa": "visa_kb"}
```
Import it rather than redefining it.

---

## Step-by-step plan

---

### Step 7.0 — Understand data flow and contracts

**Inputs arriving from state:**
- `state["search_query"]` — the rewritten keyword query (never empty, guaranteed by rewriter)
- `state["product_area"]` — one of `"Claude"`, `"DevPlatform"`, `"Visa"`, `"None"`
- `state["subject"]` — raw email subject line (used for rule-based re-ranking boosts)

**Outputs this phase must write to state:**
- `state["context_chunks"]` — `list[str]`, top-5 chunk texts (the full text including header prefix)
- `state["source_documents"]` — `list[str]`, deduplicated `source_path` values from those 5 chunks, pipe-separated when serialized (stored as a list here; serialization happens in Phase 10)
- `state["retrieval_score"]` — `float`, the best cosine similarity score across the top-5 chunks

**Side effects written to state by the quality gate:**
- `state["should_escalate"]` — `True` if `retrieval_score < 0.45`
- `state["escalation_reason"]` — `"no_kb_coverage"` (only set when escalating due to retrieval)

---

### Step 7.1 — Implement `scope_collection(product_area)` in `retrieval.py`

**Purpose:** Decide which ChromaDB collection names (and BM25 products) to query based on `product_area`.

**Logic:**
- If `product_area` is one of `"Claude"`, `"DevPlatform"`, `"Visa"` → return a list with just that one product key: `["Claude"]`, `["DevPlatform"]`, or `["Visa"]`
- If `product_area == "None"` or any other value → return all three: `["Claude", "DevPlatform", "Visa"]`

**Return type:** `list[str]` — product keys (not collection names). Collection name lookup happens at call sites via `COLLECTION_MAP`.

**Why product keys, not collection names:** BM25 cache paths also use product keys. Keeping one canonical list avoids dual lookup tables.

---

### Step 7.2 — Implement `bm25_search(query, product, top_k)` in `retrieval.py`

**Purpose:** Run a BM25 keyword search against the pre-built pickle for a given product.

**Signature:** `bm25_search(query: str, product: str, top_k: int = 20) -> list[dict]`

**Return:** A list of result dicts, each with:
- `"text"` — the chunk text
- `"metadata"` — the chunk metadata dict
- `"bm25_score"` — the raw BM25 score (float)

**Detailed steps:**

1. Construct pickle path: `BM25_CACHE_DIR / f"bm25_{product.lower()}.pkl"`
2. If the file does not exist: log a warning and return `[]`
3. Load the pickle (use `rb` mode). Extract `bm25`, `texts`, `metadatas`.
4. Tokenize query: lowercase, split on whitespace. This matches how ingestion tokenized the corpus (see `ingestion.py` line ~234: `t.lower().split()`).
5. Call `bm25.get_scores(query_tokens)` — returns a numpy array of scores, one per corpus document.
6. Get the indices of the top `top_k` scores using `numpy.argsort(scores)[::-1][:top_k]`.
7. Filter out any results where `scores[idx] <= 0.0` — zero scores mean no token overlap.
8. Build and return the result list from those indices.

**Error handling:** Wrap the entire function in a try/except. On any error (corrupt pickle, missing file), log a warning and return `[]`. The caller handles fallback.

---

### Step 7.3 — Implement `vector_search(query, product, top_k)` in `retrieval.py`

**Purpose:** Run a semantic vector search against a ChromaDB collection.

**Signature:** `vector_search(query: str, product: str, top_k: int = 20) -> list[dict]`

**Return:** Same shape as `bm25_search` results, but with `"vector_score"` instead of `"bm25_score"`.

**Note on score sign:** ChromaDB returns cosine _distance_ in `.query()` results under `distances`. Distance = 1 − similarity (since vectors are L2-normalised). Convert: `similarity = 1.0 - distance`.

**Detailed steps:**

1. Get the collection: `get_collection(product)` (imported from `ingestion.py`)
2. Embed the query: call `embed_texts([query])` from `ingestion.py` — returns `list[list[float]]`, take index `[0]`
3. Call `collection.query(query_embeddings=[query_vector], n_results=top_k, include=["documents", "metadatas", "distances"])`
4. ChromaDB returns nested lists (one list per query). Unpack the first: `documents[0]`, `metadatas[0]`, `distances[0]`
5. Convert distances to similarities and build result dicts
6. Filter results where `vector_score < 0.0` (should not happen with L2-normalised embeddings, but guard anyway)

**Error handling:** Wrap in try/except. On ChromaDB failure, log warning, return `[]`. The caller handles fallback.

**Performance note:** `embed_texts` loads the model lazily on first call (singleton). Subsequent calls are fast. Do not re-instantiate the model here.

---

### Step 7.4 — Implement `rrf_fusion(bm25_results, vector_results, k)` in `retrieval.py`

**Purpose:** Merge two ranked lists of chunks into a single unified ranking using Reciprocal Rank Fusion. RRF is robust when scores from different systems are not calibrated on the same scale — it only uses rank position, not raw scores.

**Signature:** `rrf_fusion(bm25_results: list[dict], vector_results: list[dict], k: int = 60) -> list[dict]`

**Return:** A list of result dicts, each with a `"rrf_score"` field and the union of `"bm25_score"` / `"vector_score"` where available. Sorted descending by `"rrf_score"`.

**Algorithm:**

1. Build a score accumulator: `scores: dict[str, float]` keyed by `chunk_id`
2. Build a lookup: `chunks_by_id: dict[str, dict]` to retrieve the full dict by `chunk_id`
3. For each ranked list (BM25 and vector separately):
   - Iterate with `enumerate(results, start=1)` to get 1-based rank `r`
   - Add `1.0 / (k + r)` to `scores[chunk_id]`
   - Store the full result in `chunks_by_id` (first occurrence wins for deduplication)
4. Sort `scores.items()` by value descending
5. Build return list from sorted order, attaching `rrf_score` to each dict

**Deduplication:** The same chunk may appear in both BM25 and vector results. The RRF accumulator handles this naturally — it just adds to the score for the same `chunk_id`.

**Edge cases:**
- If `bm25_results` is empty: RRF reduces to just ranking by vector position (and vice versa)
- If both are empty: return `[]`

**Do not apply a top-K cutoff here.** Return all fused candidates. The caller (reranker) applies the final cutoff.

---

### Step 7.5 — Implement `rerank(candidates, query_embedding, subject_keywords, product_area)` in `retrieval.py`

**Purpose:** Apply rule-based boosts on top of the RRF scores and return the top-5 chunks.

**Signature:**
```
rerank(
    candidates: list[dict],
    query_embedding: list[float],
    subject_keywords: set[str],
    product_area: str,
    top_k: int = 5,
) -> list[dict]
```

**Return:** The top `top_k` result dicts, sorted by final score descending. Each dict has a `"final_score"` field.

**Scoring formula:**

```
final_score = rrf_score
            + 0.10  (if chunk's product matches product_area)
            + 0.05  (if any subject keyword appears in chunk text)
```

**Detailed steps:**

1. Extract `subject_keywords` by splitting subject on whitespace, lowercasing, filtering tokens shorter than 3 chars (caller provides this pre-computed — see retriever node)
2. For each candidate:
   a. Start with `score = candidate["rrf_score"]`
   b. Check product match: `candidate["metadata"]["product"] == product_area` — if yes, add 0.10
   c. Check subject match: iterate `subject_keywords`, check if any `kw in candidate["text"].lower()` — if yes, add 0.05 (add once even if multiple keywords match)
   d. Store as `"final_score"`
3. Sort by `"final_score"` descending
4. Return `candidates[:top_k]`

**Why only 0.05 for subject match:** Subject lines are user-written and often misleading (the classifier already accounts for this). The boost is a soft signal, not a hard gate.

---

### Step 7.6 — Implement `retrieve(state)` node in `nodes/retriever.py`

**Purpose:** The LangGraph node that orchestrates the full retrieval pipeline. This is the only function called from `graph.py`.

**Signature:** `retrieve(state: TicketState) -> TicketState`

**Detailed steps:**

#### 7.6.1 — Extract inputs
```
search_query  = state["search_query"]
product_area  = state.get("product_area", "None") or "None"
subject       = state.get("subject", "") or ""
```

#### 7.6.2 — Determine products to query
Call `scope_collection(product_area)` to get a list of product keys. This drives both BM25 and vector search.

#### 7.6.3 — Embed query once
Embed `search_query` once using `embed_texts([search_query])[0]`. Re-use this vector for all vector searches — do not re-embed per product. Cache it in a local variable `query_embedding`.

#### 7.6.4 — Run BM25 per product (with fallback tracking)
For each product in the scoped list:
- Call `bm25_search(search_query, product, top_k=BM25_TOP_K)`
- If the call returns `[]`, record this product as a BM25 failure in a local set `bm25_failed`

Collect all BM25 results into a single flat list `all_bm25`. Since different products have separate corpora, there is no cross-product deduplication concern at this stage — chunk IDs are globally unique (they include the source path).

#### 7.6.5 — Run vector search per product (with fallback tracking)
Same pattern:
- Call `vector_search(search_query, product, top_k=VECTOR_TOP_K)` using the pre-computed embedding
- Track `vector_failed` products
- Collect into `all_vector`

#### 7.6.6 — Fallback logic
After all searches:
- If `all_bm25` is empty AND `all_vector` is empty: log a critical warning. Set emergency output: `context_chunks=[]`, `source_documents=[]`, `retrieval_score=0.0`, `should_escalate=True`, `escalation_reason="no_kb_coverage"`. Return early.
- If `all_bm25` is empty but `all_vector` is not: log a warning `"BM25 unavailable, falling back to vector-only"`. Proceed with only vector results.
- If `all_vector` is empty but `all_bm25` is not: log a warning `"ChromaDB unavailable, falling back to BM25-only"`. Proceed with only BM25 results.

#### 7.6.7 — RRF fusion
Call `rrf_fusion(all_bm25, all_vector, k=RRF_K)`. This gives a unified ranked list.

#### 7.6.8 — Prepare subject keywords for re-ranking
```python
subject_keywords = {
    tok.lower() for tok in subject.split()
    if len(tok) >= 3
}
```

#### 7.6.9 — Re-rank
Call `rerank(fused_candidates, query_embedding, subject_keywords, product_area, top_k=RERANK_TOP_K)`. Store result as `top_chunks`.

#### 7.6.10 — Extract retrieval_score
`retrieval_score` is the `vector_score` of the best chunk (index 0) if it exists in the top chunk's dict, otherwise fall back to `final_score`. The rationale: vector similarity is the calibrated cosine metric; RRF and final scores are ordinal. If the top chunk has no `vector_score` (BM25-only fallback), use `final_score` as a proxy.

If `top_chunks` is empty: `retrieval_score = 0.0`

#### 7.6.11 — Build context_chunks and source_documents
- `context_chunks` = `[chunk["text"] for chunk in top_chunks]`
- `source_documents` = deduplicated list of `chunk["metadata"]["source_path"]` values, preserving order of first appearance (use `dict.fromkeys()` pattern)

#### 7.6.12 — Apply quality gate
```python
should_escalate = retrieval_score < RETRIEVAL_ESCALATION_THRESHOLD
escalation_reason = "no_kb_coverage" if should_escalate else state.get("escalation_reason", "")
```

Note: do not clobber an existing `escalation_reason` that was set upstream (e.g., by the safety node). Only set it if escalating.

#### 7.6.13 — Return updated state
```python
return {
    **state,
    "context_chunks":    context_chunks,
    "source_documents":  source_documents,
    "retrieval_score":   retrieval_score,
    "should_escalate":   should_escalate,
    "escalation_reason": escalation_reason,
}
```

---

### Step 7.7 — Logging

Add structured log lines at key points (use `logging.getLogger(__name__)`):

- After scope: `"retriever | product_area=%s scoped_products=%s"` 
- After BM25 + vector: `"retriever | bm25=%d hits vector=%d hits"` (counts of raw results)
- After rerank: `"retriever | top_chunk_score=%.3f source=%s"` (score and source_path of best chunk)
- If quality gate fires: `"retriever | ESCALATING retrieval_score=%.3f < threshold=%.2f"`
- On any fallback: use `logger.warning()`

Never log the actual chunk text — it may contain user PII.

---

### Step 7.8 — Multi-product interleaving (product_area = "None")

When `product_area == "None"`, all three products are queried. RRF naturally interleaves them. No special code is needed — `scope_collection` returns all three, BM25 and vector run three times each, and RRF fuses all 60 candidates together.

The product match boost in `rerank` will be skipped (since `product_area == "None"` won't match any chunk's product). This is correct — when we don't know the product, we should not bias toward any domain.

---

### Step 7.9 — Verify integration with existing singletons

The ingestion pipeline uses module-level singletons (`_embed_model`, `_chroma_client`, `_collections`) in `ingestion.py`. When `retrieval.py` calls `get_embed_model()`, `embed_texts()`, and `get_collection()`, it re-uses the same singletons — there is no double-loading of the model or double-opening of ChromaDB.

Verify the import path: `from agent.kb.ingestion import embed_texts, get_collection, COLLECTION_MAP`

Do not import `build_index` in the retriever — it is only called from `main.py` at startup.

---

### Step 7.10 — Testing checklist (manual, no code)

Before marking Phase 7 complete, verify each of the following by running the pipeline on specific tickets:

| Test | Expected outcome |
|---|---|
| Query "Claude billing subscription" with `product_area="Claude"` | Top chunks come from `data/claude/` pricing or billing docs |
| Query with `product_area="Visa"` | Top chunks come from `data/visa/` only |
| Query with `product_area="None"` | Top chunks span all three domains proportionally |
| Query on a topic with no KB coverage (e.g. "moon landing conspiracy") | `retrieval_score < 0.45`, `should_escalate=True`, `escalation_reason="no_kb_coverage"` |
| BM25 pickle missing (rename file temporarily) | Falls back to vector-only, logs warning |
| ChromaDB unavailable (wrong path in config temporarily) | Falls back to BM25-only, logs warning |
| Subject contains keywords present in the correct chunk | That chunk ranks higher than it would without the 0.05 boost |
| `product_area` in chunk matches expected domain | Product-match boost promotes domain-correct chunks |

---

## Dependency map

```
retriever.py (node)
    └── retrieval.py (helpers)
            ├── ingestion.py  ← embed_texts(), get_collection(), COLLECTION_MAP
            ├── config.py     ← BM25_TOP_K, VECTOR_TOP_K, RRF_K, RERANK_TOP_K,
            │                    RETRIEVAL_ESCALATION_THRESHOLD, BM25_CACHE_DIR
            ├── rank_bm25     ← BM25Okapi (already in requirements)
            └── chromadb      ← already in requirements
```

---

## Common mistakes to avoid

- **Re-embedding per product:** embed the query once before the loop, pass the vector to `vector_search`. Embedding is the slowest operation here.
- **Using distance as similarity without converting:** ChromaDB returns distances (0=identical, 2=opposite for cosine). Always do `similarity = 1.0 - distance`.
- **Clobbering upstream escalation:** only write `escalation_reason` if you are the one escalating. Use `state.get("escalation_reason", "")` as the else branch.
- **Returning raw BM25 scores in `retrieval_score`:** BM25 scores are TF-IDF-derived and not on the 0–1 scale. Only `vector_score` (cosine similarity) is used for the quality gate.
- **Logging chunk text:** chunks may contain user message content echoed in the KB header or adjacent context. Log only scores and source paths.
- **Forgetting to handle `top_chunks = []`:** possible if both BM25 and vector return empty results despite earlier guards (e.g., all scores filtered as zero). Guard before extracting index 0.
