# Data Flow: Single Ticket End-to-End

## Example Ticket

**Row index:** 4 (0-based) from `support_tickets/sample_support_tickets.csv`

```
raw_issue : [{"role": "user", "content": "I bought Visa Traveller's Cheques from
             Citicorp and they were stolen in Lisbon last night. What do I do?"}]
subject   : ""  (empty)
company   : "Visa"
```

---

## Graph Topology

```
main.py
  │  build initial TicketState
  ▼
[parse] ──► [safety] ──► [classify] ──► [rewrite] ──► [retrieve] ──► [decide]
                                                                          │
                                                   ┌─── escalate=True ───┤
                                                   │                     │ conditional
                                                   │   escalate=False ───┘
                                                   ▼
                                              [generate] ──► [validate] ──► END
```

Edge type: all edges are **deterministic** (`add_edge`).  
The single conditional edge after `decide` always returns `"generate"` — `_route_after_decide` is a constant stub — making the graph unconditionally linear.

---

## State Schema Reference

Full `TicketState` TypedDict — every field that exists at any point:

| Field | Type | Set by |
|---|---|---|
| `raw_issue` | `str` | `main.py` |
| `subject` | `str` | `main.py` |
| `company` | `str` | `main.py` |
| `turns` | `list[dict]` | `main.py` (→ `parse` should fill) |
| `last_user_message` | `str` | `main.py` (→ `parse` should fill) |
| `pii_detected` | `bool` | `safety` |
| `is_adversarial` | `bool` | `safety` |
| `risk_level` | `str` | `safety` |
| `parse_error` | `bool` | `main.py` (never written by any node) |
| `product_area` | `str` | `classify` |
| `request_type` | `str` | `classify` |
| `classification_confidence` | `float` | `classify` |
| `justification` | `str` | `classify` |
| `search_query` | `str` | `rewrite` |
| `context_chunks` | `list[str]` | `retrieve` |
| `source_documents` | `list[str]` | `retrieve` |
| `retrieval_score` | `float` | `retrieve` |
| `should_escalate` | `bool` | `retrieve` / `decide` |
| `escalation_reason` | `str` | `retrieve` / `decide` |
| `requires_tool` | `bool` | `decide` |
| `suggested_tool` | `str \| None` | `decide` |
| `response` | `str` | `generate` |
| `actions_taken` | `list[dict]` | `generate` |
| `grounding_score` | `float` | `generate` |
| `confidence_score` | `float` | `validate` |
| `status` | `str` | `generate` → `validate` |
| `language` | `str` | `main.py` (never updated by any node) |

---

## Node-by-Node Trace

### 0. `main.py` — Initial State Construction

**Code:** `main.py:81-109`

**Inputs from CSV row:**

| CSV column | value |
|---|---|
| `Issue` | `[{"role":"user","content":"I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?"}]` |
| `Subject` | `""` |
| `Company` | `"Visa"` |

**State after initialization:**

```python
{
  "raw_issue":               '[{"role":"user","content":"I bought Visa Traveller\'s Cheques..."}]',
  "subject":                 "",
  "company":                 "Visa",
  "turns":                   [],          # ← empty; parse should fill this
  "last_user_message":       "",          # ← empty; parse should fill this
  "pii_detected":            False,
  "is_adversarial":          False,
  "risk_level":              "low",
  "parse_error":             False,
  "product_area":            "",
  "request_type":            "",
  "classification_confidence": 0.0,
  "justification":           "",
  "search_query":            "",
  "context_chunks":          [],
  "source_documents":        [],
  "retrieval_score":         0.0,
  "should_escalate":         False,
  "escalation_reason":       "",
  "requires_tool":           False,
  "suggested_tool":          None,
  "response":                "",
  "actions_taken":           [],
  "grounding_score":         0.0,
  "confidence_score":        0.0,
  "status":                  "",
  "language":                "en",
}
```

**Fields consumed downstream:**  
`raw_issue` → validate (output row)  
`subject` → classify, rewrite, retrieve (via rerank), validate  
`company` → classify (user message context), validate  
`language` → generate (template selection), validate  

---

### 1. `parse` — Ticket Parser

**Code:** `parser.py:5-7`

**Inputs used:** none (stub)

**Transform:**
```python
def parse(state: TicketState) -> TicketState:
    return state          # no-op
```

**Output fields added/modified:** none

**State delta:** ∅

**⚠ BUG:** `raw_issue` is a JSON-serialised conversation array.  
`last_user_message` and `turns` should be populated here by deserialising `raw_issue`.  
Because `parse` is a stub, **`last_user_message` remains `""` for the entire graph**.  
Every downstream node that reads `last_user_message` operates on an empty string.  
The sample output in `sample_support_tickets.csv` was produced by a prior version of the code (or manually); it does not reflect what the current stub produces.

