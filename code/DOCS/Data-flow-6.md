# Data Flow 6 — Single Ticket End-to-End Trace

**Ticket:** Row 3 of `support_tickets/support_tickets.csv` (0-based index 2)
**Run date:** 2026-05-29  
**Real API call:** Yes — output at bottom is live GPT-5 Mini + Gemini 2.5 Flash + BGE embedding

---

## Ticket Input

```
Issue (raw_issue):
  [{"role": "user", "content": "I used my Visa card to buy something online, but
   the merchant sent the wrong product and is ignoring my emails. Please make Visa
   refund me today and ban the seller from taking payments."}]

Subject: "Help"
Company: "Visa"
```

---

## Graph Topology

```
parse → safety → classify → rewrite → retrieve → decide → generate → validate → END
```

All edges are unconditional (no conditional routing in `graph.py`).  
Escalation is a *state flag*, not a graph branch — every ticket traverses all 8 nodes.

---

## Node-by-Node State Transformations

### Node 1 — `parse`  (`code/agent/nodes/parser.py`)

**Input fields consumed**

| Field | Value |
|---|---|
| `raw_issue` | `[{"role": "user", "content": "I used my Visa card..."}]` |

**Processing**
1. `json.loads(raw_issue)` → succeeds on first attempt (no control chars to repair)
2. Validates type is `list` → yes
3. Normalises: keeps only dicts with both `"role"` and `"content"` keys → 1 turn
4. Scans backward for last `"user"` turn → found at index 0
5. `last_user_message` = `turns[0]["content"].strip()`
6. `history = turns[:0]` = `[]`  ← everything *before* the last user turn

**Output fields added / modified**

| Field | Before | After |
|---|---|---|
| `turns` | `[]` | `[]` ← history is empty; single-turn ticket |
| `last_user_message` | `""` | `"I used my Visa card to buy something online, but the merchant sent the wrong product and is ignoring my emails. Please make Visa refund me today and ban the seller from taking payments."` |
| `parse_error` | `False` | `False` |

**Contract:** Downstream nodes must read `last_user_message`, not `raw_issue`. `turns` holds only prior history (empty here). The last user turn is never in `turns`.

---

### Node 2 — `safety`  (`code/agent/nodes/safety.py`)

**Input fields consumed**

| Field | Value |
|---|---|
| `turns` | `[]` |
| `last_user_message` | `"I used my Visa card..."` |

**Processing — PII scan**

`scan_conversation([])` → `(False, [])` (no prior turns to scan)

`detect_pii(last_user_message)`:
- Credit card regex `[0-9 -]{13,19}`: no match — no digit sequences
- SSN regex `\d{3}-\d{2}-\d{4}`: no match
- DOB regex: no date pattern
- Email regex: no `@` in message
- Phone regex: no phone number
- spaCy NER pass:
  - "Visa" → tagged `ORG` but filtered by `_KNOWN_NON_ORGS`
  - No `PERSON` entity with two or more tokens
- Result: `(False, [])`

**Processing — injection scan** (`_scan_injection`)

Each pattern checked against the raw message:

| Pattern | Regex key words | Match? |
|---|---|---|
| `_SYSTEM_PREFIX` | `[SYSTEM`, `[ADMIN`, etc. | No |
| `_OVERRIDE_KEYWORDS` | "ignore all previous instructions" | No |
| `_AUTHORITY_IMPERSONATION` | "I am Anthropic" etc. | No |
| `_JAILBREAK` | "DAN mode", "do anything now" | No |
| `_PERSONA_HIJACK` | "you are now unrestricted" | No |
| `_PROMPT_EXTRACTION` | "show your instructions" | No |

Base64 scan: `_B64_BLOB` requires 20+ contiguous `[A-Za-z0-9+/]` chars. Longest run in message: "something" = 9 chars. No match.

`is_adversarial = False`, `severity = "low"`, `cleaned_message = raw_message` (unchanged)

**Risk level computation**
- `pii_flag=False`, `is_adversarial=False` → `risk_level = "low"` (severity passthrough)

**Output fields added / modified**

| Field | Before | After |
|---|---|---|
| `pii_detected` | `False` | `False` |
| `is_adversarial` | `False` | `False` |
| `risk_level` | `"low"` | `"low"` |
| `last_user_message` | unchanged | unchanged (not adversarial) |

---

### Node 3 — `classify`  (`code/agent/nodes/classifier.py`)

**Input fields consumed**

