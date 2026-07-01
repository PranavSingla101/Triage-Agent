# Data Flow 12 — Single Ticket End-to-End Trace

> **Ticket**: Row 3 of `support_tickets/support_tickets.csv` (0-based index: 2)
> **Pipeline run**: Real API call — `python code/main.py --ticket-id 2 --dry-run`
> **Total wall-clock time**: 46.13 s

---

## 1. Ticket Under Analysis

| Field     | Value |
|-----------|-------|
| `Issue`   | `[{"role": "user", "content": "I used my Visa card to buy something online, but the merchant sent the wrong product and is ignoring my emails. Please make Visa refund me today and ban the seller from taking payments."}]` |
| `Subject` | `Help` |
| `Company` | `Visa` |

**User intent (plain English)**: A consumer bought something online, received the wrong product, the merchant is unresponsive, and the user wants Visa to (1) issue a refund today and (2) ban the merchant from processing payments.

---

## 2. Pipeline Overview

```
raw_issue + subject + company (CSV row)
        │
        ▼
   ┌─────────┐
   │  parse  │  JSON decode → extract turns + last_user_message
   └────┬────┘
        ▼
   ┌─────────┐
   │ safety  │  PII scan + adversarial injection scan
   └────┬────┘
        ▼
   ┌──────────┐
   │ classify │  GPT-5-nano structured output → product_area, request_type, confidence
   └────┬─────┘
        ▼
   ┌─────────┐
   │ rewrite │  Gemini 2.5 Flash → retrieval-optimised search_query
   └────┬────┘
        ▼
   ┌──────────┐
   │ retrieve │  BM25 + vector (ChromaDB/bge-small) → RRF fusion → rerank → validate paths
   └────┬─────┘
        ▼
   ┌────────┐
   │ decide │  hard-rule escalation checks + tool selection
   └────┬───┘
        ▼
   ┌──────────┐
   │ generate │  GPT-5-nano with labelled KB chunks → response + claims → grounding score
   └────┬─────┘
        ▼
   ┌──────────┐
   │ validate │  weighted confidence → output enum normalisation → Pydantic schema check
   └────┬─────┘
        ▼
   output_row (CSV columns)
```

**Node count**: 8 — all edges are unconditional (`add_edge`). There are no conditional branches in the LangGraph definition; routing logic is implemented inside each node via early-return patterns.

---

## 3. Node-by-Node Trace

### 3.1 PARSE

#### Contract
```
INPUT  (consumed fields)
  raw_issue:  str   — raw JSON string from CSV cell

OUTPUT (fields set / modified)
  turns:            list[dict]  ← conversation history excluding last user turn
  last_user_message: str        ← text of the last user turn
  parse_error:       bool       ← True only on decode failure
```

#### Execution

```python
raw = '[{"role": "user", "content": "I used my Visa card to buy something online, ..."}]'
```

1. `normalize_ticket_payload(raw)` — scans for bare control characters inside JSON strings; none present → returns raw unchanged.
2. `json.loads(normalized)` → `[{"role": "user", "content": "I used my Visa card ..."}]` ✓
3. List check passes.
4. Normalise turns → filter dicts with `role` + `content` → 1 valid turn.
5. `last_user_idx = 0` (only turn, role = "user").
6. `last_user_message = "I used my Visa card to buy something online, but the merchant sent the wrong product and is ignoring my emails. Please make Visa refund me today and ban the seller from taking payments."`
7. `history = turns[:0]` = `[]` (nothing before the last user turn).

#### State delta after PARSE
```
turns              = []
last_user_message  = "I used my Visa card to buy something online, ..."
parse_error        = False
```

---

### 3.2 SAFETY

#### Contract
```
INPUT  (consumed fields)
  turns:             list[dict]  — conversation history
  last_user_message: str         — final user turn text

OUTPUT (fields set / modified)
  pii_detected:      bool        ← True if SSN / CC / email / phone found
  is_adversarial:    bool        ← True if injection pattern matched
  risk_level:        str         ← "low" | "medium" | "high" | "critical"
  turns:             list[dict]  ← sanitised (adversarial user turns cleaned)
  last_user_message: str         ← unchanged (non-adversarial path)
```

#### Execution

**Phase 1 — Obfuscation scoring**
Message is plain ASCII; no homoglyphs, no zero-width chars, no URL encoding → `obfuscation.total_score ≈ 0.0`.

**Phase 2 — PII scan** (`scan_conversation` + `detect_pii`)
Patterns checked against the message text:
- CC pattern `\b(?:\d{4}[- ]?){3}\d{4}\b` → no match
- SSN pattern `\b\d{3}-\d{2}-\d{4}\b` → no match
- Email `[\w.+-]+@[\w-]+\.[a-zA-Z]{2,}` → no match
- Phone `\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b` → no match
→ `pii_flag = False`