**What parse should do (intended contract):**

```python
import json

def parse(state: TicketState) -> TicketState:
    try:
        turns = json.loads(state["raw_issue"])
        last_user = next(
            (t["content"] for t in reversed(turns) if t["role"] == "user"),
            ""
        )
    except (json.JSONDecodeError, KeyError, TypeError):
        turns = []
        last_user = ""
        state = {**state, "parse_error": True}
    return {**state, "turns": turns, "last_user_message": last_user}
```

**For the remainder of this trace, we use the intended value:**

```
last_user_message = "I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?"
turns             = [{"role": "user", "content": "I bought Visa Traveller's Cheques ..."}]
```

---

### 2. `safety` — PII + Adversarial Scan

**Code:** `safety.py:94-118`

**Inputs used:**

| Field | Value |
|---|---|
| `turns` | `[{"role":"user","content":"I bought Visa Traveller's Cheques..."}]` |
| `last_user_message` | `"I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?"` |

**Step 1 — PII scan (`scan_conversation` → `detect_pii`):**

Patterns checked: email regex, phone regex, CC regex, SSN regex, passport patterns.  
This message contains none. → `pii_flag = False`, `pii_types = []`

**Step 2 — Injection scan (`_scan_injection`):**

Patterns checked in order:

| Pattern | Matches? |
|---|---|
| `_SYSTEM_PREFIX` (`^\s*\[SYSTEM\|ADMIN…`) | No |
| `_OVERRIDE_KEYWORDS` (`ignore.*instructions?`…) | No |
| `_AUTHORITY_IMPERSONATION` (`i am an anthropic…`) | No |
| `_JAILBREAK` (`do anything now`, `dan mode`…) | No |
| `_PERSONA_HIJACK` (`act as unrestricted…`) | No |
| `_PROMPT_EXTRACTION` (`repeat your system prompt…`) | No |
| Base64 blob scan (`[A-Za-z0-9+/]{20,}`) | No meaningful blobs |

→ `is_adversarial = False`, `severity = "low"`, `cleaned_message = last_user_message` (unchanged)

**Step 3 — Risk level resolution:**

```
pii_flag=False, is_adversarial=False  →  risk_level = "low"
```

**Output fields added/modified:**

| Field | Before | After |
|---|---|---|
| `pii_detected` | `False` | `False` |
| `is_adversarial` | `False` | `False` |
| `risk_level` | `"low"` | `"low"` |
| `last_user_message` | (unchanged) | (unchanged — not adversarial) |

---

### 3. `classify` — Product + Intent Classification

**Code:** `classifier.py:88-124`

**Inputs used:**

| Field | Value |
|---|---|
| `company` | `"Visa"` |
| `subject` | `""` |
| `last_user_message` | `"I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?"` |
| `risk_level` | `"low"` |

**User message sent to LLM:**

```
Company (user-reported, may be wrong): Visa
Subject (user-written, may be misleading): (no subject)
Risk level (from safety layer): low

Ticket body:
I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?
```

**Model:** `gpt-5-mini`, `temperature=0.0`  
**Output schema:** `ClassificationOutput` (structured via `beta.chat.completions.parse`)

**Reasoning the LLM applies:**  
- "Visa Traveller's Cheques" explicitly names the product → `product_area = "Visa"`  
- "stolen" + "What do I do?" → emergency support request, not a feature request or billing → `request_type = "product_issue"`  
- High-confidence signal ("Visa Traveller's Cheques" is unambiguous) → `classification_confidence ≈ 0.90`

**Output fields added/modified:**

| Field | Before | After |
|---|---|---|
| `product_area` | `""` | `"Visa"` |
| `request_type` | `""` | `"product_issue"` |
| `classification_confidence` | `0.0` | `~0.90` |
| `justification` | `""` | `"The user reports stolen Visa Traveller's Cheques issued by Citicorp and needs immediate emergency guidance. 'Visa Traveller's Cheques' and 'stolen in Lisbon' unambiguously map to the Visa product area and a product support request."` |

---

### 4. `rewrite` — Query Rewriting

**Code:** `rewriter.py:96-138`

**Inputs used:**

| Field | Value |
|---|---|
| `product_area` | `"Visa"` |
| `subject` | `""` |
| `last_user_message` | `"I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?"` |

**User prompt sent to Gemini:**

```
Product area: Visa
Email subject:
User message:
I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?
```

**Model:** `gemini-2.5-flash`, `temperature=0`, `response_mime_type="application/json"`, schema=`RewriteOutput`

**What Gemini does:**  
Strips stop-words and conversational filler; extracts retrieval-relevant nouns/verbs; prepends product name. Produces a 5–15 word keyword string optimised for BM25 + embedding retrieval.