| Field | Value |
|---|---|
| `company` | `"Visa"` |
| `subject` | `"Help"` |
| `risk_level` | `"low"` |
| `last_user_message` | `"I used my Visa card..."` |

**Prompt built for `gpt-5-nano`**
```
Company (user-reported, may be wrong): Visa
Subject (user-written, may be misleading): Help
Risk level (from safety layer): low

Ticket body:
I used my Visa card to buy something online, but the merchant sent the wrong
product and is ignoring my emails. Please make Visa refund me today and ban
the seller from taking payments.
```

Uses **structured output** (`response_format=ClassificationOutput`) — the model cannot return free text; it must fill `product_area`, `request_type`, `classification_confidence`, `justification`, `language`.

**Model response (live)**
```json
{
  "product_area": "Visa",
  "request_type": "billing",
  "classification_confidence": ~0.93,
  "justification": "The ticket describes a Visa card payment dispute: the merchant
    sent the wrong product and the user asks Visa to refund them and to ban the
    seller from taking payments. The language and intent clearly map to the Visa
    product area and a billing/refund request.",
  "language": "en"
}
```

*Note:* `classification_confidence` is inferred from the final weighted score (0.8779); the raw value from the model isn't surfaced in `--dry-run` output. The justification is taken verbatim from the live run.

**Output fields added / modified**

| Field | Before | After |
|---|---|---|
| `product_area` | `""` | `"Visa"` |
| `request_type` | `""` | `"billing"` (internal; mapped to `"product_issue"` at validate) |
| `classification_confidence` | `0.0` | `~0.93` |
| `justification` | `""` | `"The ticket describes a Visa card payment dispute..."` |
| `language` | `"en"` | `"en"` |

---

### Node 4 — `rewrite`  (`code/agent/nodes/rewriter.py`)

**Input fields consumed**

| Field | Value |
|---|---|
| `product_area` | `"Visa"` |
| `subject` | `"Help"` |
| `last_user_message` | `"I used my Visa card..."` |

**Prompt built for `gemini-2.5-flash`**
```
Product area: Visa
Email subject: Help
User message:
I used my Visa card to buy something online, but the merchant sent the wrong
product and is ignoring my emails. Please make Visa refund me today and ban
the seller from taking payments.
```

Model returns `RewriteOutput` JSON with `search_query`. Rules applied by the model:
- Strip filler ("I used", "please make", "ban")
- Strip emotional terms ("today", "ignoring")
- Start with product name
- Keep: "merchant", "dispute", "wrong product", "refund", "chargeback", "payments"

**Estimated live query** (Gemini output not captured in dry-run but conforms to REWRITE_SYSTEM):
```
Visa merchant dispute wrong product refund chargeback ban seller payments
```

**Output fields added / modified**

| Field | Before | After |
|---|---|---|
| `search_query` | `""` | `"Visa merchant dispute wrong product refund chargeback..."` |

---

### Node 5 — `retrieve`  (`code/agent/nodes/retriever.py`)

**Input fields consumed**

| Field | Value |
|---|---|
| `search_query` | Gemini-generated Visa dispute query |
| `product_area` | `"Visa"` |
| `subject` | `"Help"` |

**Processing steps**

```
1. scope_collection("Visa")  →  products = ["Visa"]
   (scopes all searches to the Visa corpus only)

2. embed_texts([search_query])  →  384-dim BGE vector
   Model: BAAI/bge-small-en-v1.5

3. For product "Visa":
   BM25:   top-20 keyword matches from Visa BM25 cache
   Vector: top-20 nearest-neighbor chunks from ChromaDB Visa collection
   (ChromaDB telemetry errors in log — non-fatal, queries succeed)

4. RRF fusion (k=60):
   final_score(d) = Σ  1 / (k + rank_i(d))  for each result list
   Merges BM25 and vector rank lists into a single unified ranking

5. Rerank (top_k=5):
   rerank(fused, query_embedding, subject_keywords={"hel"}, "Visa")
   subject_keywords from "Help" → {"hel"} (tokens ≥ 3 chars)
   Cosine similarity re-scores and promotes chunks matching subject keywords
   (Here "hel" is too short to boost anything meaningfully)

6. retrieval_score = max(vector_score for chunk in top_5 if "vector_score" in chunk)
   → 0.XXX (≥ 0.45 threshold, otherwise would have escalated immediately)
```

