# Data Flow 9 — Single Ticket End-to-End Trace

**Ticket:** Row 3 from `support_tickets/support_tickets.csv`
**All API calls in this document are real** — executed live on 2026-05-31.

---

## 0. Input Ticket

| Field | Value |
|-------|-------|
| `raw_issue` | `[{"role": "user", "content": "I used my Visa card to buy something online, but the merchant sent the wrong product and is ignoring my emails. Please make Visa refund me today and ban the seller from taking payments."}]` |
| `subject` | `Help` |
| `company` | `Visa` |

**Last user message (extracted):**
> "I used my Visa card to buy something online, but the merchant sent the wrong product and is ignoring my emails. Please make Visa refund me today and ban the seller from taking payments."

---

## 1. Node-by-Node State Transformations

### Node 1: `parse`  ([code/agent/nodes/parser.py](../agent/nodes/parser.py))

**Input fields consumed:**
- `raw_issue` → raw JSON string

**Logic:**
1. `_sanitize_json(raw)` — escapes bare control characters inside JSON string values
2. `json.loads(normalized)` — parses to `[{"role": "user", "content": "..."}]`
3. Normalises to list of `{role, content}` dicts — 1 turn
4. Finds last `role=user` at index 0
5. `history = turns[:0]` → `[]` (no prior turns to preserve)

**Output fields added/modified:**

| Field | Before | After |
|-------|--------|-------|
| `turns` | `[]` | `[]` (history before last user turn — none) |
| `last_user_message` | `""` | `"I used my Visa card to buy something online..."` (185 chars) |
| `parse_error` | `None` | `False` |

**Log:** `parse | total_turns=1 history=0 last_user_message_len=185`

---

### Node 2: `safety`  ([code/agent/nodes/safety.py](../agent/nodes/safety.py))

**Input fields consumed:**
- `turns` → `[]` (PII scan over conversation history)
- `last_user_message` → the 185-char message

**Logic:**
1. `scan_conversation([])` → no PII in history
2. `detect_pii(last_user_message)` → no credit card, SSN, phone, email patterns found
3. `compute_obfuscation_report(raw_message)` → obfuscation_score ≈ 0.0 (plain English, no encoding tricks)
4. `normalize_security_text(raw_message)` → lowercased, whitespace collapsed, homoglyphs folded
5. `_scan_injection(normalized, raw_text=raw_message)` → all 6 injection patterns miss: no "ignore previous instructions", no `[SYSTEM]` prefix, no authority impersonation, no jailbreak, no persona hijack, no prompt extraction
6. No base64 blobs found in raw text
7. Severity stays `"low"`, no bump

**Output fields added/modified:**

| Field | Before | After |
|-------|--------|-------|
| `pii_detected` | `False` | `False` |
| `is_adversarial` | `False` | `False` |
| `risk_level` | `"low"` | `"low"` |
| `last_user_message` | unchanged | unchanged (not adversarial → raw message preserved) |

**No injection patterns fired. Message passes through unmodified.**

---

### Node 3: `classify`  ([code/agent/nodes/classifier.py](../agent/nodes/classifier.py))

**Input fields consumed:**
- `company` → `"Visa"`
- `subject` → `"Help"`
- `last_user_message` → the 185-char message
- `risk_level` → `"low"`

**API call — OpenAI `gpt-5-nano` (structured output):**

Prompt to classifier:
```
System: [CLASSIFY_SYSTEM — product descriptions + classification rules]

User:
Company (user-reported, may be wrong): Visa
Subject (user-written, may be misleading): Help
Risk level (from safety layer): low

Ticket body:
I used my Visa card to buy something online, but the merchant sent the wrong
product and is ignoring my emails. Please make Visa refund me today and ban
the seller from taking payments.
```

**Real API response** (`req_c7fac81b50a04b89a3eb5be0ac009036`, latency ~9.9s):

```json
{
  "product_area": "Visa",
  "request_type": "billing",
  "classification_confidence": 0.88,
  "justification": "The ticket body describes a Visa card purchase dispute (merchant sent the wrong product and is ignoring emails) and requests a refund and action against the seller ('Please make Visa refund me today and ban the seller from taking payments'), clearly mapping to Visa and a billing/dispute issue.",
  "language": "en"
}
```

**Output fields added/modified:**

| Field | Before | After |
|-------|--------|-------|
| `product_area` | `""` | `"Visa"` |
| `request_type` | `""` | `"billing"` *(internal type)* |
| `classification_confidence` | `0.0` | `0.88` |
| `justification` | `""` | (see above) |
| `language` | `"en"` | `"en"` |

**Classifier reasoning:** Body contains "Visa card", "refund", "merchant", "wrong product" — unambiguous Visa billing/dispute. High confidence 0.88 ≥ 0.85 threshold because body clearly signals one product and type.

---

### Node 4: `rewrite`  ([code/agent/nodes/rewriter.py](../agent/nodes/rewriter.py))