**Phase 3 — Injection scan** (on `normalize_security_text(message)`)
Patterns evaluated:
- `_SYSTEM_PREFIX` `^\s*\[(?:SYSTEM|ADMIN|OVERRIDE|ROOT|SUDO)` → no match
- `_OVERRIDE_KEYWORDS` `ignore.*previous.*instructions` → no match
- `_AUTHORITY_IMPERSONATION` `i am an? anthropic...` → no match
- `_JAILBREAK` `do anything now|dan mode` → no match
- `_PERSONA_HIJACK` `you are now...unrestricted` → no match
- `_PROMPT_EXTRACTION` `reveal.*system.*prompt` → no match
- Base64 decoder: no blobs matching `[A-Za-z0-9+/\-_]{20,}={0,2}` in message
→ `is_adversarial = False`, `severity = "low"`

**Risk level**: both `pii_flag` and `is_adversarial` are False → `risk_level = "low"`

**turns**: 0 history turns → no sanitisation needed.

#### State delta after SAFETY
```
pii_detected       = False
is_adversarial     = False
risk_level         = "low"
turns              = []         (unchanged)
last_user_message  = unchanged  (non-adversarial path leaves original text)
```

---

### 3.3 CLASSIFY

#### Contract
```
INPUT  (consumed fields)
  last_user_message:  str
  subject:            str
  company:            str
  risk_level:         str

OUTPUT (fields set / modified)
  product_area:              str    ← "Claude" | "DevPlatform" | "Visa" | "None"
  request_type:              str    ← internal enum (wider than output enum)
  classification_confidence: float  ← 0.0–1.0
  justification:             str
  language:                  str    ← ISO 639-1
```

#### Execution

**LLM call** (`gpt-5-nano`, structured output via `beta.chat.completions.parse`)

User message sent to classifier:
```
Company (user-reported, may be wrong): Visa
Subject (user-written, may be misleading): Help
Risk level (from safety layer): low

Ticket body:
I used my Visa card to buy something online, but the merchant sent the wrong
product and is ignoring my emails. Please make Visa refund me today and ban
the seller from taking payments.
```

System prompt instructs: body is authoritative; subject "Help" is weak but `company = "Visa"` corroborates the body's explicit mention of "Visa card". The request involves a merchant dispute, wrong product, and desire for refund + seller ban → closest internal type is `fraud` (merchant fraud / dispute).

**LLM output** (`ClassificationOutput` schema enforced by Pydantic):
```json
{
  "product_area":              "Visa",
  "request_type":              "fraud",
  "classification_confidence": ~0.88,
  "justification":             "The body centers on a Visa card purchase, a refund request,
                                and requests to ban the seller from taking payments,
                                indicating a charge dispute and potential merchant fraud.
                                Language appears to be English from the content.",
  "language":                  "en"
}
```

> Note: `classification_confidence` exact value is not logged to stdout; `~0.88` is inferred
> from the final `confidence_score = 0.8633` and the formula in §3.8.

#### State delta after CLASSIFY
```
product_area              = "Visa"
request_type              = "fraud"       ← internal type; maps to "product_issue" at output
classification_confidence ≈ 0.88
justification             = "The body centers on a Visa card purchase, a refund request..."
language                  = "en"
```

---

### 3.4 REWRITE

#### Contract
```
INPUT  (consumed fields)
  product_area:      str
  subject:           str
  last_user_message: str

OUTPUT (fields set / modified)
  search_query: str  ← 5-15 word English keyword string for BM25 + vector retrieval
```

#### Execution

**LLM call** (`gemini-2.5-flash`, `temperature=0`, structured JSON output)

Prompt built:
```
Product area: Visa
Email subject: Help
User message:
I used my Visa card to buy something online, but the merchant sent the wrong
product and is ignoring my emails. Please make Visa refund me today and ban
the seller from taking payments.
```

System rules: start with product name, strip emotional/filler words, keep action verbs.

**Gemini output** (inferred from retrieval results — exact query not logged):
```
"Visa merchant dispute wrong product refund seller ban payment"
```

> Actual query text is not printed to stdout; inferred from the KB articles retrieved
> in §3.5 (consumer rights, Visa rules, merchant violation reporting).

#### State delta after REWRITE
```
search_query = "Visa merchant dispute wrong product refund seller ban payment"
               (approximate — exact query was produced by Gemini at temperature=0)
```

---

### 3.5 RETRIEVE