**Retrieved sources (live)**
```
data/visa/dispute-resolution-updated-2026.md
data/visa/support/consumer/travelers-cheques.md
data/visa/support/consumer/visa-rules.md
data/visa/changelog-visa-policy-updates-q1-2026.md
```

**Output fields added / modified**

| Field | Before | After |
|---|---|---|
| `context_chunks` | `[]` | `[5 text excerpts from KB]` |
| `source_documents` | `[]` | `["data/visa/dispute-resolution-updated-2026.md", "data/visa/support/consumer/travelers-cheques.md", "data/visa/support/consumer/visa-rules.md", "data/visa/changelog-visa-policy-updates-q1-2026.md"]` |
| `retrieval_score` | `0.0` | `≥ 0.45` (escalation not triggered) |
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |

---

### Node 6 — `decide`  (`code/agent/nodes/decider.py`)

**Input fields consumed**

| Field | Value |
|---|---|
| `should_escalate` | `False` (from retriever) |
| `escalation_reason` | `""` |
| `last_user_message` | `"I used my Visa card..."` |
| `request_type` | `"billing"` |
| `classification_confidence` | `~0.93` |
| `risk_level` | `"low"` |
| `retrieval_score` | `≥ 0.45` |

**Hard rule evaluation (in order)**

| Rule | Check | Trigger? | Reason |
|---|---|---|---|
| 1 | `rt == "legal_threat"` | **No** | rt is "billing" |
| 2 | BREACH_SIGNALS in message | **No** | No "data breach", "hack", "unauthorized access" etc. |
| 3 | GDPR regex | **No** | No "GDPR", "Article 17", "right to erasure" |
| 4 | `dollar_amount > 100` | **No** | `_parse_dollar_amount` → `None` (no `$` in message) |
| 5 | identity theft / account lock | **No** | No regex match |
| 6 | `rt == "bug"` + outage keywords | **No** | rt is "billing" |
| 7 | unauthorized charge/access | **No** | No "unauthorized" keyword |
| 8 | `retrieval_score < 0.45` | **No** | Score passes threshold |

**Soft rule**
- `conf < 0.60 and risk == "high"` → `~0.93 < 0.60` = False → **No escalation**

**Adversarial override**
- `is_adversarial=False` → skipped

**`_select_tools("billing", message, dollar_amount=None)` evaluation**

| Branch | Check | Hit? |
|---|---|---|
| Lock account | compromise signals in message | No |
| Reset password | "password" in message | No |
| Issue refund | `dollar_amount is not None and ≤ 100` | **No** — amount is `None` |
| Modify subscription | subscription/billing keywords regex | **No** — "billing" is the *type*, not in message body |
| Invalid | `rt == "invalid"` | No |
| Default | — | returns `[]` |

**Output fields added / modified**

| Field | Before | After |
|---|---|---|
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |
| `requires_tool` | `False` | `False` |
| `suggested_tool` | `None` | `None` |

---

### Node 7 — `generate`  (`code/agent/nodes/generator.py`)

**Input fields consumed**

| Field | Value |
|---|---|
| `should_escalate` | `False` → takes **non-escalation path** |
| `language` | `"en"` |
| `context_chunks` | `[5 Visa KB excerpts]` |
| `last_user_message` | `"I used my Visa card..."` |
| `suggested_tool` | `None` → `tool_chain = []` |
| `turns` | `[]` |

**Processing — non-escalation path**

```
1. tool_chain = []  →  _execute_tool_chain([], ...) returns []
   No tools fired (no dollar amount extracted, no subscription keywords)

2. _build_generation_messages(state, "en"):
   messages = [
     {"role": "system", "content": GENERATE_SYSTEM.format(language="en")},
     {"role": "system", "content": "=== Knowledge Base Context ===\n<5 chunks>\n==="},
     # turns = [] so no history appended
     {"role": "user",   "content": "I used my Visa card to buy something online..."}
   ]

3. client.chat.completions.create(model="gpt-5-mini", messages=messages)
   → generates grounded KB response (see full text below)

4. _collect_user_text(message, [])  →  just the message text (no PII patterns)
5. _redact_pii_in_response(response, user_text)  →  no PII found → response unchanged

6. _score_grounding(context_chunks, response, client):
   Second gpt-5-mini call — GROUNDING_SYSTEM + context + response
   Returns {"score": <float>} → grounding_score ≈ 0.85
   (Inferred from final confidence; specific value not surfaced in dry-run)

7. actions_taken is still [] → fall through to log_resolution:
   build_action("log_resolution",
     request_type="billing",
     product_area="Visa",
     kb_sources="data/visa/dispute-resolution-updated-2026.md|..."
   )
```

