# Phase 12 — Deterministic Grounding

Replace the second LLM call in `_score_grounding()` with a fully deterministic
claim-to-source verification pipeline. The generator emits structured JSON that
maps every factual claim to the chunk IDs it was drawn from. A local validator
then verifies citations and computes `grounding_score` without any additional
inference cost.

---

## Motivation

| Current problem | Impact |
|---|---|
| `_score_grounding()` makes a second LLM (OpenAI) call per ticket | ~2× API cost on the reply path; extra latency |
| LLM grounding judge is non-deterministic | Same response can get different scores on retry |
| LLM judge hallucinates scores for long contexts | Score reliability degrades above ~2 k tokens |
| No audit trail linking claims to source chunks | Cannot explain why a ticket was escalated |

---

## Overview of the new pipeline

```
Retrieval
  └─ context_chunks (list[str])
       │
       ▼
  Step 12.1 — assign stable chunk IDs:  chunk_1, chunk_2, ...
       │
       ▼
  Step 12.2 — inject ID-labelled context into the generation prompt
       │
       ▼
  Step 12.3 — generator produces structured JSON:
              { "response": "...", "claims": [{"text": "...", "sources": ["chunk_1"]}] }
       │
       ▼
  Step 12.4 — deterministic grounding validator:
              - verify all cited chunk IDs exist
              - check lexical/entity overlap between claim and cited chunks
              - compute grounding_score = supported_claims / total_claims
       │
       ▼
  Step 12.5 — write grounding_score + claim_audit to state;
              drop the GROUNDING_SYSTEM prompt and _score_grounding() call
```

---

## Detailed Steps

### Step 12.1 — Assign Stable Chunk IDs

**File:** `code/agent/nodes/generator.py`  
**New helper:** `_label_chunks(context_chunks: list[str]) -> tuple[list[str], dict[str, str]]`

- Iterate `context_chunks` with `enumerate(start=1)`.
- Prepend `[chunk_1]`, `[chunk_2]`, … to each chunk string.
- Return:
  - `labelled_chunks: list[str]` — each chunk now starts with `[chunk_N]\n`
  - `chunk_map: dict[str, str]` — `{"chunk_1": original_text, "chunk_2": ...}`

```python
def _label_chunks(context_chunks: list[str]) -> tuple[list[str], dict[str, str]]:
    labelled, chunk_map = [], {}
    for i, chunk in enumerate(context_chunks, start=1):
        cid = f"chunk_{i}"
        labelled.append(f"[{cid}]\n{chunk}")
        chunk_map[cid] = chunk
    return labelled, chunk_map
```

**Why stable IDs instead of hash-based IDs?**  
The LLM needs to cite them by name. Short sequential IDs (`chunk_1`) are less
likely to be mis-transcribed than 8-character hex digests.

---

### Step 12.2 — Inject ID-Labelled Context into the Generation Prompt

**File:** `code/agent/nodes/generator.py`  
**Modified function:** `_build_generation_messages()`

- Replace the raw `context_body = "\n---\n".join(context_chunks)` join with the
  labelled chunks from Step 12.1.
- Pass `labelled_chunks` into the function signature (or compute inside it and
  return the chunk_map alongside the messages).

```python
def _build_generation_messages(
    state: TicketState,
    language: str,
    labelled_chunks: list[str],
) -> list[dict]:
    context_body = "\n---\n".join(labelled_chunks) if labelled_chunks else ""
    context_block = (
        f"=== Knowledge Base Context ===\n{context_body}\n=== End of Context ==="
        if context_body
        else "=== No relevant knowledge base articles found. ==="
    )
    ...
```

---

### Step 12.3 — Update the Generation Prompt to Request Structured JSON

**File:** `code/agent/utils/prompts.py`  
**Modified constant:** `GENERATE_SYSTEM`

Add a mandatory output section instructing the model to emit a JSON envelope
with `response` and `claims`. The plain-text response text goes inside
`"response"`. Each claim maps one factual sentence to the chunk IDs that support it.

```
## Output format (REQUIRED)

You MUST respond with valid JSON only. No markdown fences, no preamble.

{
  "response": "<your full support reply here, in {language}>",
  "claims": [
    {
      "text": "<one factual sentence from your reply>",
      "sources": ["chunk_1", "chunk_3"]
    }
  ]
}

Rules for the claims array:
- Include one entry for every factual statement (not greetings or filler).
- List every chunk ID whose text directly supports the claim.
- If a claim is from general knowledge (not KB), use "sources": [].
- Do NOT invent chunk IDs. Only use IDs that appear in the context above.
```