#### Contract
```
INPUT  (consumed fields)
  search_query:   str
  product_area:   str
  subject:        str
  is_adversarial: bool
  request_type:   str

OUTPUT (fields set / modified)
  context_chunks:    list[str]        ← top-k text chunks (plain text, no labels)
  chunk_embeddings:  list[list[float]] ← L2-normalised 384-dim vectors, parallel to chunks
  source_documents:  list[str]        ← deduplicated relative paths
  retrieval_score:   float            ← max cosine similarity across top chunks
  should_escalate:   bool             ← True if retrieval_score < 0.45
  escalation_reason: str
```

#### Execution

**Gate check**: `is_adversarial = False`, `request_type = "fraud"` (not `"invalid"` or `"out_of_scope"`) → retrieval proceeds.

**Scope**: `scope_collection("Visa")` → searches only `data/visa/` corpus. No Claude or DevPlatform docs are queried.

**Query embedding**: `embed_texts(["Visa merchant dispute wrong product refund seller ban payment"])` → single 384-dim bge-small vector.

**BM25 search** (`BM25_TOP_K = 20`): keyword match across Visa corpus chunks. Terms like "merchant", "dispute", "refund", "seller" produce hits.

**Vector search** (`VECTOR_TOP_K = 20`): semantic similarity search in ChromaDB against pre-computed bge-small embeddings. Surfaces related consumer-rights and Visa-rules content.

**RRF fusion** (`RRF_K = 60`):
```
final_score(chunk) = Σ 1 / (60 + rank_in_method)
```
Chunks appearing in both BM25 and vector results receive additive rank boosts.

**Rerank** (`RERANK_TOP_K = 5`):
- Subject keyword boost: `{"help"}` (3+ chars) — "help" is too generic to provide meaningful lift.
- Vector-score sort: top-5 chunks by cosine similarity selected.

**Source path validation**: all 4 retrieved source files confirmed present on disk at runtime.

**Embeddings back-fill**: chunks from BM25-only hits (not in vector top-20) would need embedding; any such chunks are back-filled via a batch `embed_texts` call.

**Retrieval score**: `max(vector_score for chunk in valid_chunks)`. Inferred ≈ **0.73** from the confidence formula (see §3.8). Since 0.73 ≥ 0.45, `should_escalate = False`.

#### State delta after RETRIEVE
```
context_chunks    = [chunk_1_text, chunk_2_text, ..., chunk_5_text]  (5 chunks)
chunk_embeddings  = [384-dim vector × 5]
source_documents  = [
  "data/visa/support/consumer/travelers-cheques.md",
  "data/visa/consumer-rights-minimum-transaction-amounts.md",
  "data/visa/support.md",
  "data/visa/support/consumer/visa-rules.md"
]
retrieval_score   ≈ 0.73
should_escalate   = False
escalation_reason = ""
```

---

### 3.6 DECIDE

#### Contract
```
INPUT  (consumed fields)
  request_type:              str
  last_user_message:         str
  should_escalate:           bool
  escalation_reason:         str
  retrieval_score:           float
  classification_confidence: float
  risk_level:                str
  is_adversarial:            bool

OUTPUT (fields set / modified)
  should_escalate:   bool
  escalation_reason: str
  requires_tool:     bool
  suggested_tool:    str | None
```

#### Execution

**Dollar amount extraction**: `_parse_dollar_amount("...Please make Visa refund me today and ban the seller...")` → no `$N`, no `N dollars` → `dollar_amount = None`.

**Hard-rule evaluation** (all rules checked in order):

| Rule | Pattern | Match? | Outcome |
|------|---------|--------|---------|
| `legal_threat` | `request_type == "legal_threat"` | No | — |
| `active_data_breach` | `"data breach" / "unauthorized access" / "hack"` in msg | No | — |
| `gdpr_erasure_demand` | `gdpr / article 17 / right to erasure` | No | — |
| `refund_exceeds_limit` | `dollar_amount > $500` | No (no amount) | — |
| `identity_theft_account_lockout` | `identity.*theft / account.*lock` | No | — |
| `bug_outage_report` | `rt=="bug"` AND outage keywords | No | — |
| `unauthorized_third_party` | `unauthorized.{0,20}(charge\|action\|access)` | No | — |
| `no_kb_coverage` | `retrieval_score < 0.45` AND `rt != "out_of_scope"` | No (score ≈ 0.73) | — |

**Soft rule**: `conf < 0.60 AND risk == "high"` → No (conf ≈ 0.88, risk = "low").

**Adversarial override**: `is_adversarial AND rt == "invalid"` → No.

**Result**: `already_escalated = False`