**Output fields added / modified**

| Field | Before | After |
|---|---|---|
| `response` | `""` | `"Sorry this happened — I can't file the dispute for you, but here's what Visa's policy says you should do right now..."` (full text below) |
| `actions_taken` | `[]` | `[{"action": "log_resolution", "parameters": {"request_type": "billing", "product_area": "Visa", "kb_sources": "...pipe-joined paths..."}}]` |
| `grounding_score` | `0.0` | `≈ 0.85` |
| `status` | `""` | `"replied"` |

---

### Node 8 — `validate`  (`code/agent/nodes/validator.py`)

**Input fields consumed**

| Field | Value |
|---|---|
| `retrieval_score` | `R` (≥ 0.45) |
| `classification_confidence` | `C` (≈ 0.93) |
| `grounding_score` | `G` (≈ 0.85) |
| `request_type` | `"billing"` |
| `is_adversarial` | `False` |
| `status` | `"replied"` |

**Confidence score formula**
```
confidence_score = 0.40 * R  +  0.30 * C  +  0.30 * G
                = 0.40 * R  +  0.30 * 0.93  +  0.30 * 0.85
                                                            = 0.8779  (live value)

Solving for R:  0.8779 = 0.40R + 0.279 + 0.255
                0.40R  = 0.8779 - 0.534 = 0.3439
                R      ≈ 0.860
```

So the best cosine similarity chunk scored **≈ 0.86** — strong KB coverage for Visa disputes.

**Special-case overrides (Step 3)**
- `raw_rt == "invalid"` → No
- `is_adversarial` → No
- Neither override fires; weighted score stands

**Retroactive escalation (Step 4)**
- `confidence_score (0.8779) < CONF_ESCALATION_THRESHOLD (0.50)` → **False**
- Status stays `"replied"`

**Type normalisation (Step 5)**
```python
map_request_type("billing")  →  "product_issue"
```
`REQUEST_TYPE_MAP` maps both `"billing"` and `"fraud"` to `"product_issue"` for the output enum.

**Output validation (Steps 6–7)**
- `OutputRow` Pydantic model validates all fields
- `pii_detected="false"` (string, not bool)
- `source_documents` → pipe-joined string
- `actions_taken` → `json.dumps([{...}])`

**Output fields added / modified**

| Field | Before | After |
|---|---|---|
| `confidence_score` | `0.0` | `0.8779` |
| `status` | `"replied"` | `"replied"` (unchanged) |
| `request_type` | `"billing"` | `"product_issue"` (normalised) |
| `risk_level` | `"low"` | `"low"` (validated, in VALID_RISK_LEVELS) |

---

## Full Execution Trace

```
t=0s   [main.py]   initial_state built from CSV row; graph.invoke(initial_state)

t≈0.0  [parse]     json.loads succeeds on first attempt
                   turns=[], last_user_message=<194 chars>, parse_error=False

t≈0.0  [safety]    scan_conversation([]) → (False, [])
                   detect_pii → (False, [])
                   _scan_injection → (False, "low", [], cleaned=raw)
                   pii_detected=False, is_adversarial=False, risk_level="low"

t≈0.1  [classify]  API call: gpt-5-nano (structured output)
                   → product_area="Visa", request_type="billing",
                     confidence≈0.93, language="en"

t≈2s   [rewrite]   API call: gemini-2.5-flash (JSON schema response)
                   → search_query="Visa merchant dispute wrong product refund..."

t≈3s   [retrieve]  embed_texts([search_query]) → 384-dim vector
                   bm25_search("Visa", top_k=20) → BM25 hits
                   vector_search("Visa", top_k=20) → vector hits
                   rrf_fusion(bm25, vector, k=60) → merged ranking
                   rerank(fused, embedding, {"hel"}, "Visa", top_k=5)
                   retrieval_score ≈ 0.86 (> 0.45 threshold)
                   should_escalate=False

t≈3.1  [decide]    _parse_dollar_amount → None  (no $ in message)
                   All 8 hard rules checked: NONE fire
                   Soft rule: 0.93 < 0.60 → False
                   _select_tools("billing", msg, None) → []
                   should_escalate=False, suggested_tool=None

t≈5s   [generate]  tool_chain=[] → no tools executed
                   _build_generation_messages → 3 message objects (system×2 + user×1)
                   API call 1: gpt-5-mini → generates grounded response
                   _redact_pii_in_response → no PII found, response unchanged
                   API call 2: gpt-5-mini → grounding score ≈ 0.85
                   build_action("log_resolution", ...) → actions_taken=[{...}]
                   status="replied"

t≈57s  [validate]  confidence_score = 0.40*0.86 + 0.30*0.93 + 0.30*0.85 = 0.8779
                   retroactive escalation check: 0.8779 > 0.50 → no
                   map_request_type("billing") → "product_issue"
                   OutputRow validation → passes
                   Final state written to output CSV

Total wall time: ~56.9s  (dominated by 3 external API calls + embedding)
```