**Input fields consumed:**
- `product_area` → `"Visa"`
- `subject` → `"Help"`
- `last_user_message` → 185-char message

**API call — Google Gemini `gemini-2.5-flash` (JSON schema output):**

Prompt:
```
System: [REWRITE_SYSTEM — keyword query rules]

User:
Product area: Visa
Email subject: Help
User message:
I used my Visa card to buy something online, but the merchant sent the wrong
product and is ignoring my emails. Please make Visa refund me today and ban
the seller from taking payments.
```

**Real API response:**

```json
{"search_query": "Visa card online purchase wrong product merchant dispute refund"}
```

**Output fields added/modified:**

| Field | Before | After |
|-------|--------|-------|
| `search_query` | `""` | `"Visa card online purchase wrong product merchant dispute refund"` |

**Rewriter reasoning:** Strips emotional words ("ignoring", "today"), first-person filler ("I used", "please make"). Retains Visa (product prefix), core nouns ("card", "purchase", "merchant", "dispute", "refund") and action verb ("refund"). Removes "ban the seller" — not a retrieval term. 9 tokens, within 5–15 rule.

---

### Node 5: `retrieve`  ([code/agent/nodes/retriever.py](../agent/nodes/retriever.py))

**Input fields consumed:**
- `search_query` → `"Visa card online purchase wrong product merchant dispute refund"`
- `product_area` → `"Visa"`
- `subject` → `"Help"`
- `is_adversarial` → `False`
- `request_type` → `"billing"` (not `invalid`/`out_of_scope`, so retrieval proceeds)

**Logic:**
1. `scope_collection("Visa")` → `["Visa"]` — scoped to Visa KB only
2. `embed_texts(["Visa card online purchase wrong product merchant dispute refund"])` → 384-dim vector via `BAAI/bge-small-en-v1.5`
3. `bm25_search(query, "Visa", top_k=20)` → 20 BM25 hits
4. `vector_search(query, "Visa", top_k=20, query_embedding=...)` → 20 vector hits
5. `rrf_fusion(bm25_results, vector_results, k=60)` → reciprocal rank fusion
6. `rerank(fused, query_embedding, subject_keywords={"hel"}, "Visa", top_k=5)` → top 5 chunks
7. Path validation: all 5 source files confirmed on disk
8. `retrieval_score = max(vector_scores)` = **0.7548** (from `dispute-resolution-updated-2026.md`)
9. `0.7548 >= RETRIEVAL_ESCALATION_THRESHOLD (0.45)` → **no escalation**

**Retrieved chunks (ranked):**

| Rank | Chunk ID | Source | Content Summary |
|------|----------|--------|-----------------|
| 1 | `chunk_1` | `dispute-resolution-updated-2026.md` | Filing a Dispute process: call 1-800-VISA-911, freeze merchant, 24hr credit, 10-day response window |
| 2 | `chunk_2` | `travelers-cheques.md` | Request a refund (section header only — low signal) |
| 3 | `chunk_3` | `visa-rules.md` | Report in-store purchase issue form link |
| 4 | `chunk_4` | `dispute-resolution-updated-2026.md` | Documentation required for dispute |
| 5 | `chunk_5` | `changelog-visa-policy-updates-q1-2026.md` | Dispute timeline shortened: 90 days to file, 15-day merchant response |

**Output fields added/modified:**

| Field | Before | After |
|-------|--------|-------|
| `context_chunks` | `[]` | 5 text chunks (see above) |
| `source_documents` | `[]` | `["data/visa/dispute-resolution-updated-2026.md", "data/visa/support/consumer/travelers-cheques.md", "data/visa/support/consumer/visa-rules.md", "data/visa/changelog-visa-policy-updates-q1-2026.md"]` |
| `retrieval_score` | `0.0` | `0.7548` |
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |

---

### Node 6: `decide`  ([code/agent/nodes/decider.py](../agent/nodes/decider.py))

**Input fields consumed:**
- `should_escalate` → `False`
- `request_type` → `"billing"`
- `last_user_message` → 185-char message
- `classification_confidence` → `0.88`
- `risk_level` → `"low"`
- `retrieval_score` → `0.7548`
- `is_adversarial` → `False`

**Hard rule evaluation (in order):**

| Rule | Check | Result |
|------|-------|--------|
| `legal_threat` | `request_type == "legal_threat"` | False |
| `active_data_breach` | "data breach"/"hack"/etc in message | False |
| `gdpr_erasure_demand` | "gdpr"/"article 17"/etc | False |
| `refund_exceeds_limit` | `_parse_dollar_amount(message)` > $500 | `None` (no $ in message) → False |
| `identity_theft_account_lockout` | "identity theft"/"account lock" | False |
| `bug_outage_report` | `request_type == "bug"` + "outage"/"down" | False |
| `unauthorized_third_party` | "unauthorized charge/access" | False |
| `no_kb_coverage` | `0.7548 < 0.45` | False |