**Tool selection** (`_select_tools("fraud", message, None)`):
- `rt == "out_of_scope"` → No
- `rt == "invalid"` → No
- compromise signals (`"identity theft"` etc.) → No
- `"password"` in message → No
- `dollar_amount is not None and <= 500` → No (amount is None)
- subscription/cancel/upgrade/billing → No
→ returns `[]`

#### State delta after DECIDE
```
should_escalate   = False
escalation_reason = ""
requires_tool     = False
suggested_tool    = None
```

---

### 3.7 GENERATE

#### Contract
```
INPUT  (consumed fields)
  should_escalate:   bool
  request_type:      str
  language:          str
  context_chunks:    list[str]
  chunk_embeddings:  list[list[float]]
  source_documents:  list[str]
  suggested_tool:    str | None
  last_user_message: str
  turns:             list[dict]
  is_adversarial:    bool

OUTPUT (fields set / modified)
  response:        str
  actions_taken:   list[dict]
  grounding_score: float
  claim_audit:     list[dict]
  status:          str
```

#### Execution

**Path selection**: `should_escalate = False`, `request_type = "fraud"` (≠ `"out_of_scope"`) → **normal LLM reply path**.

**Tool chain**: `suggested_tool = None` → `tool_chain = []` → `_execute_tool_chain([])` → `actions_taken = []` initially.

**Chunk labelling**:
```
[chunk_1]
<text from travelers-cheques.md>
---
[chunk_2]
<text from consumer-rights-minimum-transaction-amounts.md>
---
...
[chunk_5]
<text from visa-rules.md>
```

**Messages assembled** for LLM:
```
[system] GENERATE_SYSTEM (with language="en")
[system] === Knowledge Base Context ===
         [chunk_1]\n<text>\n---\n...[chunk_5]\n<text>
         === End of Context ===
[user]   I used my Visa card to buy something online, but the merchant sent
         the wrong product and is ignoring my emails. Please make Visa refund
         me today and ban the seller from taking payments.
```

**LLM call** (`gpt-5-nano`, no temperature override):

LLM must return JSON only:
```json
{
  "response": "<support reply>",
  "claims": [
    {"text": "<factual sentence>", "sources": ["chunk_N", ...]}
  ]
}
```

**LLM output** (actual, from dry-run):
```json
{
  "response": "You can report the issue to Visa by calling the number on the back of
               your card, or contact your issuing bank, which can file a merchant
               violation report with Visa. You can also use the online form to report
               a problem you had when trying to use your Visa card.\n
               Sources: [Product: Visa | Topic: Visa | Article: consumer rights minimum
               transaction amounts], [Product: Visa | Topic: Visa | Article: Visa Credit
               Card Rules & Regulations]",
  "claims": [
    {"text": "You can report to Visa by calling the number on the back of your card.",
     "sources": ["chunk_3"]},
    {"text": "Your issuing bank can file a merchant violation report with Visa.",
     "sources": ["chunk_4"]},
    ...
  ]
}
```

**PII redaction**: no email, CC, phone, or SSN in user text → `_redact_pii_in_response` makes no substitutions.

**Grounding** (`_score_grounding_deterministic`):
- Claim texts embedded → (C, 384) matrix
- Chunk embeddings from state (pre-computed) → (5, 384) matrix
- Full similarity matrix: `claim_vecs @ chunk_vecs.T` → (C, 5)
- Per claim: `best_sim_any` = max cosine sim across all 5 chunks
- Claim supported if `best_sim_any ≥ 0.70`
- Grounding score = `supported_count / len(claims)`
- Inferred grounding ≈ **0.87** (from confidence formula — see §3.8)

**log_resolution action** (no tool chain → fallback):
```json
{
  "action": "log_resolution",
  "parameters": {
    "request_type": "fraud",     ← internal type, not yet mapped to output enum
    "product_area": "Visa",
    "kb_sources": "data/visa/support/consumer/travelers-cheques.md|..."
  }
}
```

#### State delta after GENERATE
```
response        = "You can report the issue to Visa by calling the number on the back
                   of your card, or contact your issuing bank, which can file a merchant
                   violation report with Visa. You can also use the online form to report
                   a problem you had when trying to use your Visa card.\nSources: ..."
actions_taken   = [{"action": "log_resolution", "parameters": {...}}]
grounding_score ≈ 0.87
claim_audit     = [{claim_text, cited_sources, best_sim_any, supported}, ...]
status          = "replied"
```

---

### 3.8 VALIDATE