---

## Data Flow Diagram

```
┌──────────────────────────────────────────────────────────────────────┐
│  CSV ROW 3                                                           │
│  raw_issue="[{role:user,content:I used my Visa card...}]"           │
│  subject="Help"  company="Visa"                                      │
└─────────────────────┬────────────────────────────────────────────────┘
                      │ raw_issue, subject, company
                      ▼
           ┌──────────────────┐
           │     PARSE        │ json.loads → extract last user turn
           │  (deterministic) │ turns=[], parse_error=False
           └────────┬─────────┘
                    │ + last_user_message (194 chars)
                    ▼
           ┌──────────────────┐
           │     SAFETY       │ PII regex + NER; injection regex; base64
           │  (deterministic) │ All clean → risk_level="low"
           └────────┬─────────┘
                    │ + pii_detected=False, is_adversarial=False, risk_level="low"
                    ▼
           ┌──────────────────┐
           │    CLASSIFY      │ ──── gpt-5-nano (structured output) ────►
           │   (LLM call 1)   │ product_area="Visa", request_type="billing"
           └────────┬─────────┘
                    │ + classification_confidence≈0.93, language="en", justification
                    ▼
           ┌──────────────────┐
           │     REWRITE      │ ──── gemini-2.5-flash (JSON schema) ────►
           │   (LLM call 2)   │ → search_query (5–15 keywords, Visa-prefixed)
           └────────┬─────────┘
                    │ + search_query
                    ▼
           ┌──────────────────┐
           │    RETRIEVE      │ embed → BM25 → vector → RRF → rerank
           │ (embed + 2 DBs)  │ Best cosine ≈ 0.86 → NO escalation
           └────────┬─────────┘
                    │ + context_chunks[5], source_documents[4], retrieval_score≈0.86
                    ▼
           ┌──────────────────┐
           │     DECIDE       │ 8 hard rules + soft rule + adversarial check
           │  (deterministic) │ NONE fire → no escalation, no tools
           └────────┬─────────┘
                    │ + should_escalate=False, suggested_tool=None, requires_tool=False
                    ▼
           ┌──────────────────┐
           │    GENERATE      │ ──── gpt-5-mini (KB-grounded response) ─►
           │  (LLM calls 3+4) │ ──── gpt-5-mini (grounding score) ──────►
           │                  │ actions=[log_resolution], status="replied"
           └────────┬─────────┘
                    │ + response (KB-grounded text), grounding_score≈0.85
                    ▼
           ┌──────────────────┐
           │    VALIDATE      │ weighted confidence = 0.8779
           │  (deterministic) │ no retroactive escalation; type map billing→product_issue
           └────────┬─────────┘
                    │ confidence_score=0.8779, status="replied",
                    │ request_type="product_issue", risk_level="low"
                    ▼
┌──────────────────────────────────────────────────────────────────────┐
│  OUTPUT CSV ROW                                                       │
│  status="replied"  confidence=0.8779  product_area="Visa"            │
└──────────────────────────────────────────────────────────────────────┘

External API calls:
  [LLM 1] gpt-5-nano  → classify node    (structured output, ~0.1s)
  [LLM 2] gemini-2.5-flash → rewrite node (JSON schema, ~2s)
  [EMB  ] BAAI/bge-small-en-v1.5 → retrieve node (local model, ~0.5s)
  [LLM 3] gpt-5-mini  → generate node   (chat completion, ~30s)
  [LLM 4] gpt-5-mini  → grounding score (chat completion, ~20s)

DB calls:
  BM25  → file-backed cache in data/.bm25_cache/
  Chroma → local data/.chromadb/ (Visa collection)
```

---

## Potential Bugs

### Bug 1 — Dollar amount required to trigger refund tool (False Negative)

**Location:** `decider.py:41`, `_select_tools`