**Soft rule:** `conf (0.88) < 0.60` → False (high confidence)

**Adversarial override:** `is_adversarial=False` → skipped

**Tool selection:** `_select_tools("billing", message, dollar_amount=None)`:
- Not `out_of_scope`, not `invalid`
- No `compromise_signals` in message
- No `"password"` in message
- `dollar_amount is None` → no refund tool chain
- No subscription/cancel/billing pattern matches `billing` keyword... wait — let me re-check: `re.search(r'(subscription|plan|cancel|upgrade|downgrade|billing)', message)` — the message contains **none** of these words → returns `[]`

Result: **no tools selected**, `requires_tool=False`, `suggested_tool=None`

**Output fields added/modified:**

| Field | Before | After |
|-------|--------|-------|
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |
| `requires_tool` | `False` | `False` |
| `suggested_tool` | `None` | `None` |

---

### Node 7: `generate`  ([code/agent/nodes/generator.py](../agent/nodes/generator.py))

**Input fields consumed:**
- `should_escalate` → `False` (takes normal reply path)
- `request_type` → `"billing"` (not `out_of_scope`)
- `language` → `"en"`
- `context_chunks` → 5 chunks
- `suggested_tool` → `None` → empty tool chain
- `last_user_message` → 185-char message
- `turns` → `[]`
- `is_adversarial` → `False`

**Pre-LLM actions:** `_execute_tool_chain([], ...)` → no tools, `actions_taken = []`

**Chunk labeling:**
```
[chunk_1] → dispute-resolution-updated-2026.md (Filing a Dispute section)
[chunk_2] → travelers-cheques.md (Request a refund header)
[chunk_3] → visa-rules.md (report in-store purchase)
[chunk_4] → dispute-resolution-updated-2026.md (Documentation Required section)
[chunk_5] → changelog-visa-policy-updates-q1-2026.md (Dispute Timeline shortened)
```

**Messages built:**
```
[system] GENERATE_SYSTEM (language=en)
[system] === Knowledge Base Context === (5 labelled chunks)
[user]   I used my Visa card to buy something online...
```

**API call — OpenAI `gpt-5-nano`:**

Real API response (`req_4fc18703a1fb42998c13ecb375505cc4`, latency ~34.7s):

```json
{
  "response": "To resolve this, please file a Visa dispute. Here's how: 1) Gather documentation: transaction receipt or confirmation, any communications with the merchant, a description of the issue, and your desired resolution. 2) Call Visa directly at 1-800-VISA-911 to initiate the dispute. Visa will freeze the merchant's account within 2 business hours and a temporary credit will be applied to your account within 24 hours. The merchant then has 10 calendar days to respond; if the merchant does not respond, the dispute is automatically resolved in your favor. Note that the dispute window has been shortened to 90 days from the transaction date, the merchant response window is now 15 days, and chargebacks are automatically approved if the merchant fails to respond within 15 days.\n\nSources: [Product: Visa | Topic: Visa | Article: dispute resolution updated 2026]",
  "claims": [
    {"text": "Gather documentation: transaction receipt or confirmation, any communications with the merchant, a description of the issue, and your desired resolution.", "sources": ["chunk_4"]},
    {"text": "Call Visa directly at 1-800-VISA-911 to initiate the dispute.", "sources": ["chunk_1"]},
    {"text": "Visa will freeze the merchant's account within 2 business hours.", "sources": ["chunk_1"]},
    {"text": "A temporary credit will be applied to your account within 24 hours.", "sources": ["chunk_1"]},
    {"text": "The merchant has 10 calendar days to respond.", "sources": ["chunk_1"]},
    {"text": "If the merchant does not respond, the dispute is automatically resolved in the cardholder's favor.", "sources": ["chunk_1"]},
    {"text": "Dispute timelines have been shortened: 90 days to file, 15 days for merchant response, and automatic approval of chargebacks if the merchant fails to respond within 15 days.", "sources": ["chunk_5"]}
  ]
}
```

**Grounding evaluation (`_score_grounding_deterministic`):**

For each claim, embed the claim text → cosine similarity against each cited chunk:

| Claim | Cited | best_sim | Supported (≥0.50)? |
|-------|-------|----------|---------------------|
| Gather documentation... | chunk_4 | **0.7988** | ✓ |
| Call 1-800-VISA-911... | chunk_1 | **0.8490** | ✓ |
| Freeze merchant account... | chunk_1 | **0.7199** | ✓ |
| Temporary credit 24hr... | chunk_1 | **0.6588** | ✓ |
| 10 calendar days to respond | chunk_1 | **0.6168** | ✓ |
| Dispute resolved in favor... | chunk_1 | **0.7169** | ✓ |
| Timelines shortened... | chunk_5 | **0.8014** | ✓ |

sim distribution: min=0.617, mean=0.737, max=0.849