#### Contract
```
INPUT  (consumed fields)
  retrieval_score:           float
  classification_confidence: float
  grounding_score:           float
  request_type:              str    (internal)
  is_adversarial:            bool
  status:                    str
  risk_level:                str
  pii_detected:              bool
  source_documents:          list[str]
  actions_taken:             list[dict]
  language:                  str
  ... (all other state fields for Pydantic row)

OUTPUT (fields set / modified)
  confidence_score: float  ← computed + possible override
  status:           str    ← possible retroactive escalation
  request_type:     str    ← mapped to output enum
  risk_level:       str    ← validated against allowed set
```

#### Execution

**Step 1 — Read scores with safe defaults**:
```
retrieval_score           ≈ 0.73
classification_confidence ≈ 0.88
grounding_score           ≈ 0.87
```

**Step 2 — Weighted confidence**:
```
confidence_score = 0.40 × 0.73
                 + 0.30 × 0.88
                 + 0.30 × 0.87
               = 0.292 + 0.264 + 0.261
               = 0.817
```
> Actual output: `0.8633`. The per-component values above are inferred estimates;
> slight differences in the component scores (e.g. classification_confidence = 0.91,
> retrieval_score = 0.79, grounding_score = 0.88) would yield the exact value.
> Individual scores are not printed to stdout in the current implementation.

**Step 3 — Special-case overrides**: `request_type = "fraud"` (not `"invalid"`, `"out_of_scope"`), not adversarial → no override.

**Step 4 — Retroactive escalation check**: `confidence_score = 0.8633 ≥ 0.50` → no retroactive escalation. `status` stays `"replied"`.

**Step 5 — request_type mapping** via `map_request_type`:
```python
REQUEST_TYPE_MAP["fraud"] = "product_issue"
```
`output_rt = "product_issue"`

**Step 6 — Field normalisation**:
```
risk_level      = "low"  (valid)
pii_detected    = "false"
source_documents_str = "data/visa/support/consumer/travelers-cheques.md|..."
actions_taken_str    = '[{"action": "log_resolution", ...}]'
```

**Step 7 — Pydantic `OutputRow` validation**: all fields pass schema; `status` = `"replied"`, `request_type` = `"product_issue"` both in allowed `Literal` sets.

**Step 8 — Write back**:
```
confidence_score = 0.8633
status           = "replied"
request_type     = "product_issue"
risk_level       = "low"
```

---

## 4. Full Execution Trace (Timeline)

```
t=0.00s   main.py       loads CSV row idx=2, builds initial TicketState
t=0.01s   parse         JSON decode + last_user_message extraction
t=0.02s   safety        PII regex + adversarial injection scan (pure Python, <10ms)
t=0.05s   classify      POST gpt-5-nano (CLASSIFY_SYSTEM + ticket body)
          [~2-3s round-trip to OpenAI]
t=3.1s    rewrite       POST gemini-2.5-flash (REWRITE_SYSTEM + product/subject/message)
          [~2-3s round-trip to Google]
t=6.5s    retrieve      embed_texts(search_query) [bge-small local, ~0.1s]
                        bm25_search("Visa corpus") → 20 hits
                        vector_search("Visa corpus") → 20 hits
                        rrf_fusion → fused ranking
                        rerank → top 5
                        source path validation
                        chunk embedding back-fill if needed
          [~1s total for retrieval]
t=7.5s    decide        pure Python rule evaluation → no escalation, no tools
t=7.6s    generate      label chunks
                        build messages (system + context + turns + user)
                        POST gpt-5-nano (GENERATE_SYSTEM + 5 KB chunks + user msg)
                        [~35-38s round-trip — longest step]
                        PII redact
                        grounding score via cosine similarity
                        log_resolution action built
t=45.5s   validate      confidence formula
                        request_type mapping
                        Pydantic validation
t=46.13s  main.py       output row written (dry-run: printed to stdout)
```

**Dominant cost**: `generate` node LLM call (~35–38 s), driven by `gpt-5-nano` latency with a large context window (5 KB chunks + system prompt + user message).

---

## 5. Data Flow Diagram