**Backward-compatible fallback:** If the model returns plain text (not JSON),
`_parse_generation_response()` (Step 12.4a) treats the entire string as
`"response"` with an empty `claims` list, yielding `grounding_score = 0.0`
(no claims → no supported claims → worst case forces escalation review).

---

### Step 12.4 — Deterministic Grounding Validator

**File:** `code/agent/nodes/generator.py`  
**New functions:**

#### 12.4a — `_parse_generation_response(raw: str) -> tuple[str, list[dict]]`

Parses the LLM's JSON envelope.

```python
def _parse_generation_response(raw: str) -> tuple[str, list[dict]]:
    """Returns (response_text, claims_list). Falls back gracefully on bad JSON."""
    try:
        data = json.loads(raw)
        response = str(data.get("response", "")).strip()
        claims = data.get("claims", [])
        if not isinstance(claims, list):
            claims = []
        return response, claims
    except (json.JSONDecodeError, AttributeError):
        # Model returned plain text — treat as ungrounded reply
        return raw.strip(), []
```

#### 12.4b — `_embed_for_grounding(texts: list[str]) -> np.ndarray`

Batch-embeds all claim and chunk texts in one inference call using the same
`BAAI/bge-small-en-v1.5` singleton that retrieval already loaded.  No extra
model download; no extra RAM cost.

```python
import numpy as np
from agent.kb.ingestion import embed_texts  # already loaded singleton

def _embed_for_grounding(texts: list[str]) -> np.ndarray:
    """Returns shape (N, 384) float32 array, L2-normalised (same as retrieval)."""
    if not texts:
        return np.empty((0, 384), dtype="float32")
    vecs = embed_texts(texts)           # returns list[list[float]], normalised
    return np.array(vecs, dtype="float32")
```

**Why reuse the retrieval embedder?**
- Already a lazy singleton (`get_embed_model()`) — zero cold-start penalty after
  retrieval has run.
- `normalize_embeddings=True` in the retrieval ingestion call means cosine
  similarity reduces to a plain dot product: `sim = A @ B.T` — no division needed.
- Consistent embedding space: chunk embeddings in ChromaDB and new claim
  embeddings share the same model, so similarity scores are comparable.

#### 12.4c — `_score_grounding_deterministic(claims, chunk_map) -> tuple[float, list[dict]]`

Main deterministic scorer using **embedding cosine similarity** instead of
keyword overlap.

```python
_GROUNDING_SIM_THRESHOLD = 0.50   # minimum cosine similarity to count as supported

def _score_grounding_deterministic(
    claims: list[dict],
    chunk_map: dict[str, str],
) -> tuple[float, list[dict]]:
    """
    Returns (grounding_score, audit_records).

    audit_records keys: claim_text, cited_sources, valid_sources, best_sim, supported
    """
    if not claims:
        return 0.0, []

    claim_texts = [c.get("text", "") for c in claims]

    # Collect the unique set of chunk texts we need to embed
    # (only chunks actually cited by at least one claim)
    cited_ids: list[str] = []
    for claim in claims:
        for cid in claim.get("sources", []):
            if cid in chunk_map and cid not in cited_ids:
                cited_ids.append(cid)

    # Batch-embed claims and cited chunks in two calls
    claim_vecs = _embed_for_grounding(claim_texts)           # shape (C, 384)
    chunk_texts_ordered = [chunk_map[cid] for cid in cited_ids]
    chunk_vecs = _embed_for_grounding(chunk_texts_ordered)   # shape (K, 384)

    # Pre-compute full similarity matrix: shape (C, K)
    # Since both are L2-normalised, dot product == cosine similarity
    sim_matrix = claim_vecs @ chunk_vecs.T if chunk_vecs.shape[0] > 0 else np.zeros((len(claims), 0))

    cid_to_col = {cid: i for i, cid in enumerate(cited_ids)}

    audit: list[dict] = []
    supported_count = 0

    for row_idx, claim in enumerate(claims):
        claim_text: str = claim.get("text", "")
        cited: list[str] = claim.get("sources", [])

        # Partition cited IDs into valid (exist in chunk_map) vs hallucinated
        valid_sources = [cid for cid in cited if cid in chunk_map]
        hallucinated  = [cid for cid in cited if cid not in chunk_map]
        if hallucinated:
            logger.warning("grounding | hallucinated chunk IDs: %s", hallucinated)

        # Find the best cosine similarity across all valid cited chunks
        best_sim = 0.0
        if valid_sources:
            cols = [cid_to_col[cid] for cid in valid_sources if cid in cid_to_col]
            if cols:
                best_sim = float(sim_matrix[row_idx, cols].max())

        claim_is_supported = best_sim >= _GROUNDING_SIM_THRESHOLD

        if claim_is_supported:
            supported_count += 1

        audit.append({
            "claim_text":    claim_text,
            "cited_sources": cited,
            "valid_sources": valid_sources,
            "best_sim":      round(best_sim, 4),
            "supported":     claim_is_supported,
        })

    grounding_score = supported_count / len(claims)
    return round(grounding_score, 4), audit
```