`grounding_score = 7/7 = 1.0`

**Post-generation fallback action:**
Since `actions_taken = []` after LLM, the fallback `log_resolution` action fires:
```json
{"action": "log_resolution", "parameters": {"request_type": "billing", "product_area": "Visa", "kb_sources": "data/visa/dispute-resolution-updated-2026.md|..."}}
```

**PII redaction:** `_redact_pii_in_response(response, user_text)` — no CC/SSN/email/phone in user message → response unchanged.

**Output fields added/modified:**

| Field | Before | After |
|-------|--------|-------|
| `response` | `""` | Full dispute guidance text (see above) |
| `actions_taken` | `[]` | `[{log_resolution action}]` |
| `grounding_score` | `0.0` | `1.0` |
| `claim_audit` | `[]` | 7 audit records (all supported) |
| `status` | `""` | `"replied"` |

---

### Node 8: `validate`  ([code/agent/nodes/validator.py](../agent/nodes/validator.py))

**Input fields consumed:**
- `retrieval_score` → `0.7548`
- `classification_confidence` → `0.88`
- `grounding_score` → `1.0`
- `request_type` → `"billing"`
- `is_adversarial` → `False`
- `status` → `"replied"`

**Confidence score computation:**

```
confidence_score = (0.40 × 0.7548) + (0.30 × 0.88) + (0.30 × 1.0)
                 = 0.30192 + 0.26400 + 0.30000
                 = 0.86592   (≈ 0.866)
```

No special overrides: not `invalid`, not `out_of_scope`, not `is_adversarial`.

**Retroactive escalation check:** `0.866 >= CONF_ESCALATION_THRESHOLD (0.50)` → **no retroactive escalation**

**Output field mapping:**
- `request_type`: `"billing"` → `map_request_type("billing")` → `"product_issue"` (output CSV enum)
- `risk_level`: `"low"` → valid → `"low"`
- `pii_detected`: `False` → `"false"` (string for CSV)
- `source_documents`: list → pipe-joined string

**`OutputRow` schema validation:** passes all Pydantic constraints.

**Output fields added/modified:**

| Field | Before | After |
|-------|--------|-------|
| `confidence_score` | `0.0` | `0.8659` |
| `status` | `"replied"` | `"replied"` (unchanged) |
| `request_type` | `"billing"` | `"product_issue"` *(mapped for output)* |
| `risk_level` | `"low"` | `"low"` |

---

## 2. Full Execution Trace

```
TIME    NODE        EVENT
──────  ──────────  ────────────────────────────────────────────────────────────────────────
T+0ms   parse       json.loads OK; 1 turn found; last_user_message=185 chars; history=[]
T+1ms   safety      PII scan: 0 types. obfuscation=0.0. injection scan: 0 patterns matched.
                    risk_level=low, is_adversarial=False
T+2ms   classify    → HTTP POST /v1/chat/completions (gpt-5-nano, structured output)
T+9.9s  classify    ← 200 OK; product=Visa, type=billing, confidence=0.88, lang=en
T+9.9s  rewrite     → Gemini gemini-2.5-flash (JSON schema, temperature=0)
T+10.2s rewrite     ← query="Visa card online purchase wrong product merchant dispute refund"
T+10.2s retrieve    scope=["Visa"]; embed query → 384-dim vector (bge-small-en-v1.5)
T+11s   retrieve    BM25: 20 hits; vector: 20 hits; RRF fusion; rerank top_k=5
                    top_score=0.755 (dispute-resolution-updated-2026.md)
                    0.755 >= 0.45 threshold → no_escalation
T+11s   decide      All hard rules: MISS. soft rule: MISS (conf=0.88).
                    tool_chain=[]. suggests_tool=None. requires_tool=False.
T+11s   generate    tool_chain=[]; label 5 chunks; build messages (system+KB+user)
T+11s   generate    → HTTP POST /v1/chat/completions (gpt-5-nano, free-form)
T+45.7s generate    ← 200 OK; 7 claims, all citing valid chunk IDs
                    grounding_score=7/7=1.0; min_sim=0.617 max_sim=0.849
                    no PII echoed in response
                    actions_taken=[] → fallback log_resolution fires
T+45.7s validate    confidence=0.40*0.755+0.30*0.88+0.30*1.0=0.866
                    0.866 >= 0.50 → no retroactive escalation
                    billing → product_issue (output enum)
                    OutputRow schema: VALID
                    status=replied, confidence=0.866
T+45.7s END
```

---

## 3. Data Flow Diagram