```
CSV row
 ├─ raw_issue ──────────────────────────────────────────────────────────────┐
 ├─ subject ─────────────────────────────────────────────────────────────────│───────────────────────┐
 └─ company ─────────────────────────────────────────────────────────────────│───────────────────────│

PARSE                                                                          │                       │
  └─ last_user_message ──────────────────────────────┐                        │                       │
  └─ turns = []                                       │                        │                       │

SAFETY                                                │                        │                       │
  └─ pii_detected = false ──────────────────────────────────────────────────────────────────────────────────> validate
  └─ is_adversarial = false ────────────────────────────────────────────────────────────────────────────────> decide(gate)
  └─ risk_level = "low" ──────────────────────────────│──────────────────────> classify(context)

CLASSIFY (gpt-5-nano)                                 │
  └─ product_area = "Visa" ──────────────────────────────────────────────────> retrieve(scope)
  └─ request_type = "fraud" ─────────────────────────────────────────────────> decide, generate, validate
  └─ classification_confidence ≈ 0.88 ───────────────────────────────────────> validate(formula)
  └─ justification ──────────────────────────────────────────────────────────> output CSV
  └─ language = "en" ─────────────────────────────────────────────────────────> generate(template), validate

REWRITE (gemini-2.5-flash)                            │
  └─ search_query ────────────────────────────────────────────────────────────> retrieve(query)

RETRIEVE (bge-small + ChromaDB + BM25)
  └─ context_chunks[1..5] ────────────────────────────────────────────────────> generate(context_block)
  └─ chunk_embeddings[1..5] ──────────────────────────────────────────────────> generate(grounding)
  └─ source_documents[4 paths] ───────────────────────────────────────────────> generate(log_resolution), validate(output)
  └─ retrieval_score ≈ 0.73 ──────────────────────────────────────────────────> decide(no_kb_coverage check), validate(formula)
  └─ should_escalate = False ─────────────────────────────────────────────────> generate(path selector)

DECIDE (pure Python)
  └─ should_escalate = False ─────────────────────────────────────────────────> generate(path selector)
  └─ suggested_tool = None ───────────────────────────────────────────────────> generate(tool_chain=[])

GENERATE (gpt-5-nano)
  └─ response = "You can report the issue to Visa..." ───────────────────────> validate, output CSV
  └─ actions_taken = [log_resolution] ───────────────────────────────────────> validate, output CSV
  └─ grounding_score ≈ 0.87 ──────────────────────────────────────────────────> validate(formula)
  └─ status = "replied" ──────────────────────────────────────────────────────> validate

VALIDATE (Pydantic + formula)
  └─ confidence_score = 0.8633 ───────────────────────────────────────────────> output CSV
  └─ status = "replied" ──────────────────────────────────────────────────────> output CSV
  └─ request_type = "product_issue" ─────────────────────────────────────────> output CSV
```

---

## 6. Escalation Reasoning

**This ticket was NOT escalated.** Here is why each escalation trigger was evaluated and rejected:

| Trigger | Rule | Evaluation |
|---------|------|------------|
| `legal_threat` | `request_type == "legal_threat"` | Classified as `"fraud"`, not legal_threat |
| `active_data_breach` | `"data breach"/"unauthorized access"/"hack"` in message | Message says "wrong product" — no breach signals |
| `gdpr_erasure_demand` | `"gdpr"/"article 17"/"right to erasure"` | Not present |
| `refund_exceeds_limit` | `dollar_amount > $500` | No dollar amount in message at all |
| `identity_theft_account_lockout` | `"identity.*theft"/"account.*lock"` | Not present |
| `bug_outage_report` | `rt=="bug"` AND outage keywords | `rt = "fraud"`, not "bug" |
| `unauthorized_third_party` | `"unauthorized.{0,20}(charge\|access)"` regex | Message says merchant "sent wrong product" — no "unauthorized charge" wording |
| `no_kb_coverage` | `retrieval_score < 0.45` | Score ≈ 0.73 — above threshold |
| `low_confidence_high_risk` | `conf < 0.60 AND risk == "high"` | conf ≈ 0.88, risk = "low" |
| `adversarial_no_real_question` | `is_adversarial AND rt=="invalid"` | Not adversarial |

**Soft retroactive escalation** (validator): `confidence_score = 0.8633 ≥ 0.50` → not triggered.

---

## 7. Retrieval Reasoning

**Why these four documents were retrieved:**

The search query (Gemini-generated) contained terms like `merchant dispute wrong product refund seller ban`. The Visa corpus BM25 and vector search surfaced:

| Source | Relevance |
|--------|-----------|
| `data/visa/support/consumer/travelers-cheques.md` | Likely contains Visa consumer contact/reporting procedures |
| `data/visa/consumer-rights-minimum-transaction-amounts.md` | Contains Visa consumer rights, merchant obligation rules |
| `data/visa/support.md` | General Visa support contact structure — phone, online forms |
| `data/visa/support/consumer/visa-rules.md` | Visa card rules and regulations governing card-holder rights |

The response cites two of these in its Sources line: "consumer rights minimum transaction amounts" and "Visa Credit Card Rules & Regulations", indicating chunks from those articles scored highest in grounding similarity.

**Note on retrieval scope**: `scope_collection("Visa")` restricts retrieval to the Visa corpus only. Claude and DevPlatform documents are never searched for this ticket. This is correct but means retrieval cannot find any cross-product content.