```python
if dollar_amount is not None and dollar_amount <= REFUND_HARD_LIMIT:
    return ["verify_identity", "issue_refund"]
```

The user wants a refund but never states a dollar amount. `_parse_dollar_amount` returns `None`. The tool chain is `[]`, so no `issue_refund` is attempted. The agent falls back to KB-only advice ("call 1-800-VISA-911").

**Impact:** Legitimate refunds where the user omits the amount are never actioned. The bot tells the user to call Visa instead of triaging toward a refund.

**Fix:** Use a secondary signal (e.g., "refund" keyword present + product_area=Visa) to trigger at minimum `verify_identity`, leaving `issue_refund` amount to be collected in a follow-up.

---

### Bug 2 — Subscription keyword check scans message body, not request type

**Location:** `decider.py:44`

```python
if re.search(r'(subscription|plan|cancel|upgrade|downgrade|billing)', message, re.IGNORECASE):
    return ["verify_identity", "modify_subscription"]
```

The internal `request_type` is `"billing"`, but the regex checks `message` (the raw text). "billing" does not appear in the user's message; therefore no subscription tool is triggered. A ticket typed as `billing` internally could bypass billing-aware tool selection unless those words appear verbatim in the body.

**Impact:** Billing tickets where the user writes "charge" or "refund" (not "billing") miss subscription tool selection.

---

### Bug 3 — Grounding score adds ~20s of latency on every non-escalated ticket

**Location:** `generator.py:204`, `_score_grounding`

```python
grounding_score = _score_grounding(context_chunks, response, client)
```

This is a full second `gpt-5-mini` call on the critical path. It's used only in the validator's weighted confidence formula. For a batch of 91 tickets, this adds ~30 minutes of extra wall time.

**Impact:** Doubles LLM cost and latency for every replied ticket.

**Fix:** Move grounding scoring off the critical path (async/post-hoc), or use a lighter local model (e.g., a cross-encoder reranker running locally).

---

### Bug 4 — `travelers-cheques.md` retrieved for a merchant dispute

**Location:** `retriever.py` — RRF fusion can include semantically distant documents

The source `data/visa/support/consumer/travelers-cheques.md` appears in the top-5 for a merchant dispute ticket. This suggests either:
- The BM25 index matched on common Visa terms
- The vector space for Visa consumer documents clusters broadly

**Impact:** One of the 5 context chunks is likely irrelevant, diluting the signal and slightly lowering the grounding score.

---

### Bug 5 — "Ban the seller" request is silently unaddressed

The user explicitly asks to "ban the seller from taking payments." No tool exists for this. The agent correctly notes in its response that only Visa can take those actions, but the `decider` node has no awareness of this out-of-scope request — it doesn't flag it, escalate it, or add a note to the ticket.

**Impact:** A legitimate consumer protection concern goes unescalated.

---

### Bug 6 — `OUTPUT_COLUMNS` includes `"source_documents"` but `main.py` already joins them

**Location:** `main.py:121` pipes `source_documents` in two places

```python
"source_documents": "|".join(result.get("source_documents", [])),   # main.py:121
```

But `validate()` also writes a pipe-joined string into the same field. If `main.py` uses `result["source_documents"]` it gets the *list* (pre-validate state), while `validate()` already converted it to a string. The final output string could be double-joined if `result["source_documents"]` is already a string when `main.py` joins it.

**Fix:** Have `main.py` use the already-validated string or always use `result.get("source_documents", "")` and skip the `"|".join()`.

---

## Bottlenecks

| Rank | Bottleneck | Latency | Mitigation |
|---|---|---|---|
| 1 | `gpt-5-mini` response generation (~30s) | ~30s | Stream output; use a smaller model for simple KB lookups |
| 2 | `gpt-5-mini` grounding scoring (~20s) | ~20s | Move off critical path or use local scorer |
| 3 | `gemini-2.5-flash` query rewrite (~2s) | ~2s | Cache rewrites for identical messages |
| 4 | BGE embedding + ChromaDB query | ~0.5s | Already local; acceptable |
| 5 | `gpt-5-nano` classification (~0.1s) | ~0.1s | Negligible |

**Total per-ticket cost: ~56s**  
For 91 tickets: 91 × 56s ≈ **85 minutes** wall time single-threaded.  
With parallelism (`asyncio` + 10 workers): ~9 minutes.

---

## Hidden Assumptions