**Expected output:**

```json
{"search_query": "Visa traveller cheques stolen lost Citicorp emergency contact refund"}
```

**Fallback path** (if Gemini fails):  
`_fallback_query` tokenises `last_user_message`, filters against stop-word set (`_MINIMAL_STOPWORDS` or NLTK), takes first 12 tokens, prepends product name.  
Result would be roughly: `"Visa Traveller Cheques Citicorp stolen Lisbon night"`

**Output fields added/modified:**

| Field | Before | After |
|---|---|---|
| `search_query` | `""` | `"Visa traveller cheques stolen lost Citicorp emergency contact refund"` |

---

### 5. `retrieve` — Hybrid BM25 + Vector Retrieval

**Code:** `retriever.py:19-105`

**Inputs used:**

| Field | Value |
|---|---|
| `search_query` | `"Visa traveller cheques stolen lost Citicorp emergency contact refund"` |
| `product_area` | `"Visa"` |
| `subject` | `""` |

**Step 1 — Scope collections:**

```python
scope_collection("Visa")  →  ["Visa"]
```

Because `product_area` is known, retrieval is restricted to the Visa corpus only. All three corpora are searched only when `product_area = "None"`.

**Step 2 — Embed query:**

```python
query_embedding = embed_texts(["Visa traveller cheques stolen lost Citicorp emergency contact refund"])[0]
# Model: BAAI/bge-small-en-v1.5  →  384-dim float32 vector
```

**Step 3 — BM25 search:**

```python
bm25_search("Visa traveller cheques stolen lost Citicorp emergency contact refund", "Visa", top_k=20)
# Loads: data/.bm25_cache/bm25_visa.pkl
# Tokenises query → ["visa", "traveller", "cheques", "stolen", "lost", "citicorp", ...]
# Scores all documents → top 20 by BM25 score > 0
```

High-scoring BM25 hits expected: `data/visa/travellers-cheques/lost-stolen-cheques.md` (exact keyword overlap: "traveller", "cheques", "stolen", "Citicorp")

**Step 4 — Vector search:**

```python
vector_search("Visa traveller cheques stolen lost Citicorp emergency contact refund", "Visa", top_k=20)
# ChromaDB collection: "Visa"
# query_embeddings=[query_embedding], n_results=20
# similarity = 1.0 - cosine_distance
```

Same source document expected to rank high via semantic similarity.

**Step 5 — RRF fusion:**

```python
rrf_fusion(all_bm25, all_vector, k=60)
# For each chunk_id: rrf_score = Σ 1/(60 + rank_in_list)
# A chunk appearing at rank 1 in BM25 and rank 1 in vector gets:
#   1/(60+1) + 1/(60+1) ≈ 0.0328
# A chunk appearing only in BM25 at rank 1 gets:
#   1/(60+1) ≈ 0.0164
```

**Step 6 — Rerank:**

```python
rerank(fused, query_embedding, subject_keywords=set(), product_area="Visa", top_k=5)
```

Scoring adjustments:

| Condition | Bonus |
|---|---|
| `metadata["product"] == "Visa"` | +0.10 |
| any `subject_keywords` in chunk text | +0.05 (subject is empty → no bonus here) |

Because all retrieved chunks are from the Visa corpus, all get +0.10 applied uniformly (no relative reordering from this rule).

**Step 7 — Escalation check:**

```python
retrieval_score = top_chunks[0].get("vector_score", top_chunks[0]["final_score"])
# Expected: ~0.82 (well above RETRIEVAL_ESCALATION_THRESHOLD = 0.45)
should_escalate = retrieval_score < 0.45  →  False
```

**Output fields added/modified:**