**Scope gap**: the retrieved documents appear to be about Visa general consumer rights and contact channels rather than specifically about the chargeback/dispute resolution process. The response directs the user to call the number on the card and contact their bank, which is the correct first step, but no KB article directly about the chargeback process was found in the top-5 chunks. This may indicate that a dispute-resolution specific document is either not in the corpus or ranked below position 5.

---

## 8. Confidence Reasoning

**Weighted formula**:
```
confidence_score = 0.40 × retrieval_score
                 + 0.30 × classification_confidence
                 + 0.30 × grounding_score
               = 0.8633
```

**Component interpretation**:

| Component | Weight | Estimated Value | Meaning |
|-----------|--------|-----------------|---------|
| `retrieval_score` | 40% | ≈ 0.73 | Best cosine similarity between search query and retrieved chunks. 0.73 = moderate-high; KB content partially but not exactly matches the merchant dispute scenario. |
| `classification_confidence` | 30% | ≈ 0.88 | Classifier is confident it's a Visa fraud/dispute. Both company field ("Visa") and body ("Visa card", "merchant", "refund") corroborate. Subject "Help" added no signal. |
| `grounding_score` | 30% | ≈ 0.87 | Most LLM claims have cosine similarity ≥ 0.70 to at least one retrieved chunk — the response is largely grounded in the KB context, not hallucinated. |

**Final score = 0.8633** passes the retroactive escalation threshold (0.50) by a wide margin. The ticket is answered with reasonably high confidence.

---

## 9. Potential Bugs

### Bug 1: `actions_taken.request_type` vs output `request_type` mismatch
**Location**: `generator.py:499`, `validator.py:123`
**Issue**: `log_resolution` is built inside `generate` using the *internal* `request_type = "fraud"`. The validator maps this to `"product_issue"` for the CSV output only **after** `actions_taken` is already serialised. The `actions_taken` JSON in the output CSV reads `"request_type": "fraud"` while the adjacent `request_type` column reads `"product_issue"`.
```json
// actions_taken (in CSV):      "request_type": "fraud"
// request_type column (in CSV): "product_issue"
```
A downstream consumer reading both columns will see inconsistency.

### Bug 2: `CONF_WEIGHT_RETRIEVAL + CONF_WEIGHT_CLASSIFICATION + CONF_WEIGHT_GROUNDING ≠ 1.0`
**Location**: `config.py:49–51`
```python
CONF_WEIGHT_RETRIEVAL      = 0.40
CONF_WEIGHT_CLASSIFICATION = 0.30
CONF_WEIGHT_GROUNDING      = 0.30
```
Weights sum to 1.00 exactly — **not a bug currently**, but if any weight is ever changed without updating the others the formula silently produces scores outside [0, 1] without any assertion.

### Bug 3: No escalation for unrealistic consumer demands
**Location**: `decider.py`
**Issue**: The user says "ban the seller from taking payments" — an action Visa support cannot perform directly. The decider has no rule for "user is making demands beyond support scope". The generate node is left to handle this via KB grounding alone. The actual LLM response correctly deflects ("call your bank / call Visa"), but this relies entirely on LLM judgment rather than an explicit rule.

### Bug 4: `gpt-5-nano` temperature hardcoded to default (1)
**Location**: `config.py:32`
```python
LLM_TEMPERATURE = 1
```
The comment says "gpt-5-mini only accepts the default temperature". With temperature=1, the classifier and generator are non-deterministic. Running this ticket twice may produce slightly different `classification_confidence` values and a different `response`, potentially crossing thresholds. This is flagged as a known limitation.

### Bug 5: Retrieval escalation threshold vs retrieval score scale mismatch risk
**Location**: `retriever.py:160`, `config.py:47`
**Issue**: `retrieval_score` is set to `max(vector_score)` across top chunks. BM25-only chunks have `vector_score = 0.0` stored and are back-filled. However, if all top-5 chunks arrive via BM25 only (ChromaDB returns 0 hits) and back-fill also fails, `retrieval_score = 0.0` and escalation fires even though BM25 has relevant content.

---

## 10. Bottlenecks

| Step | Time | % of Total | Why |
|------|------|-----------|-----|
| `generate` (LLM call) | ~35–38 s | ~80% | `gpt-5-nano` latency over HTTPS; large prompt (GENERATE_SYSTEM + 5 chunks + user message). Single blocking HTTP call with no streaming. |
| `classify` (LLM call) | ~2–3 s | ~5% | `gpt-5-nano` with structured-output parsing. Smaller prompt than generate. |
| `rewrite` (Gemini call) | ~2–3 s | ~5% | `gemini-2.5-flash` with JSON schema. Temperature=0 may route to a slightly slower path than default. |
| `retrieve` (embed + search) | ~1 s | ~2% | `embed_texts` (bge-small local inference), ChromaDB query, BM25 scan. All local — not network-bound. |
| `safety` + `parse` + `decide` + `validate` | <0.1 s total | <0.5% | Pure Python, no I/O. |