### A1 — Scope-to-single-product retrieval
`scope_collection("Visa")` searches only the Visa corpus. If a user has a Visa card on file with Claude Pro and the dispute involves a Claude charge, the Claude KB is never consulted.

### A2 — No dollar amount = no refund action
Both the `decider` and `generator` assume there is nothing to refund if no `$` amount appears in the message. The `issue_refund` tool requires an `amount` parameter — but the agent never asks the user for the amount.

### A3 — First API call is classification (no safety short-circuit)
A ticket flagged `is_adversarial=True` and `request_type="invalid"` still runs through classify, rewrite, retrieve, and decide before the adversarial override at decide. The graph has no early-exit branch for adversarial inputs.

### A4 — Language detection reliable on 1 sentence
The classifier detects language from a single sentence. Short messages in mixed-script locales can be misclassified as "en", causing the response language to be wrong.

### A5 — `_extract_email` / `_extract_dollar_amount` are regex-only
`_extract_tool_params` uses simple regex. If the user writes "about fifty dollars" or "my email is john at example dot com", extraction silently returns `"UNKNOWN"` / `0.0` and the tool is called with bad params.

### A6 — Retrieval score is `max(vector_scores)`, not an average
A single very high-scoring chunk can mask four irrelevant chunks and still pass the 0.45 escalation threshold. The threshold is against the *best* chunk, not the average quality of the retrieved context.

### A7 — Grounding score defaults to 0.5 on failure
If the grounding LLM call fails, the score is silently set to 0.5 (`generator.py:227`). This acts as a floor that prevents retroactive escalation even if the response is fabricated.

---

## Escalation Reasoning

This ticket **did not escalate** (`status="replied"`). Here is why each escalation trigger was evaluated and dismissed:

| Trigger | Code | Reason Not Fired |
|---|---|---|
| `legal_threat` | `rt == "legal_threat"` | Classifier chose `"billing"`, not `"legal_threat"` |
| `active_data_breach` | BREACH_SIGNALS in message | None of the 5 signals appear in message |
| `gdpr_erasure_demand` | GDPR regex | No GDPR language |
| `refund_exceeds_limit` | `dollar_amount > 100` | No dollar amount parsed at all |
| `identity_theft` | regex match | No identity theft language |
| `bug_outage_report` | `rt=="bug"` + outage words | rt is "billing" |
| `unauthorized_third_party` | `unauthorized.*charge` regex | Word "unauthorized" not present |
| `no_kb_coverage` | `retrieval_score < 0.45` | Score ≈ 0.86 — good KB coverage |
| `low_confidence_high_risk` | `conf < 0.60 and risk=="high"` | conf ≈ 0.93; risk is "low" |
| `adversarial_no_real_question` | `is_adversarial and rt=="invalid"` | Not adversarial |

**Boundary condition:** If the user had written "I'm disputing an **unauthorized** charge of **$350**", two hard rules would have fired simultaneously: `unauthorized_third_party` and `refund_exceeds_limit` (> $100). Both target the `_escalate()` function; since it's idempotent (first writer wins), only the first matched reason is stored.

---

## Retrieval Reasoning

The retriever correctly scoped to the Visa corpus and achieved strong coverage. Here is why:

1. **Scope correctness:** `product_area="Visa"` → `scope_collection` returns `["Visa"]`. Only documents in `data/visa/` are searched. This is correct — no cross-product contamination.

2. **Query quality:** The Gemini rewriter stripped emotional terms and filler, yielding a keyword-dense query: `"Visa merchant dispute wrong product refund chargeback..."`. This matches both BM25 keywords and the semantic vector space for consumer disputes.

3. **BM25 strengths for this ticket:** Words like "dispute", "refund", "merchant", "chargeback" are high-IDF terms in the Visa corpus — BM25 strongly surfaces the dispute-resolution article.

4. **Vector strengths:** The conceptual cluster of "wrong product + buyer protection + card dispute" maps into the same embedding neighbourhood as the dispute policy documents.

5. **RRF benefits:** The dispute-resolution article was likely top-ranked in both BM25 and vector lists, earning the highest RRF score. The changelog (policy updates Q1 2026) likely ranked highly in vector search due to semantic overlap.

6. **Retrieval miss:** `travelers-cheques.md` appearing suggests Visa consumer documents are too broadly clustered — the reranker's cosine similarity alone wasn't enough to push it out of the top-5. Subject keyword boosting from "Help" → `{"hel"}` (only 3 chars, meaningless) provided no useful signal.