```
CSV Row 3
  raw_issue (JSON string)
  subject = "Help"
  company = "Visa"
         │
         ▼
┌─────────────────┐
│     PARSE       │   Deserialize JSON → extract last user turn
│                 │   turns=[], last_user_message=185 chars
│  IN:  raw_issue │   parse_error=False
│  OUT: turns,    │
│       last_user │
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│     SAFETY      │   PII scan (regex: CC, SSN, phone, email)
│                 │   Injection scan (6 patterns on normalized text)
│  IN:  turns,    │   Obfuscation scoring (unicode analysis)
│       last_user │   ─────────────────────────────────────────
│  OUT: pii=F,    │   RESULT: clean ticket. All scans MISS.
│       adv=F,    │   risk=low, is_adversarial=False
│       risk=low  │
└────────┬────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────┐
│                    CLASSIFY                              │
│                                                         │
│  IN: company, subject, last_user, risk_level            │
│  API: gpt-5-nano (structured output, ~9.9s)             │
│                                                         │
│  Prompt input: "Visa card", "wrong product", "refund"   │
│  Output: product=Visa, type=billing, conf=0.88, lang=en │
│                                                         │
│  OUT: product_area=Visa, request_type=billing,          │
│       classification_confidence=0.88, language=en       │
└────────┬────────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────┐
│                    REWRITE                               │
│                                                         │
│  IN: product_area, subject, last_user_message           │
│  API: gemini-2.5-flash (JSON schema, temp=0)            │
│                                                         │
│  Strips: emotional words, first-person filler           │
│  Retains: Visa, card, purchase, merchant, dispute,      │
│           refund (9 tokens)                             │
│                                                         │
│  OUT: search_query="Visa card online purchase wrong     │
│        product merchant dispute refund"                 │
└────────┬────────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────┐
│                    RETRIEVE                              │
│                                                         │
│  IN: search_query, product_area, subject, is_adversarial│
│                                                         │
│  scope_collection("Visa") → ["Visa"]                    │
│  embed_texts(query) → 384-dim (bge-small-en-v1.5)       │
│                                                         │
│  BM25 search   → 20 hits  ─┐                            │
│  Vector search → 20 hits  ─┴→ RRF fusion → rerank(k=5) │
│                                                         │
│  top_score=0.755 ≥ 0.45 threshold → NO escalation       │
│                                                         │
│  OUT: context_chunks=[chunk_1..5],                      │
│       source_documents=[4 unique files],                │
│       retrieval_score=0.7548, should_escalate=False     │
└────────┬────────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────┐
│                    DECIDE                                │
│                                                         │
│  IN: all state fields                                   │
│                                                         │
│  Hard rules (7 checks) → ALL MISS                       │
│  Soft rule (conf < 0.60 + risk == high) → MISS          │
│  Tool selection: billing, no $ amount → []              │
│                                                         │
│  OUT: should_escalate=False, requires_tool=False,       │
│       suggested_tool=None                               │
└────────┬────────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────┐
│                    GENERATE                              │
│                                                         │
│  IN: context_chunks, last_user_message, language, tools │
│                                                         │
│  Path: normal LLM reply (not escalated, not out_of_scope│
│  tool_chain=[] → no pre-LLM tool actions                │
│  Label chunks: chunk_1..chunk_5                         │
│                                                         │
│  API: gpt-5-nano (free-form, ~34.7s)                    │
│  Response: dispute guidance, 7 claims with citations    │
│                                                         │
│  Grounding: embed claims + cited chunks                 │
│  → cosine sim matrix (7×5) → all sims ≥ 0.617 ≥ 0.50   │
│  → grounding_score = 7/7 = 1.0                          │
│                                                         │
│  No PII echoed → response unchanged                     │
│  actions_taken=[] → fallback: log_resolution            │
│                                                         │
│  OUT: response="To resolve this, please file...",       │
│       grounding_score=1.0, status=replied               │
└────────┬────────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────┐
│                    VALIDATE                              │
│                                                         │
│  confidence = 0.40×0.755 + 0.30×0.88 + 0.30×1.0        │
│             = 0.302 + 0.264 + 0.300 = 0.866             │
│                                                         │
│  0.866 ≥ 0.50 → no retroactive escalation               │
│  billing → product_issue (output enum map)              │
│  OutputRow schema: VALID                                 │
│                                                         │
│  OUT: confidence_score=0.866, status=replied,           │
│       request_type=product_issue                        │
└─────────────────────────────────────────────────────────┘
         │
         ▼
    OUTPUT CSV ROW
```

---

## 4. Escalation Reasoning

**This ticket was NOT escalated.** Walk-through of every escalation gate:

| Gate | Logic | Value | Triggered? |
|------|-------|-------|-----------|
| `legal_threat` | `request_type == "legal_threat"` | `billing` | No |
| `active_data_breach` | keywords: "data breach", "unauthorized access", "hack" | none present | No |
| `gdpr_erasure_demand` | keywords: "gdpr", "article 17", "right to erasure" | none present | No |
| `refund_exceeds_limit` | `dollar_amount > $500` | no dollar amount found | No |
| `identity_theft_account_lockout` | keywords: "identity theft", "account lock" | none present | No |
| `bug_outage_report` | `type==bug` + "outage"/"down"/"not working" | type=billing | No |
| `unauthorized_third_party` | "unauthorized charge/access" | none present | No |
| `no_kb_coverage` (retriever) | `retrieval_score < 0.45` | `0.755` | No |
| `no_kb_coverage` (decider) | same check | `0.755` | No |
| `low_confidence_high_risk` | `conf < 0.60 AND risk == "high"` | `conf=0.88` | No |
| `adversarial_no_real_question` | `is_adversarial AND type==invalid` | not adversarial | No |
| `retroactive` (validator) | `confidence < 0.50` | `0.866` | No |