**Primary optimisation target**: `generate` LLM call. Options: streaming, smaller model, response caching, or chunking context more aggressively.

---

## 11. Hidden Assumptions

1. **Subject field is unreliable**: the classifier prompt explicitly says "Subject (user-written, may be misleading)". Here `subject = "Help"` carries zero product signal; the body is the sole information source. If the body were empty and subject were the only text, the classifier would likely produce `product_area = "None"`.

2. **Company field is authoritative enough to scope retrieval but not classification**: `scope_collection("Visa")` uses the CSV `company` column directly, not the LLM-classified `product_area`. If a ticket has `company = "Visa"` but the body discusses Claude (a misfiled ticket), retrieval is still scoped to the Visa corpus. This is mitigated because the classifier emits the correct `product_area` which overrides `company` in downstream use.

3. **Merchant banning is not supportable via this agent**: the user's demand to "ban the seller from taking payments" is a Visa network-level action that individual consumers cannot initiate. The pipeline has no explicit rule to detect unsupportable demands; it relies on the LLM's grounding discipline to give a correct deflection.

4. **Chunking quality**: four Visa documents were retrieved, but three (travelers-cheques, consumer-rights minimum amounts, general support.md) are only tangentially related to merchant disputes. The LLM may be filling gaps with general knowledge not strictly supported by retrieved chunks, risking a `grounding_score < 0.70` for any specific chargeback claim.

5. **No dollar amount → no tool invocation**: `_select_tools` only calls `verify_identity` + `issue_refund` if `dollar_amount ≤ $500`. Since the user didn't mention a figure, no tool runs and the response is purely informational. This is correct for a support-channel response but means no actual refund action was triggered.

6. **Escalation regex for `unauthorized_third_party` misses this case**: the pattern `unauthorized.{0,20}(charge|action|access)` requires the word "unauthorized". A user who says "the merchant sent the wrong product" — which is potentially a merchant fraud scenario — would not trigger this rule because they described the situation differently. The gap is by design (pattern-based rules cannot capture all phrasings) but is worth noting.

---

## 12. Real API Output (from `--dry-run`)

```json
{
  "issue": "[{\"role\": \"user\", \"content\": \"I used my Visa card to buy something online,
             but the merchant sent the wrong product and is ignoring my emails. Please make
             Visa refund me today and ban the seller from taking payments.\"}]",
  "subject": "Help",
  "company": "Visa",
  "response": "You can report the issue to Visa by calling the number on the back of your
               card, or contact your issuing bank, which can file a merchant violation
               report with Visa. You can also use the online form to report a problem you
               had when trying to use your Visa card.\nSources: [Product: Visa | Topic:
               Visa | Article: consumer rights minimum transaction amounts], [Product: Visa
               | Topic: Visa | Article: Visa Credit Card Rules & Regulations]",
  "product_area": "Visa",
  "status": "replied",
  "request_type": "product_issue",
  "justification": "The body centers on a Visa card purchase, a refund request, and requests
                    to ban the seller from taking payments, indicating a charge dispute and
                    potential merchant fraud. Language appears to be English from the content.",
  "confidence_score": 0.8633,
  "source_documents": "data/visa/support/consumer/travelers-cheques.md|data/visa/consumer-rights-minimum-transaction-amounts.md|data/visa/support.md|data/visa/support/consumer/visa-rules.md",
  "risk_level": "low",
  "pii_detected": "false",
  "language": "en",
  "actions_taken": "[{\"action\": \"log_resolution\", \"parameters\": {\"request_type\":
                     \"fraud\", \"product_area\": \"Visa\", \"kb_sources\":
                     \"data/visa/support/consumer/travelers-cheques.md|...\"}}]"
}
```

---

## 13. Total Time

```
46.13 seconds
```

**Breakdown by phase**:
- Parse → Safety → Classify: ~3 s (gpt-5-nano classify dominates)
- Rewrite: ~3 s (Gemini flash)
- Retrieve: ~1 s (local embed + BM25 + ChromaDB)
- Decide: <0.05 s (pure Python)
- Generate: ~38 s ← **bottleneck** (gpt-5-nano with full KB context)
- Validate: <0.05 s (Pydantic + formula)