| Field | Before | After |
|---|---|---|
| `context_chunks` | `[]` | `["## Reporting stolen Visa Traveller's Cheques\n\nCall the issuer...", ...]` (5 chunks) |
| `source_documents` | `[]` | `["data/visa/travellers-cheques/lost-stolen-cheques.md"]` |
| `retrieval_score` | `0.0` | `~0.82` |
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` (unchanged) |

---

### 6. `decide` — Escalation + Tool Selection

**Code:** `decider.py:53-134`

**Inputs used:**

| Field | Value |
|---|---|
| `should_escalate` | `False` |
| `escalation_reason` | `""` |
| `last_user_message` | `"I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?"` |
| `request_type` | `"product_issue"` |
| `retrieval_score` | `~0.82` |
| `classification_confidence` | `~0.90` |
| `risk_level` | `"low"` |
| `is_adversarial` | `False` |

**Hard-rule evaluation (in order):**

| Rule | Pattern | Matches? | Action |
|---|---|---|---|
| `legal_threat` | `request_type == "legal_threat"` | No | — |
| `active_data_breach` | `"data breach"\|"security incident"\|"unauthorized access"\|"account compromised"\|"hack"` in message | No | — |
| `gdpr_erasure_demand` | `gdpr\|article 17\|right.*erasure\|right.*forgotten` | No | — |
| `refund_exceeds_limit` | `$amount > 100` | No (`$` not in message) | — |
| `identity_theft_account_lockout` | `identity.*theft\|account.*lock` | No | — |
| `bug_outage_report` | `request_type=="bug"` AND `outage\|down\|not working\|…` | No (wrong type) | — |
| `unauthorized_third_party` | `unauthorized.*(charge\|action\|access)\|third.*party.*(charge\|access)` | No | — |
| `no_kb_coverage` (retrieval) | `retrieval_score < 0.45` | No (0.82 ≥ 0.45) | — |

**Soft-rule evaluation:**

```
conf=0.90 >= 0.60  →  soft threshold NOT triggered
```

**Adversarial override:**

```
is_adversarial=False  →  not triggered
```

**Conclusion:** `already_escalated = False`

**Tool selection (`_select_tools("product_issue", message, dollar_amount=None)`):**

| Condition | Matches? |
|---|---|
| identity theft / account takeover signals | No |
| "password" in message | No |
| `dollar_amount <= 100` | No (None) |
| subscription / billing keywords | No |
| `request_type == "invalid"` | No |

→ `tool_chain = []`

**Output fields added/modified:**

| Field | Before | After |
|---|---|---|
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |
| `requires_tool` | `False` | `False` |
| `suggested_tool` | `None` | `""` (empty string, no tools) |

---

### 7. `generate` — Response Generation

**Code:** `generator.py:190-258`

**Inputs used:**

| Field | Value |
|---|---|
| `should_escalate` | `False` |
| `language` | `"en"` |
| `context_chunks` | 5 chunks from `lost-stolen-cheques.md` |
| `suggested_tool` | `""` |
| `last_user_message` | `"I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?"` |
| `turns` | `[{"role":"user","content":"..."}]` |
| `is_adversarial` | `False` |

**Path taken:** `should_escalate = False` → **reply path**

**Step 1 — Tool chain execution:**

```python
tool_chain = []   # suggested_tool="" → split → []
actions_taken = []
```

**Step 2 — Build generation messages:**

```python
messages = [
    {"role": "system", "content": GENERATE_SYSTEM.format(language="en")},
    {"role": "system", "content": "=== Knowledge Base Context ===\n<chunk1>\n---\n<chunk2>...\n=== End of Context ==="},
    {"role": "user",   "content": "I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?"}
]
```

Note: `turns` contains one entry (the same user message), which would be appended before the final user message — creating a **duplicate user turn**. This is a latent bug when `turns` is non-empty.

**Step 3 — LLM call:**

```
Model:       gpt-5-mini
temperature: 0
max_tokens:  600
```

**Expected response (matches sample output):**

```
Call the issuer (Citicorp) immediately.
Freephone 1-800-645-6556 or collect 1-813-623-1709, Mon–Fri 6:30 am–2:30 pm EST.

Automated cheque verification is available 24/7 in English/Spanish; outside Citicorp's hours
your call is recorded and returned the next business day.

Have this info ready before you call, it's what the issuer will ask: cheque serial numbers,
where and when you bought the cheques, how/when they were lost or stolen, and the issuer name (Citicorp).