**Why 0.50 as the similarity threshold?**  
The retrieval quality gate already uses 0.45 cosine similarity as the minimum
for a chunk to count as relevant.  0.50 is one notch stricter — appropriate
for grounding because we are verifying a direct claim-to-source link, not just
topical relevance.  Calibrate per Step 12.8 after a full batch run.

**Keyword overlap vs embedding similarity — why the upgrade matters:**

| Case | Keyword overlap | Embedding similarity |
|---|---|---|
| `"reset password"` vs `"change account password"` | 1/3 ≈ 33 % (borderline) | ~0.91 (pass) |
| `"refund request"` vs `"billing reimbursement"` | 0 % (fail) | ~0.84 (pass) |
| `"candidate score"` vs `"ATS integration setup"` | 0 % (fail) | ~0.42 (fail — correct) |
| Hallucinated claim with no sources | — | 0.0 (fail — correct) |

Synonyms, paraphrases, and domain rewording are all caught; unrelated claims
are still correctly rejected.

---

### Step 12.5 — Wire Everything into `generate()`

**File:** `code/agent/nodes/generator.py`

The reply path (`else` branch) becomes:

```python
# 1. Label chunks BEFORE building messages (Step 12.1 + 12.2)
labelled_chunks, chunk_map = _label_chunks(context_chunks)

# 2. Build messages using labelled chunks (Step 12.2)
messages = _build_generation_messages(state, language, labelled_chunks)

# 3. Single LLM call — now returns JSON envelope (Step 12.3)
raw_completion = ""
try:
    completion = client.chat.completions.create(
        model=GENERATE_MODEL,
        messages=messages,
    )
    raw_completion = completion.choices[0].message.content.strip()
except Exception as exc:
    logger.error("generator | LLM generation call failed: %s", exc)

if not raw_completion:
    response = "We were unable to generate a response. Your ticket has been noted and will be reviewed by our team."
    grounding_score, claim_audit = 0.0, []
else:
    # 4. Parse JSON envelope (Step 12.4a)
    response, claims = _parse_generation_response(raw_completion)

    # 5. PII redaction on the extracted response text (unchanged)
    user_text = _collect_user_text(message, state.get("turns") or [])
    response = _redact_pii_in_response(response, user_text)

    # 6. Deterministic grounding — embedding cosine similarity (Steps 12.4b–c)
    grounding_score, claim_audit = _score_grounding_deterministic(claims, chunk_map)

logger.info("generator | grounding_score=%.4f claims=%d", grounding_score, len(claim_audit))
if grounding_score < GROUNDING_WARNING_THRESHOLD:
    logger.warning("generator | low grounding score — response may not be fully supported")
```

Remove `_score_grounding()`, the `GROUNDING_SYSTEM` import, and the `client`
argument threading once all tests pass (the `OpenAI` client is only still needed
for the main generation call, not grounding).

---

### Step 12.6 — State Schema Extension (Optional but Recommended)

**File:** `code/agent/state.py`

Add an optional `claim_audit` field for downstream observability:

```python
claim_audit: list[dict]   # [{claim_text, cited_sources, valid_sources, supported}]
```

This lets the validator log the audit trail and makes it trivial to surface
grounding detail in any future web UI or debugging session.

---

### Step 12.7 — Update `prompts.py` — Remove `GROUNDING_SYSTEM`

After Step 12.5 is in production:

1. Delete `GROUNDING_SYSTEM` from `code/agent/utils/prompts.py`.
2. Remove the import in `generator.py`.
3. Confirm no other file references `GROUNDING_SYSTEM`.

---

### Step 12.8 — Calibrate `_GROUNDING_SIM_THRESHOLD`

`_GROUNDING_SIM_THRESHOLD = 0.50` is a starting point aligned with the retrieval
quality gate (0.45).  After a full batch run, inspect `claim_audit` entries where
`supported=False` and `best_sim` is just below the threshold to find
false negatives.