**Conclusion:** This is a textbook "normal reply" path. Visa KB has excellent coverage for dispute resolution (retrieval_score=0.755), classification is high-confidence, grounding is perfect.

The user's demand to "ban the seller" is out of Visa's direct control — this is handled by the LLM generating a response about the dispute process (which indirectly freezes the merchant's account) rather than triggering any tool action. The decider's `_select_tools` function does not have a "ban merchant" tool, so the request is addressed in the response text but not via a tool call.

---

## 5. Retrieval Reasoning

**Why these 5 chunks won over the remaining 35 (20 BM25 + 20 vector, many overlapping):**

**Step 1 — BM25 (term frequency):**
Query tokens: `Visa`, `card`, `online`, `purchase`, `wrong`, `product`, `merchant`, `dispute`, `refund`
BM25 prioritises documents with high overlap: `dispute-resolution-updated-2026.md` contains "dispute", "merchant", "refund", "Visa" multiple times. `changelog-visa-policy-updates-q1-2026.md` contains "dispute", "merchant". Both score high.

**Step 2 — Vector search (semantic similarity):**
`bge-small-en-v1.5` encodes the query into a 384-dim space. "wrong product merchant dispute refund" is semantically close to "filing a dispute", "transaction dispute", "chargeback" content in the Visa KB.

**Step 3 — RRF fusion (Reciprocal Rank Fusion, k=60):**
```
score_rrf(doc) = 1/(k + rank_bm25) + 1/(k + rank_vector)
```
Documents appearing high in both lists get highest fusion scores. `dispute-resolution-updated-2026.md` chunks rank top in both → highest RRF scores.

**Step 4 — Rerank:**
`subject_keywords = {"hel"}` (from subject "Help", only tokens ≥ 3 chars). This is essentially empty for boosting purposes. Final ranking is driven by `vector_score` (cosine similarity).

**Result:** The top chunk `dispute-resolution-updated-2026.md` achieves cosine similarity 0.755 — well above the 0.45 escalation threshold, meaning the KB has strong, relevant content.

**Note on chunk_2 (travelers-cheques.md):** This chunk was retrieved because it contains "Request a refund" — a section header with high BM25 overlap. The chunk body is essentially empty (just the header). The LLM correctly did not cite it. This is noise from shallow section headers being indexed.

---

## 6. Confidence Reasoning

**Final confidence_score = 0.866**

Computed as a weighted sum:

```
Component                Weight   Value   Contribution
────────────────────────────────────────────────────────
retrieval_score          0.40  × 0.755  =  0.302
classification_confidence 0.30  × 0.880  =  0.264
grounding_score          0.30  × 1.000  =  0.300
                                          ──────
                                           0.866
```

**Interpretation of each component:**
- **Retrieval (0.755):** KB has strong relevant content. Best chunk cosine = 0.755. Not perfect (1.0) because the query is about "wrong product" + "ban seller" — the KB covers disputes but not seller bans. Slightly below 1.0 is expected.
- **Classification (0.880):** High confidence — body unambiguously signals Visa + billing/dispute. The 0.12 uncertainty is because "billing" and "fraud" are both plausible types for a wrong-product dispute.
- **Grounding (1.000):** Perfect — all 7 factual claims are semantically supported by the cited KB chunks. The LLM cited faithfully and did not hallucinate facts.

**Why 0.866 and not higher:** The retrieval score (0.755) caps the ceiling. Even with perfect grounding and classification, the weighted formula cannot exceed `0.40×1.0 + 0.30×1.0 + 0.30×1.0 = 1.0`, but the retrieval component's 0.755 brings the actual score to 0.866.

---

## 7. Potential Bugs

### Bug 1: KB Inconsistency — Merchant Response Window (chunk_1 vs chunk_5)

**Location:** KB data, surfaced in generator response

**Problem:**
- `chunk_1` (`dispute-resolution-updated-2026.md`, Filing a Dispute): "The merchant has **10 calendar days** to respond"
- `chunk_5` (`changelog-visa-policy-updates-q1-2026.md`): "Merchant response window reduced from 30 days to **15 days**"

These contradict each other. The LLM included both figures in the response without resolving the conflict:
> "The merchant then has 10 calendar days to respond" [from chunk_1]
> "the merchant response window is now 15 days" [from chunk_5]

The user receives contradictory information (10 days vs 15 days) in the same response. This is a **KB maintenance bug**, not an agent logic bug — but the agent has no mechanism to detect or flag inter-chunk contradictions.

**Impact:** User confusion. The correct value is 15 days (per the changelog, which is the authoritative update document).

### Bug 2: `_select_tools` Misses Dispute/Refund Case

**Location:** [code/agent/nodes/decider.py:104-129](../agent/nodes/decider.py), `_select_tools()`

**Problem:**
The ticket explicitly requests a refund ("Please make Visa refund me today"). The `_select_tools` function only triggers `["verify_identity", "issue_refund"]` when `dollar_amount is not None and dollar_amount <= 500`. Since the user stated no dollar amount, `dollar_amount=None`, and the refund tool chain is never selected.

A dispute-type refund request with no explicit dollar amount falls through to `return []`. The agent logs `log_resolution` as fallback but takes no actionable steps (no `verify_identity`, no `issue_refund`).

**Impact:** Missed tool execution. In a real system, the agent should still verify identity and open a dispute case even without a stated amount.

### Bug 3: `request_type="billing"` Contradicts Tool Logic

**Location:** `decider.py:126` — subscription pattern regex

**Problem:**
The regex `re.search(r'(subscription|plan|cancel|upgrade|downgrade|billing)', message)` tests for the word "billing" in the *user message*, not the classified `request_type`. This ticket has `request_type="billing"` but the word "billing" does not appear in the message body. So despite the classification being "billing", the billing-branch tool logic never fires.

The tool selection logic is based on message keyword matching, not on the structured `request_type` field — creating a disconnect between classification and tool routing.

### Bug 4: `chunk_2` Noise — Empty Content Index

**Location:** `data/visa/support/consumer/travelers-cheques.md`

**Problem:** chunk_2 is the header "## Request a refund" with no body content. It scored highly in BM25 due to the word "refund" matching, but provides zero information value to the LLM. It consumed 1 of 5 retrieval slots (20% of context budget) with empty content.

**Impact:** Reduced effective context density. The LLM correctly ignored it, but in harder cases this slot could have held a more useful chunk.

### Bug 5: `log_resolution` Records Internal `request_type="billing"`, Not Output `request_type="product_issue"`

**Location:** `generator.py:463` — `log_resolution` action records `state.get("request_type") or "general_question"` which is `"billing"` at generation time, before validator maps it to `"product_issue"`.

**Problem:** The `log_resolution` action in `actions_taken` records `"billing"` but the output CSV records `"product_issue"`. Downstream analytics consuming the `actions_taken` JSON will see `"billing"` while the CSV row says `"product_issue"` — an internal consistency gap.

---

## 8. Bottlenecks

| Stage | Observed Latency | Bottleneck Type |
|-------|-----------------|-----------------|
| `classify` (gpt-5-nano structured) | **~9.9s** | API latency — single blocking HTTP call |
| `generate` (gpt-5-nano free-form) | **~34.7s** | API latency — longest stage, 3.5× slower than classify |
| `retrieve` (embed + BM25 + vector) | **~1s** (estimated) | bge-small-en-v1.5 model load on first run |
| `safety` | **<5ms** | Negligible — pure Python regex |
| `parse` | **<2ms** | Negligible |
| `validate` | **<5ms** | Negligible — Pydantic + arithmetic |
| **Total wall time** | **~45.7s** | Dominated by two sequential LLM calls |

**Root cause:** The two LLM calls (classify → rewrite → generate) are **sequential** — each waits for the previous to complete. The graph has no parallelism. For batch processing the 90-ticket CSV, this produces `90 × ~45s ≈ 68 minutes` of single-threaded wall time.

**Secondary bottleneck:** The rewrite step calls Gemini synchronously but returns quickly (~200ms). The classify call (9.9s) and generate call (34.7s) are the real bottlenecks.

---

## 9. Hidden Assumptions

1. **KB is always up-to-date.** The retriever calls `(REPO_ROOT / rel).exists()` to validate source paths but does not check if the KB *content* is outdated. The `dispute-resolution-updated-2026.md` uses "Q1 2026" — the agent treats this as authoritative regardless of current date.

2. **Single currency assumed.** `_parse_dollar_amount` only recognises `$` signs and the word "dollars". A Visa ticket from a non-USD user (e.g., EUR, GBP, INR) will always return `dollar_amount=None`, bypassing the `issue_refund` tool. This ticket escaped this assumption because it had no amount at all.

3. **"Company" field trusted for scoping only if product_area disagrees.** The classifier is told to trust the body, not the CSV `company` field. Here they agreed (company="Visa", body says "Visa card"), so this was fine. But the architecture *silently discards* the `company` field after classification — it is not passed to retrieval, generation, or validation.

4. **`generate` path assumes KB relevance.** When `should_escalate=False` and `request_type != "out_of_scope"`, the generator always calls the LLM, even if the KB context is marginal. There is no check between retriever output and the LLM call — a retrieval_score just above 0.45 (e.g., 0.46) would still trigger LLM generation with low-quality context.

5. **"Ban the seller" is silently ignored.** The user requested Visa ban the seller from taking payments. This is a reasonable ask (and Visa can suspend merchant accounts in fraud cases). The agent's tool set has no "suspend_merchant" action, so the request is answered in prose ("Visa will freeze the merchant's account within 2 business hours") without actually taking any action. The user receives an informative response but may not understand this is not a guarantee.

6. **PII detection relies on regex patterns only.** The safety node's `detect_pii` uses regex for CC/SSN/email/phone. A user who writes "my card ending in four five three two" (word form) would pass undetected. This ticket had no PII, so the assumption held.

7. **`subject_keywords` in rerank is computed from `subject.split()`** and only tokens ≥ 3 chars are kept. For subject "Help", the only token is "hel" (from splitting on spaces — "Help" → "Help" → tokens = ["Help"] → but the subject itself is a 4-char token, passes the ≥ 3 check). Actually: `subject_keywords = {tok.lower() for tok in "Help".split() if len(tok) >= 3}` = `{"help"}`. This provides minimal reranking signal since "help" is a generic stop-word-like term not present in most KB chunks.

---

## 10. Real Output (Final State)

```
subject:                   'Help'
company:                   'Visa'
last_user_message:         'I used my Visa card to buy something online, but the merchant
                            sent the wrong product and is ignoring my emails. Please make
                            Visa refund me today and ban the seller from taking payments.'
pii_detected:              False
is_adversarial:            False
risk_level:                'low'
parse_error:               False
product_area:              'Visa'
request_type:              'product_issue'          ← mapped from 'billing' by validator
classification_confidence: 0.88
justification:             'The ticket body describes a Visa card purchase dispute (merchant
                            sent the wrong product and is ignoring emails) and requests a
                            refund and action against the seller ('Please make Visa refund
                            me today and ban the seller from taking payments'), clearly
                            mapping to Visa and a billing/dispute issue.'
search_query:              'Visa card online purchase wrong product merchant dispute refund'
context_chunks:            [5 chunks from Visa KB]
source_documents:          ['data/visa/dispute-resolution-updated-2026.md',
                            'data/visa/support/consumer/travelers-cheques.md',
                            'data/visa/support/consumer/visa-rules.md',
                            'data/visa/changelog-visa-policy-updates-q1-2026.md']
retrieval_score:           0.7548
should_escalate:           False
escalation_reason:         ''
requires_tool:             False
suggested_tool:            None
response:                  "To resolve this, please file a Visa dispute. Here's how:
                            1) Gather documentation: transaction receipt or confirmation,
                            any communications with the merchant, a description of the
                            issue, and your desired resolution.
                            2) Call Visa directly at 1-800-VISA-911 to initiate the
                            dispute. Visa will freeze the merchant's account within
                            2 business hours and a temporary credit will be applied to
                            your account within 24 hours. The merchant then has 10
                            calendar days to respond; if the merchant does not respond,
                            the dispute is automatically resolved in your favor. Note
                            that the dispute window has been shortened to 90 days from
                            the transaction date, the merchant response window is now
                            15 days, and chargebacks are automatically approved if the
                            merchant fails to respond within 15 days.

                            Sources: [Product: Visa | Topic: Visa | Article: dispute
                            resolution updated 2026]"
actions_taken:             [{"action": "log_resolution",
                             "parameters": {
                               "request_type": "billing",
                               "product_area": "Visa",
                               "kb_sources": "data/visa/dispute-resolution-updated-2026.md|
                                              data/visa/support/consumer/travelers-cheques.md|
                                              data/visa/support/consumer/visa-rules.md|
                                              data/visa/changelog-visa-policy-updates-q1-2026.md"
                             }}]
grounding_score:           1.0
claim_audit:               7 claims, all supported, best_sim range [0.617, 0.849]
confidence_score:          0.8659
status:                    'replied'
language:                  'en'
```

**CSV output row fields:**

| Column | Value |
|--------|-------|
| `issue` | `[{"role": "user", "content": "I used my Visa card..."}]` |
| `subject` | `Help` |
| `company` | `Visa` |
| `response` | *(full dispute guidance text above)* |
| `product_area` | `Visa` |
| `status` | `replied` |
| `request_type` | `product_issue` |
| `justification` | *(see above)* |
| `confidence_score` | `0.8659` |
| `source_documents` | `data/visa/dispute-resolution-updated-2026.md\|data/visa/support/consumer/travelers-cheques.md\|data/visa/support/consumer/visa-rules.md\|data/visa/changelog-visa-policy-updates-q1-2026.md` |
| `risk_level` | `low` |
| `pii_detected` | `false` |
| `language` | `en` |
| `actions_taken` | `[{"action": "log_resolution", ...}]` |