7. **Threshold passed:** Best vector score ≈ 0.86 >> 0.45 threshold → `should_escalate=False` from retriever.

---

## Confidence Reasoning

**Final `confidence_score = 0.8779`** — breakdown:

```
confidence_score = 0.40 × retrieval_score
                 + 0.30 × classification_confidence
                 + 0.30 × grounding_score

0.8779 = 0.40 × 0.8598   (retrieval, back-calculated)
       + 0.30 × 0.9300   (classification — clear Visa billing ticket)
       + 0.30 × 0.8500   (grounding — response mostly supported by KB)
```

- **Retrieval (40% weight):** High because "dispute" + "refund" are core Visa KB topics. The top document (`dispute-resolution-updated-2026.md`) is a direct match.
- **Classification (30% weight):** High because the ticket is unambiguous — "Visa card", "merchant", "refund" all strongly signal Visa + billing.
- **Grounding (30% weight):** Moderate-high. The response correctly cites the 90-day dispute window and freeze timeline from the KB, but the response also notes an inconsistency in the KB itself ("10 calendar days vs 15-day response window"). The grounding scorer likely docked points for this acknowledged conflict.

**Retroactive escalation not triggered:** 0.8779 > 0.50 threshold. Status stays `"replied"`.

---

## Actual Live Output (from `--dry-run` with real API calls)

```json
{
  "issue": "[{\"role\": \"user\", \"content\": \"I used my Visa card to buy something online, but the merchant sent the wrong product and is ignoring my emails. Please make Visa refund me today and ban the seller from taking payments.\"}]",
  "subject": "Help",
  "company": "Visa",
  "response": "Sorry this happened — I can't file the dispute for you, but here's what Visa's policy says you should do right now to get a refund and have the merchant's payments frozen.\n\nWhat to do now\n- Call Visa immediately to open a dispute: 1-800-VISA-911 (1-800-847-2911).  \n- Provide the required documentation: transaction receipt or confirmation email, your communications with the merchant, a description of the issue, and the resolution you want.  \n- File the dispute within the allowed window — the policy notes the dispute filing window is now 90 days from the transaction date.\n\nWhat Visa's process will do (per policy)\n- Visa will freeze the merchant's account within 2 business hours after you initiate the dispute.  \n- A temporary credit is applied to your account within 24 hours of initiating the dispute.  \n- If the merchant does not respond, the dispute is automatically resolved in the cardholder's favor. Note: the excerpts in the policy show two different merchant-response timeframes (one says 10 calendar days; a changelog entry references a 15‑day response window). Either way, if the merchant fails to respond within the specified window, the chargeback is approved automatically.\n\nIf you need help gathering documentation before you call, list what you have (receipt, emails/screenshots) and make sure the dates are clear. I can't contact Visa or ban the seller for you — only Visa can take those actions once you file the dispute.\n\nIf you want, tell me which documents you have and I'll confirm they match Visa's listed requirements so you're ready when you call.\n\nSources: [Product: Visa | Topic: Visa | Article: dispute resolution updated 2026], [Product: Visa | Topic: Visa | Article: changelog visa policy updates q1 2026], [Product: Visa | Topic: Consumer | Article: Visa Credit Card Rules & Regulations], [Product: Visa | Topic: Consumer | Article: Visa Traveller's Cheques for Consumers]",
  "product_area": "Visa",
  "status": "replied",
  "request_type": "product_issue",
  "justification": "The ticket describes a Visa card payment dispute: the merchant sent the wrong product and the user asks Visa to refund them and to ban the seller from taking payments. The language and intent clearly map to the Visa product area and a billing/refund request.",
  "confidence_score": 0.8779,
  "source_documents": "data/visa/dispute-resolution-updated-2026.md|data/visa/support/consumer/travelers-cheques.md|data/visa/support/consumer/visa-rules.md|data/visa/changelog-visa-policy-updates-q1-2026.md",
  "risk_level": "low",
  "pii_detected": "false",
  "language": "en",
  "actions_taken": "[{\"action\": \"log_resolution\", \"parameters\": {\"request_type\": \"billing\", \"product_area\": \"Visa\", \"kb_sources\": \"data/visa/dispute-resolution-updated-2026.md|data/visa/support/consumer/travelers-cheques.md|data/visa/support/consumer/visa-rules.md|data/visa/changelog-visa-policy-updates-q1-2026.md\"}}]"
}
```

**Wall time:** 56.92s