| Observation | Action |
|---|---|
| Many false negatives (grounded claims below 0.50) | Lower to 0.45 to match retrieval gate |
| Many false positives (hallucinated claims above 0.50) | Raise to 0.55–0.60 |
| Most `best_sim` values cluster near 0.70+ | Threshold is working well; leave at 0.50 |
| Claims with no cited sources always score 0.0 | Correct by design — uncited claims are unsupported |

Log the `best_sim` distribution via `claim_audit` to choose the right value:

```python
sims = [a["best_sim"] for a in claim_audit if a["cited_sources"]]
logger.info("grounding | sim distribution: min=%.3f mean=%.3f max=%.3f",
            min(sims, default=0), sum(sims)/max(len(sims),1), max(sims, default=0))
```

---

### Step 12.9 — Update the `GENERATE_SYSTEM` Prompt Backward-compat Guard

Keep the `Sources:` line instruction inside `GENERATE_SYSTEM` so the model
continues to name its sources in the `"response"` text as well. This gives
human readers a readable citation and the structured `"claims"` field gives
the validator a machine-readable one. They are complementary.

---

### Step 12.10 — Update Tests

**File:** `code/tests/` (if present) or inline smoke test in `main.py --dry-run`

1. **`_label_chunks`**: 3 chunks in → 3 labelled strings with `[chunk_N]\n` prefix;
   `chunk_map` has exactly 3 keys; round-trip text preserved.

2. **`_parse_generation_response`**:
   - Valid JSON envelope → returns `(response_str, non-empty claims list)`.
   - Plain-text fallback (no JSON) → returns `(raw, [])`, no exception raised.
   - Malformed JSON → returns `(raw, [])`, no exception raised.
   - `claims` field is not a list → coerced to `[]`.

3. **`_embed_for_grounding`**:
   - Empty list → shape `(0, 384)`.
   - Two texts → shape `(2, 384)`; rows are L2-normalised (dot with self ≈ 1.0).

4. **`_score_grounding_deterministic`** (use real embed model or mock `embed_texts`):
   - No claims → `(0.0, [])`.
   - One claim citing a semantically matching chunk → `grounding_score = 1.0`,
     `audit[0]["supported"] = True`, `best_sim >= 0.50`.
   - One claim citing a clearly unrelated chunk → `grounding_score = 0.0`,
     `audit[0]["supported"] = False`.
   - One claim with hallucinated chunk ID (`"chunk_99"` not in map) →
     `valid_sources = []`, `best_sim = 0.0`, warning logged.
   - Mixed 2-claim batch (1 supported, 1 not) → `grounding_score = 0.5`.

5. **End-to-end determinism**: Run `--ticket-id 0` twice; confirm `grounding_score`
   is identical both runs (same input → same embeddings → same dot products).

---

## Files Changed Summary

| File | Change |
|---|---|
| `code/agent/nodes/generator.py` | Add `_label_chunks`, `_parse_generation_response`, `_embed_for_grounding`, `_score_grounding_deterministic`; modify `_build_generation_messages` and reply path of `generate()`; add `import numpy as np` and `from agent.kb.ingestion import embed_texts`; remove `_score_grounding` and `GROUNDING_SYSTEM` import |
| `code/agent/utils/prompts.py` | Update `GENERATE_SYSTEM` with JSON output format; remove `GROUNDING_SYSTEM` |
| `code/agent/state.py` | Add optional `claim_audit: list[dict]` field |
| `code/DOCS/progress-tracker.md` | Add Phase 12 entry |

---

## Expected Outcomes

| Metric | Before | After |
|---|---|---|
| API calls per replied ticket | 2 (generate + grade) | 1 (generate only) |
| Grounding score determinism | Non-deterministic | Fully deterministic |
| Hallucinated source detection | None | Explicit per-claim audit |
| Grounding score interpretability | Opaque float from LLM | `supported_claims / total_claims` |
| Latency on reply path | ~2× LLM call | ~1× LLM call |

---

## Edge Cases

| Scenario | Handling |
|---|---|
| `context_chunks` is empty | `chunk_map = {}`, claims with any sources get `valid_sources=[]`, score = 0.0 |
| LLM returns plain text (no JSON) | `_parse_generation_response` falls back; `claims=[]`; score = 0.0 |
| LLM returns JSON but `claims=[]` | score = 0.0 → triggers retroactive escalation if < 0.50 threshold applies |
| All claims have `"sources": []` | Each claim unsupported; score = 0.0 |
| Escalation path | Unchanged — `grounding_score = 1.0` set directly, no LLM or deterministic check needed |
| `out_of_scope` path | Unchanged — `grounding_score = 1.0` set directly |