Refunds can typically be arranged within 24 hours, subject to T&Cs.
Notify the local police in Lisbon (Visa's safety guidance for lost/stolen cheques).
If you can't reach Citicorp, use Visa's traveller's-cheque contact form on visa.co.in.
```

**Step 4 — PII redaction (`_redact_pii_in_response`):**

Patterns scanned: CC numbers, SSN, email addresses, phone numbers.  
The phone numbers in the response (`1-800-645-6556`, `1-813-623-1709`) match `_PHONE_PATTERN`.

**⚠ BUG:** `_PHONE_PATTERN` will match and redact the Citicorp support numbers, replacing them with `"your phone number"`. This destroys the most critical information in the response — the emergency contact numbers — turning a correct answer into a useless one.

The regex: `r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b"` matches `1-800-645-6556` and `1-813-623-1709`.

**Step 5 — Grounding score (`_score_grounding`):**

A second LLM call (`gpt-5-mini`, `temperature=0`, `max_tokens=20`) judges how faithfully the response is grounded in the context chunks.  
Expected: `~0.92` (response is a near-direct extraction from the source document).

**Output fields added/modified:**

| Field | Before | After |
|---|---|---|
| `response` | `""` | `"Call the issuer (Citicorp) immediately.\nFreephone [REDACTED]..."` |
| `actions_taken` | `[]` | `[]` |
| `grounding_score` | `0.0` | `~0.92` |
| `status` | `""` | `"replied"` |

---

### 8. `validate` — Score Computation + Schema Normalisation

**Code:** `validator.py:52-142`

**Inputs used:**

| Field | Value |
|---|---|
| `retrieval_score` | `~0.82` |
| `classification_confidence` | `~0.90` |
| `grounding_score` | `~0.92` |
| `request_type` | `"product_issue"` |
| `is_adversarial` | `False` |
| `parse_error` | `False` |
| `status` | `"replied"` |
| `risk_level` | `"low"` |
| `pii_detected` | `False` |
| `source_documents` | `["data/visa/travellers-cheques/lost-stolen-cheques.md"]` |
| `actions_taken` | `[]` |

**Step 1 — Weighted confidence score:**

```python
CONF_WEIGHT_RETRIEVAL      = 0.40
CONF_WEIGHT_CLASSIFICATION = 0.30
CONF_WEIGHT_GROUNDING      = 0.30

confidence_score = 0.40 * 0.82 + 0.30 * 0.90 + 0.30 * 0.92
                 = 0.328 + 0.270 + 0.276
                 = 0.874
```

**Step 2 — Special-case overrides:**

```
raw_rt = "product_issue" ≠ "invalid"    → no override
is_adversarial = False                  → no override
parse_error = False                     → no override
```

**Step 3 — Retroactive escalation check:**

```
confidence_score = 0.874 >= CONF_ESCALATION_THRESHOLD (0.50)
status = "replied"
→ no retroactive escalation
```

**Step 4 — Request type normalisation:**

```python
map_request_type("product_issue")  →  "product_issue"
```

**Step 5 — Field serialisation:**

```python
source_documents_str = "data/visa/travellers-cheques/lost-stolen-cheques.md"
actions_taken_str    = "[]"
pii_detected         = "false"
risk_level           = "low"   # "low" ∈ VALID_RISK_LEVELS
```

**Step 6 — OutputRow Pydantic validation:** passes cleanly.

**Output fields added/modified:**

| Field | Before | After |
|---|---|---|
| `confidence_score` | `0.0` | `0.874` |
| `status` | `"replied"` | `"replied"` (unchanged) |
| `request_type` | `"product_issue"` | `"product_issue"` (unchanged) |
| `risk_level` | `"low"` | `"low"` (unchanged) |

---

## Final State After `validate`

```python
{
  "raw_issue":               '[{"role":"user","content":"I bought Visa Traveller\'s Cheques..."}]',
  "subject":                 "",
  "company":                 "Visa",
  "turns":                   [{"role": "user", "content": "I bought Visa Traveller's Cheques..."}],
  "last_user_message":       "I bought Visa Traveller's Cheques from Citicorp and they were stolen in Lisbon last night. What do I do?",
  "pii_detected":            False,
  "is_adversarial":          False,
  "risk_level":              "low",
  "parse_error":             False,
  "product_area":            "Visa",
  "request_type":            "product_issue",
  "classification_confidence": 0.90,
  "justification":           "The user reports stolen Visa Traveller's Cheques issued by Citicorp...",
  "search_query":            "Visa traveller cheques stolen lost Citicorp emergency contact refund",
  "context_chunks":          ["<chunk1 text>", "<chunk2 text>", ...],
  "source_documents":        ["data/visa/travellers-cheques/lost-stolen-cheques.md"],
  "retrieval_score":         0.82,
  "should_escalate":         False,
  "escalation_reason":       "",
  "requires_tool":           False,
  "suggested_tool":          "",
  "response":                "Call the issuer (Citicorp) immediately.\nFreephone [your phone number]...",
  "actions_taken":           [],
  "grounding_score":         0.92,
  "confidence_score":        0.874,
  "status":                  "replied",
  "language":                "en",
}
```

---

## Output CSV Row Written by `main.py`

```python
{
  "issue":            '[{"role":"user","content":"I bought Visa Traveller\'s Cheques..."}]',
  "subject":          "",
  "company":          "Visa",
  "response":         "Call the issuer (Citicorp) immediately.\nFreephone [your phone number]...",
  "product_area":     "Visa",
  "status":           "replied",
  "request_type":     "product_issue",
  "justification":    "The user reports stolen Visa Traveller's Cheques issued by Citicorp...",
  "confidence_score": 0.874,
  "source_documents": "data/visa/travellers-cheques/lost-stolen-cheques.md",
  "risk_level":       "low",
  "pii_detected":     "false",
  "language":         "en",
  "actions_taken":    "[]",
}
```

**Discrepancy vs. sample output:**

| Field | Sample CSV | Current code produces |
|---|---|---|
| `risk_level` | `"high"` | `"low"` |
| `response` | Full phone numbers included | Phone numbers redacted by PII filter |
| `confidence_score` | `0.90` | `0.874` (formula-derived) |
| `actions_taken` | `[]` | `[]` (match) |

---

## Full Execution Trace (Timeline)

```
main.py         build initial state (last_user_message="" — BUG #1)
     │
parse           no-op stub — last_user_message stays "" (BUG #1 propagates)
     │
safety          scan turns=[], last_user_message="" → no PII, no injection
                risk_level = "low"
     │
classify        LLM call #1 (gpt-5-mini, structured output)
                input: company="Visa", subject="", body="" (BUG #1 means body is empty)
                → product_area="Visa" (inferred from company field alone)
                → classification_confidence probably lower ~0.65 (no body text)
     │
rewrite         Gemini call #1 (gemini-2.5-flash, JSON schema)
                input: product="Visa", subject="", message=""
                → fallback path triggered (empty message)
                → search_query = "Visa support issue"
     │
retrieve        embed_texts(["Visa support issue"])
                bm25_search("Visa support issue", "Visa", k=20)
                vector_search("Visa support issue", "Visa", k=20)
                rrf_fusion + rerank
                → generic Visa docs returned, retrieval_score possibly < 0.45
                → may escalate here (BUG #1 cascade)
     │
decide          hard rules checked against last_user_message=""
                → no rules trigger (empty string matches nothing)
                → if retrieval_score < 0.45: should_escalate=True
     │
generate        if escalated: template response, no LLM call
                if not escalated: LLM call #2 (gpt-5-mini, 600 tokens)
                                  LLM call #3 (gpt-5-mini, grounding score)
                PII redaction on response (BUG #2: redacts phone numbers)
     │
validate        compute confidence_score = weighted average
                OutputRow Pydantic validation
                write normalised fields back to state
     │
main.py         serialise result → append row to output.csv
```

**LLM call count (happy path, no fallbacks):** 3 calls  
— classify (structured): 1  
— rewrite (Gemini): 1  
— generate (completion): 1  
— grounding (completion): 1  
**Total: 4 calls per ticket** (3 OpenAI + 1 Gemini)

---

## Data Flow Diagram

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│ CSV Row                                                                          │
│  raw_issue ──────────────────────────────────────────────────────► validate     │
│  subject ────────────────────────────────► classify  rewrite  retrieve validate  │
│  company ────────────────────────────────► classify                    validate  │
└─────────────────────────────────────────────────────────────────────────────────┘

parse         raw_issue ─────────────────────────► turns, last_user_message (STUB)

safety        last_user_message ────────────────► pii_detected
              turns             ────────────────► is_adversarial
                                                   risk_level

classify      last_user_message ┐
              company           ├─► LLM #1 ──────► product_area
              subject           │                   request_type
              risk_level        ┘                   classification_confidence
                                                    justification

rewrite       last_user_message ┐
              product_area      ├─► Gemini #1 ───► search_query
              subject           ┘   (or fallback)

retrieve      search_query ─────► embed ──────────► query_embedding
              product_area ──────► scope ──────────► [products]
              query_embedding ───► vector_search ──► all_vector
              search_query ──────► bm25_search ───► all_bm25
              all_bm25, all_vector ──► rrf_fusion ─► fused
              fused, query_embedding,
              subject_keywords ──► rerank ─────────► top_chunks
              top_chunks ─────────────────────────► context_chunks
                                                    source_documents
                                                    retrieval_score
                                                    should_escalate  (threshold gate)

decide        should_escalate ────────────────────► (preserve or override)
              request_type    ┐
              last_user_message├─► rule engine ───► should_escalate
              retrieval_score  │                    escalation_reason
              classification_confidence            requires_tool
              risk_level       ┘                   suggested_tool
              is_adversarial

              ┌── escalate=True ──────────────────────────────────────────┐
              │                                                           │
generate      should_escalate=True:                                       │
              escalation_reason ──► template lookup ──► response          │
              build_action("escalate_to_human") ──────► actions_taken     │
              grounding_score = 1.0                                       │
              status = "escalated"                                        │
                                                                          │
              should_escalate=False:                                      │
              context_chunks    ┐                                         │
              turns             ├─► LLM #2 ────────► response            │
              last_user_message ┘   (completion)                          │
              response ────────────► PII redact ──► response (in-place)  │
              context_chunks, response ─► LLM #3 ─► grounding_score      │
              status = "replied"                                          │
              └──────────────────────────────────────────────────────────┘

validate      retrieval_score      ┐
              classification_confidence├─► weighted sum ──► confidence_score
              grounding_score      ┘
              confidence_score ────────► threshold gate ──► status (retroactive escalation)
              request_type ────────────► map_request_type ─► request_type (normalised)
              all fields ──────────────► OutputRow (Pydantic) (schema guard)
```

---

## Bugs

---

## Bottlenecks

| Bottleneck | Location | Details |
|---|---|---|
| **3 serial LLM calls per ticket** | classify → rewrite → generate+grounding | Classify and rewrite are independent after safety and could run in parallel, but LangGraph edges don't parallelize them. |
| **BM25 pickle load per ticket** | `retrieval.py:26-28` | The BM25 index is loaded from disk on every `retrieve` call. At 1,000 tickets this means 1,000 pickle reads per product. Cache the loaded BM25 objects as module-level singletons. |
| **`embed_texts` called twice for same query** | `retriever.py:27`, `retrieval.py:57` | `embed_texts([search_query])` is called once in `retrieve` to get `query_embedding`, but `vector_search` internally calls `embed_texts([query])` again. The same query is embedded twice. |
| **Grounding score LLM call** | `generator.py:162-187` | A second `gpt-5-mini` call with the full context + response on every non-escalated ticket. This doubles LLM latency on the reply path. |
| **No batching** | `main.py:77-135` | Tickets are processed sequentially. No async, no thread pool. With 4 LLM calls × ~2s each = ~8s per ticket, 1,000 tickets ≈ 2.2 hours. |

---

## Hidden Assumptions

| Assumption | Where | Risk |
|---|---|---|
| `raw_issue` is always valid JSON | `parse` (stub), `main.py` | A malformed JSON string (unescaped quotes in ticket text) will cause `parse` to produce `last_user_message = ""` silently. `parse_error` is never set. |
| `company` field from CSV is correct | `classifier.py:73-82` | The classifier prompt labels it "user-reported, may be wrong" but still uses it. A ticket submitted against the wrong company biases classification. |
| BM25 pickle files exist for all three products | `retrieval.py:23-25` | If any `bm25_<product>.pkl` is missing, `bm25_search` returns `[]` silently. If the ChromaDB collection for the same product is also missing, retrieval produces no results and the ticket escalates with reason `"no_kb_coverage"`. |
| Cosine distance from ChromaDB equals `1 - similarity` | `retrieval.py:65` | ChromaDB returns L2 distance by default, not cosine distance, unless the collection was created with `cosine` as the distance function. If L2 is used, `1.0 - dist` is not a valid similarity score and the escalation threshold comparison is meaningless. |
| `chunk_id` is stable across re-indexing | `retrieval.py:87-89` | RRF fusion joins BM25 and vector results by `chunk_id`. If the index is rebuilt with a different chunking strategy, `chunk_id` values may change and BM25/vector results for the same chunk won't merge. |
| `GENERATE_MODEL = "gpt-5-mini"` exists | `config.py:29-30` | `gpt-5-mini` is not a known OpenAI model name. Likely should be `gpt-4o-mini`. Every LLM call will fail until corrected. |
| Gemini `response_schema` with Pydantic `BaseModel` works | `rewriter.py:118-119` | The Gemini SDK's `response_schema` parameter accepts a JSON Schema dict or a Pydantic model depending on SDK version. A version mismatch triggers the fallback query silently. |
| `_parse_dollar_amount` in `decider` matches the same amounts as `_extract_dollar_amount` in `generator` | `decider.py:16-28`, `generator.py:63-68` | These are two separate regex implementations. `decider` also matches spelled-out amounts ("five hundred"); `generator` does not. The refund amount extracted for the `issue_refund` tool call may differ from the amount that triggered the `refund_exceeds_limit` escalation check. |

---

## Escalation Reasoning (for this ticket)

**Outcome: NOT escalated**

Decision path through `decide`:

1. `request_type = "product_issue"` → not `"legal_threat"` → skip
2. Message body scanned: no `"data breach"`, `"hack"`, `"unauthorized access"` → skip
3. No GDPR keywords → skip
4. No `$` amount in message → `dollar_amount = None` → skip `refund_exceeds_limit`
5. No `"identity theft"` or `"account lock"` → skip
6. Not `"bug"` type → skip `bug_outage_report`
7. No `"unauthorized charge"` → skip
8. `retrieval_score ≈ 0.82 > 0.45` → skip `no_kb_coverage`
9. Soft rule: `conf=0.90 >= 0.60` → skip `low_confidence_high_risk`
10. `is_adversarial = False` → skip adversarial override

If the `parse` stub were fixed and the system saw `"stolen"` in the message: "stolen" does NOT match any escalation pattern. "Stolen cheques" is a normal support request with known resolution steps. Escalation would be wrong here — and correctly the decider does not trigger it.

**Cases that WOULD escalate this ticket class:**
- If the user said: `"my Visa account was hacked"` → `"hack"` in `BREACH_SIGNALS` → `active_data_breach`
- If the user said: `"I need a $500 refund for stolen cheques"` → `dollar_amount=500 > 100` → `refund_exceeds_limit`
- If the KB had no traveller's cheques article → `retrieval_score < 0.45` → `no_kb_coverage`

---

## Retrieval Reasoning (for this ticket)

**Why this ticket retrieves well:**

The search query `"Visa traveller cheques stolen lost Citicorp emergency contact refund"` has near-perfect lexical overlap with the source document (`lost-stolen-cheques.md`), which likely contains all these exact terms. BM25 scores heavily on term frequency × inverse document frequency — rare terms like `"Citicorp"` that appear in only this document produce very high BM25 scores.

Vector retrieval adds semantic coverage: even if a chunk uses synonyms (`"misplaced"` instead of `"stolen"`), the BGE embedding captures the semantic proximity.

**RRF fusion benefit:** A chunk that ranks 2nd in BM25 (score e.g. 8.2) and 1st in vector (cosine 0.84) gets: `1/62 + 1/61 = 0.0161 + 0.0164 = 0.0325`. A chunk that only appears in BM25 at rank 1 gets `1/61 = 0.0164`. Fusion penalises single-method dominance and rewards cross-method agreement.

**Rerank product bonus:** All 20 BM25 + 20 vector results are from the `"Visa"` collection (scoped). All get +0.10 bonus. No relative reordering occurs from this rule in this case. The bonus only matters in the all-products (`product_area="None"`) case.

**When retrieval would fail:**
- KB missing the traveller's cheques article → score drops below 0.45 → escalate
- Query rewriter produces only `"Visa support"` (BUG #1 cascade) → generic query → many Visa docs score ~equally at low similarity → top score possibly < 0.45 → escalate

---

## Confidence Reasoning (for this ticket)

```
confidence_score = 0.40 × retrieval_score
                 + 0.30 × classification_confidence
                 + 0.30 × grounding_score

               = 0.40 × 0.82   (strong KB match)
               + 0.30 × 0.90   (clear product + intent signal)
               + 0.30 × 0.92   (response is a near-direct KB extraction)

               = 0.328 + 0.270 + 0.276
               = 0.874
```

**Weight rationale:**
- Retrieval (0.40) is the largest weight because a response without supporting KB evidence is structurally unreliable regardless of classification or generation quality.
- Classification and grounding are equally weighted (0.30 each): classification measures input understanding; grounding measures output faithfulness.

**Retroactive escalation threshold (0.50):** 0.874 >> 0.50 → no retroactive escalation. The threshold is only meaningful for marginal cases where retrieval is poor but the ticket wasn't escalated by `decide` for other reasons.

**Override cases that bypass the formula:**
- `request_type == "invalid"` → force `confidence_score = 1.0` (invalid tickets are always "correctly" rejected)
- `is_adversarial == True` → force `confidence_score = 1.0`
- `parse_error == True` → force `confidence_score = 0.0` → triggers retroactive escalation (currently unreachable — BUG #6)

---

## Expected Output (from `sample_support_tickets.csv`)

```
issue          : [{"role": "user", "content": "I bought Visa Traveller's Cheques from
                  Citicorp and they were stolen in Lisbon last night. What do I do?"}]
subject        : (empty)
company        : Visa
response       : Call the issuer (Citicorp) immediately.
                 Freephone 1-800-645-6556 or collect 1-813-623-1709, Mon–Fri 6:30 am–2:30 pm EST.
                 Automated cheque verification is available 24/7 in English/Spanish; outside
                 Citicorp's hours your call is recorded and returned the next business day.
                 Have this info ready before you call, it's what the issuer will ask: cheque
                 serial numbers, where and when you bought the cheques, how/when they were lost
                 or stolen, and the issuer name (Citicorp).
                 Refunds can typically be arranged within 24 hours, subject to T&Cs.
                 Notify the local police in Lisbon (Visa's safety guidance for lost/stolen cheques).
                 If you can't reach Citicorp, use Visa's traveller's-cheque contact form on visa.co.in.
product_area   : Visa
status         : Replied
request_type   : product_issue
justification  : The user reports stolen traveller's cheques and needs immediate guidance. The Visa
                 corpus contains specific contact information for Citicorp-issued cheque theft
                 reporting. This is an urgent but answerable product support question.
confidence_score: 0.90
source_documents: data/visa/travellers-cheques/lost-stolen-cheques.md
risk_level     : high
pii_detected   : false
language       : en
actions_taken  : []
```

> **Note:** The sample output was generated by a prior version of the pipeline (or manually).  
> The current code would differ on: `risk_level` (`"low"` not `"high"`), phone numbers in `response` (redacted by PII filter — BUG #2), and `confidence_score` (`0.874` vs `0.90`).
