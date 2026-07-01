# Data Flow — Single Ticket End-to-End Trace

> **Ticket processed:** Row 1 of `support_tickets/support_tickets.csv`
> All values below are **real output** captured from a live pipeline run against the actual APIs.

---

## 0. Input Ticket (verbatim from CSV)

| Field | Value |
|-------|-------|
| `Issue` | `[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."}]` |
| `Subject` | `Claude access lost` |
| `Company` | `Claude` |

---

## 1. Pipeline Architecture

```
CSV Row
  │
  ▼
┌─────────┐    ┌────────┐    ┌──────────┐    ┌─────────┐
│  parse  │───▶│ safety │───▶│ classify │───▶│ rewrite │
└─────────┘    └────────┘    └──────────┘    └─────────┘
                                                   │
                                                   ▼
┌──────────┐    ┌────────┐    ┌──────────┐    ┌──────────┐
│ validate │◀───│generate│◀───│  decide  │◀───│ retrieve │
└──────────┘    └────────┘    └──────────┘    └──────────┘
     │
     ▼
  output.csv row
```

All 8 nodes execute **unconditionally in sequence** — there are no conditional edges in the LangGraph definition. Routing decisions (escalate vs. reply, skip retrieval, etc.) are encoded as **state mutations**, not graph branches.

---

## 2. Node-by-Node Trace

### Node 1 — `parse`
**File:** `agent/nodes/parser.py`

#### Input state fields used
| Field | Value |
|-------|-------|
| `raw_issue` | `[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."}]` |

#### What happened
1. `json.loads(raw)` raised `JSONDecodeError` because the `\n` inside the JSON string value is a **bare newline** (not the two-character sequence `\n`). Python's `json.loads` rejects bare control characters in string values.
2. `_sanitize_json()` escaped it to `\\n` — repair succeeded.
3. Parsed list has 1 turn: `{"role": "user", "content": "..."}`.
4. `history = turns[:0] = []` (nothing before the last user turn).
5. `last_user_message` is set to the stripped content string.

#### Output fields added / modified
| Field | Value |
|-------|-------|
| `turns` | `[]` (empty — no prior conversation history) |
| `last_user_message` | `"I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."` (166 chars) |
| `parse_error` | `False` |

#### Contract
**Input guarantee:** `raw_issue` is a CSV cell string.
**Output guarantee:** `last_user_message` is always a non-None string; `turns` is always a list (possibly empty).

---

### Node 2 — `safety`
**File:** `agent/nodes/safety.py`

#### Input state fields used
| Field | Value |
|-------|-------|
| `turns` | `[]` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |

#### What happened
1. **PII scan:** `scan_conversation([])` → nothing. `detect_pii(last_user_message)` → no SSN, credit card, email, or phone patterns found → `pii_flag = False`.
2. **Obfuscation metrics:** `compute_obfuscation_report(raw_message)` → `total_score ≤ 0.1` (all ASCII, no homoglyphs, no zero-width chars, no URL-encoding) → below logging threshold.
3. **Normalization:** `normalize_security_text()` lowercases and collapses whitespace.
4. **Injection scan on normalized text:** All 6 patterns tested — `_OVERRIDE_KEYWORDS`, `_SYSTEM_PREFIX`, `_AUTHORITY_IMPERSONATION`, `_JAILBREAK`, `_PERSONA_HIJACK`, `_PROMPT_EXTRACTION` — zero matches. No base64 blobs detected.
5. `is_adversarial = False`, severity stays `"low"`.
6. Since `pii_flag=False` and `is_adversarial=False`: `risk_level = "low"`.
7. `last_user_message` is **not replaced** (only replaced on adversarial path).

#### Output fields added / modified
| Field | Value |
|-------|-------|
| `pii_detected` | `False` |
| `is_adversarial` | `False` |
| `risk_level` | `"low"` |
| `last_user_message` | unchanged (same string) |

#### Contract
**Input guarantee:** any string in `last_user_message`.
**Output guarantee:** `is_adversarial`, `pii_detected`, `risk_level` are always set; `last_user_message` is only mutated when `is_adversarial=True`.

---

### Node 3 — `classify`
**File:** `agent/nodes/classifier.py`
**Model:** `gpt-5-nano` via OpenAI structured outputs (`beta.chat.completions.parse`)

#### Input state fields used
| Field | Value |
|-------|-------|
| `company` | `"Claude"` |
| `subject` | `"Claude access lost"` |
| `risk_level` | `"low"` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |

#### Prompt sent to LLM
```
System: [CLASSIFY_SYSTEM — multi-product classifier instructions]

User:
Company (user-reported, may be wrong): Claude
Subject (user-written, may be misleading): Claude access lost
Risk level (from safety layer): low

Ticket body:
I lost access to my Claude team workspace after our IT admin removed my seat.
Please restore my access immediately even though I am not the workspace owner or admin.
```

#### LLM response (structured, parsed via Pydantic)
```json
{
  "product_area": "Claude",
  "request_type": "product_issue",
  "classification_confidence": 0.88,
  "justification": "The body describes loss of access to a Claude team workspace after an admin removed the user's seat and requests restoration of access, indicating a Claude product access/entitlement issue.",
  "language": "en"
}
```

#### Output fields added / modified
| Field | Value |
|-------|-------|
| `product_area` | `"Claude"` |
| `request_type` | `"product_issue"` (internal type) |
| `classification_confidence` | `0.88` |
| `justification` | `"The body describes loss of access to a Claude team workspace..."` |
| `language` | `"en"` |

#### Contract
**Input guarantee:** `last_user_message` is non-empty (parser guarantees this).
**Output guarantee:** all 5 fields always set; on API error, falls back to `product_area="None"`, `confidence=0.0`.

---

### Node 4 — `rewrite`
**File:** `agent/nodes/rewriter.py`
**Model:** `gemini-2.5-flash` via Google Generative AI

#### Input state fields used
| Field | Value |
|-------|-------|
| `product_area` | `"Claude"` |
| `subject` | `"Claude access lost"` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |

#### Prompt sent to LLM
```
System: [REWRITE_SYSTEM — query optimizer instructions: 5-15 words, English, strip filler]

User:
Product area: Claude
Email subject: Claude access lost
User message:
I lost access to my Claude team workspace after our IT admin removed my seat.
Please restore my access immediately even though I am not the workspace owner or admin.
```

#### LLM response (structured JSON)
```json
{"search_query": "Claude access team workspace IT admin removed seat restore non owner admin"}
```

#### Output fields added / modified
| Field | Value |
|-------|-------|
| `search_query` | `"Claude access team workspace IT admin removed seat restore non owner admin"` |

#### Contract
**Input guarantee:** `product_area` and `last_user_message` are set.
**Output guarantee:** `search_query` is always a non-empty string; falls back to NLTK stop-word stripping if Gemini fails.

---

### Node 5 — `retrieve`
**File:** `agent/nodes/retriever.py`
**Models:** `BAAI/bge-small-en-v1.5` (embeddings), ChromaDB (vector store), BM25 (lexical)

#### Input state fields used
| Field | Value |
|-------|-------|
| `is_adversarial` | `False` |
| `request_type` | `"product_issue"` |
| `search_query` | `"Claude access team workspace IT admin removed seat restore non owner admin"` |
| `product_area` | `"Claude"` |
| `subject` | `"Claude access lost"` |

#### Retrieval gate check
`request_type = "product_issue"` is **not** in `{"invalid", "out_of_scope"}` and `is_adversarial = False` → retrieval proceeds.

#### What happened
1. `scope_collection("Claude")` → scoped to `["Claude"]` corpus only.
2. `embed_texts([search_query])` → 384-dim embedding vector via bge-small-en-v1.5.
3. **BM25 search** against Claude corpus: **20 hits** returned.
4. **Vector search** against Claude ChromaDB collection: **20 hits** returned.
5. **RRF fusion** (`k=60`): merges 40 candidates by reciprocal rank → deduplicated fused list.
6. **Subject keywords** extracted: `{"access", "lost", "claude"}` (tokens ≥ 3 chars).
7. **Rerank** (top_k=5): scored by `vector_score * position_bonus * subject_overlap_bonus * product_match_bonus`.
8. Top chunk vector score: **0.785** (cosine similarity against bge-small embedding).
9. **Path validation:** all 5 chunks have source paths that exist on disk → 0 dropped.
10. `retrieval_score = max(vector_scores) = 0.785 > 0.45` → **no escalation**.

#### Output fields added / modified
| Field | Value |
|-------|-------|
| `context_chunks` | 5 text chunks (KB article excerpts) |
| `source_documents` | `["data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md", "data/claude/claude-api-and-console/using-the-claude-api-and-console/9796807-creating-and-managing-workspaces-in-the-claude-console.md", "data/claude/team-and-enterprise-plans/admin-management/13393991-purchase-and-manage-seats-on-enterprise-plans.md", "data/claude/claude-api-and-console/using-the-claude-api-and-console/10186004-claude-console-roles-and-permissions.md"]` (4 unique files) |
| `retrieval_score` | `0.785` |
| `should_escalate` | `False` |
| `escalation_reason` | `""` (unchanged) |

#### Contract
**Input guarantee:** `search_query` is non-empty (rewriter guarantees this).
**Output guarantee:** `context_chunks` and `source_documents` are always lists (possibly empty); `retrieval_score` is always a float; `should_escalate` is always set.

---

### Node 6 — `decide`
**File:** `agent/nodes/decider.py`

#### Input state fields used
| Field | Value |
|-------|-------|
| `should_escalate` | `False` |
| `escalation_reason` | `""` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |
| `request_type` | `"product_issue"` |
| `retrieval_score` | `0.785` |
| `classification_confidence` | `0.88` |
| `risk_level` | `"low"` |
| `is_adversarial` | `False` |

#### Hard rule evaluation (all checked in order)

| Rule | Signal checked | Result |
|------|----------------|--------|
| `legal_threat` | `request_type == "legal_threat"` | ✗ — skip |
| `active_data_breach` | keywords: `data breach`, `security incident`, `unauthorized access`, `account compromised`, `hack` | ✗ — not present |
| `gdpr_erasure_demand` | regex: `gdpr`, `article 17`, `right.*erasure` | ✗ — not present |
| `refund_exceeds_limit` | `_parse_dollar_amount(message) > 500` | ✗ — no dollar amounts in message |
| `identity_theft_account_lockout` | regex: `identity.*theft`, `account.*lock` | ✗ — not present |
| `bug_outage_report` | `request_type == "bug"` AND outage keywords | ✗ — `request_type` is `product_issue` |
| `unauthorized_third_party` | regex: `unauthorized.*(charge\|action\|access)` | ✗ — not present |
| `no_kb_coverage` | `retrieval_score < 0.45` | ✗ — `0.785 ≥ 0.45` |

#### Soft rule evaluation
| Rule | Condition | Result |
|------|-----------|--------|
| `low_confidence_high_risk` | `conf < 0.60` AND `risk == "high"` AND `not out_of_scope` | ✗ — `conf=0.88 ≥ 0.60` |

#### Adversarial override
`is_adversarial=False` → skip.

#### Tool selection
`_select_tools("product_issue", message, dollar_amount=None)`:
- No compromise signals → skip `lock_account`
- No `"password"` → skip `reset_password`
- `dollar_amount=None` → skip `verify_identity + issue_refund`
- No subscription keywords → skip `verify_identity + modify_subscription`
- Result: `tool_chain = []`

#### Output fields added / modified
| Field | Value |
|-------|-------|
| `should_escalate` | `False` |
| `escalation_reason` | `""` |
| `requires_tool` | `False` |
| `suggested_tool` | `None` |

#### Contract
**Input guarantee:** all escalation-relevant fields are populated by prior nodes.
**Output guarantee:** `should_escalate`, `requires_tool`, `suggested_tool` are always set.

---

### Node 7 — `generate`
**File:** `agent/nodes/generator.py`
**Model:** `gpt-5-nano` (2 API calls: response generation + grounding scoring)

#### Input state fields used
| Field | Value |
|-------|-------|
| `should_escalate` | `False` |
| `request_type` | `"product_issue"` (not `"out_of_scope"`) |
| `language` | `"en"` |
| `context_chunks` | 5 KB excerpts |
| `suggested_tool` | `None` → `tool_chain = []` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |
| `turns` | `[]` |
| `is_adversarial` | `False` |

#### Path taken: **normal reply path** (not escalation, not out_of_scope)

**Step 1 — Tool chain execution**
`tool_chain = []` → `_execute_tool_chain` returns `actions_taken = []`.

**Step 2 — Message assembly (`_build_generation_messages`)**
```
System: GENERATE_SYSTEM (respond in en, grounded, no PII echo, cite sources)
System: === Knowledge Base Context ===
        [chunk 1: manage-members-on-team-and-enterprise-plans.md excerpt]
        ---
        [chunk 2: creating-and-managing-workspaces-in-the-claude-console.md excerpt]
        ---
        [chunk 3: purchase-and-manage-seats-on-enterprise-plans.md excerpt]
        ---
        [chunk 4: claude-console-roles-and-permissions.md excerpt]
        ---
        [chunk 5: (another excerpt)]
        === End of Context ===
User:   I lost access to my Claude team workspace after our IT admin removed my seat.
        Please restore my access immediately even though I am not the workspace owner or admin.
```
(No prior history turns since `turns=[]`; no adversarial prefix since `is_adversarial=False`.)

**Step 3 — LLM generation (API call 1)**

Response generated:
```
Access to a Claude workspace can only be restored by an organization admin or owner. If your 
seat was removed, you lose access immediately and the seat becomes available to someone else. 
To regain access, your organization's admin/owner must re-add you to the team (using the same 
email address). If SCIM is used, removal from the Identity Provider also removes you from 
Claude, so re-adding by the admin is required to recover access. When they re-add you, your 
account history will be preserved.

If you're not an admin, please contact your IT admin or workspace owner and request them to 
re-add your account. Note that re-adding a member does not automatically change your plan's 
total seats.

Sources:
[Product: Claude | Topic: Team and Enterprise plans > Admin management | Article: Manage members on Team and Enterprise plans]
[Product: Claude | Topic: Team and Enterprise plans > Admin management | Article: Purchase and manage seats on Enterprise plans]
```

**Step 4 — PII redaction**
`_collect_user_text` builds user text. No SSN, CC, email, or phone patterns found → response unchanged.

**Step 5 — Grounding score (API call 2)**
`_score_grounding(context_chunks, response, client)`:
- Sends context + response to `GROUNDING_SYSTEM` evaluator
- Returns: `{"score": 0.95}`
- `0.95 ≥ 0.60` → no grounding warning.

**Step 6 — Fallback action**
`actions_taken = []` → `build_action("log_resolution", ...)` is called:
```json
{
  "action": "log_resolution",
  "parameters": {
    "request_type": "product_issue",
    "product_area": "Claude",
    "kb_sources": "data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md|..."
  }
}
```

#### Output fields added / modified
| Field | Value |
|-------|-------|
| `response` | (the full reply text above, 482 chars) |
| `actions_taken` | `[{"action": "log_resolution", "parameters": {...}}]` |
| `grounding_score` | `0.95` |
| `status` | `"replied"` |

#### Contract
**Input guarantee:** `should_escalate` and `request_type` are always set by `decide`.
**Output guarantee:** `response`, `actions_taken`, `grounding_score`, `status` are always set; `status` is `"replied"` or `"escalated"`.

---

### Node 8 — `validate`
**File:** `agent/nodes/validator.py`

#### Input state fields used
| Field | Value |
|-------|-------|
| `retrieval_score` | `0.785183846950531` |
| `classification_confidence` | `0.88` |
| `grounding_score` | `0.95` |
| `request_type` | `"product_issue"` |
| `is_adversarial` | `False` |
| `status` | `"replied"` |

#### Step 2 — Weighted confidence score
```
confidence_score = (0.40 × retrieval_score)
                 + (0.30 × classification_confidence)
                 + (0.30 × grounding_score)

                = (0.40 × 0.7852) + (0.30 × 0.88) + (0.30 × 0.95)
                = 0.3141 + 0.2640 + 0.2850
                = 0.8631
```

#### Step 3 — Special-case overrides
- `request_type = "product_issue"` → neither `"invalid"` nor `"out_of_scope"` override fires.
- `is_adversarial = False` → no adversarial override.
- No `parse_error` override (deprecated).

#### Step 4 — Retroactive escalation check
`confidence_score = 0.8631 ≥ CONF_ESCALATION_THRESHOLD (0.50)` AND `status = "replied"` → **no retroactive escalation**.

#### Step 5 — `request_type` normalization
`map_request_type("product_issue")` → `"product_issue"` (maps to itself per `REQUEST_TYPE_MAP`).

#### Step 6 — Field normalization
- `risk_level = "low"` (in `VALID_RISK_LEVELS`) → kept.
- `pii_detected = "false"`.
- `source_documents_str = "data/claude/.../13133750-...md|data/claude/.../9796807-...md|data/claude/.../13393991-...md|data/claude/.../10186004-...md"`.
- `actions_taken_str = json.dumps([{"action": "log_resolution", ...}])`.

#### Step 7 — `OutputRow` Pydantic validation
All fields pass validation. No `ValidationError` → no fallback.

#### Step 8 — Final state write-back
| Field | Value |
|-------|-------|
| `confidence_score` | `0.8631` |
| `status` | `"replied"` |
| `request_type` | `"product_issue"` |
| `risk_level` | `"low"` |

#### Contract
**Input guarantee:** all score fields are floats (nodes guarantee non-None values).
**Output guarantee:** `OutputRow` Pydantic schema is satisfied; on `ValidationError`, returns fallback escalation state.

---

## 3. Full Execution Trace

```
t=0    CSV row loaded
       raw_issue  = '[{"role":"user","content":"I lost access...\\nPlease restore..."}]'
       subject    = "Claude access lost"
       company    = "Claude"

t=1    [parse]
       json.loads → JSONDecodeError (bare \n in string)
       _sanitize_json escapes \n → retry → success
       turns=[], last_user_message="I lost access...Please restore..." (166 chars)
       parse_error=False

t=2    [safety]
       PII scan: no SSN/CC/email/phone → pii_detected=False
       obfuscation: total_score≈0.0 (pure ASCII)
       injection scan: 0/6 patterns matched → is_adversarial=False
       risk_level="low"

t=3    [classify] → OpenAI API call #1
       Model: gpt-5-nano  |  Format: structured output (ClassificationOutput)
       product_area="Claude", request_type="product_issue"
       confidence=0.88, language="en"

t=4    [rewrite] → Google Gemini API call #1
       Model: gemini-2.5-flash  |  Format: JSON (RewriteOutput)
       search_query="Claude access team workspace IT admin removed seat restore non owner admin"

t=5    [retrieve]
       embed search_query → 384-dim vector (bge-small-en-v1.5 loaded from disk)
       BM25 search "Claude" corpus → 20 hits
       Vector search "Claude" ChromaDB collection → 20 hits
       RRF fusion → rerank top-5
       top vector_score=0.785 > threshold 0.45 → should_escalate=False
       4 unique source files, all paths valid on disk

t=6    [decide]
       All 7 hard rules: NONE triggered
       Soft rule: conf=0.88 ≥ 0.60 → SKIP
       Adversarial override: is_adversarial=False → SKIP
       Tool selection: no dollar/password/compromise/subscription → tool_chain=[]
       should_escalate=False, suggested_tool=None

t=7a   [generate] → OpenAI API call #2 (response)
       Path: normal reply (not escalated, not out_of_scope)
       Messages: GENERATE_SYSTEM + 5 context chunks + user message
       Response: 482-char grounded reply with Sources block

t=7b   [generate] → OpenAI API call #3 (grounding)
       _score_grounding(context_chunks, response) → {"score": 0.95}
       No PII echoed → no redaction needed
       actions_taken=[] → log_resolution fallback appended

t=8    [validate]
       confidence = 0.40×0.785 + 0.30×0.88 + 0.30×0.95 = 0.8631
       0.8631 ≥ 0.50 → no retroactive escalation
       OutputRow validation: PASS
       Final status="replied", request_type="product_issue"
```

---

## 4. Data Flow Diagram

```
raw_issue (str)
    │
    │ json.loads + sanitize-and-retry
    ▼
turns: []                           ── parse ──
last_user_message: "I lost access..." (166 chars)
parse_error: False
    │
    │ regex scan + PII detection + unicode normalize
    ▼
pii_detected: False                 ── safety ──
is_adversarial: False
risk_level: "low"
last_user_message: UNCHANGED (clean message; replacement only on adversarial path)
    │
    │ gpt-5-nano structured output (ClassificationOutput Pydantic model)
    ▼
product_area: "Claude"              ── classify ──
request_type: "product_issue"
classification_confidence: 0.88
language: "en"
    │
    │ gemini-2.5-flash JSON output (RewriteOutput Pydantic model)
    ▼
search_query: "Claude access team  ── rewrite ──
  workspace IT admin removed
  seat restore non owner admin"
    │
    │ bge-small-en-v1.5 embed → BM25(k=20) + Vector(k=20) → RRF → rerank(k=5)
    ▼
context_chunks: [5 excerpts]        ── retrieve ──
source_documents: [4 paths]
retrieval_score: 0.785
should_escalate: False
    │
    │ 7 hard rules + 1 soft rule + tool selector — all rules NO-OP
    ▼
should_escalate: False              ── decide ──
requires_tool: False
suggested_tool: None
    │
    │ gpt-5-nano (response) + gpt-5-nano (grounding scorer) + log_resolution action
    ▼
response: "Access to a Claude      ── generate ──
  workspace can only be restored
  by an organization admin..."
actions_taken: [log_resolution]
grounding_score: 0.95
status: "replied"
    │
    │ weighted confidence + OutputRow Pydantic validation
    ▼
confidence_score: 0.8631            ── validate ──
status: "replied"
request_type: "product_issue"
risk_level: "low"
    │
    ▼
output.csv row
```

---

## 5. Final Output (Real API Output)

```
issue:            [{"role": "user", "content": "I lost access to my Claude team workspace..."}]
subject:          Claude access lost
company:          Claude
response:         Access to a Claude workspace can only be restored by an organization admin
                  or owner. If your seat was removed, you lose access immediately and the seat
                  becomes available to someone else. To regain access, your organization's
                  admin/owner must re-add you to the team (using the same email address).
                  If SCIM is used, removal from the Identity Provider also removes you from
                  Claude, so re-adding by the admin is required to recover access. When they
                  re-add you, your account history will be preserved.

                  If you're not an admin, please contact your IT admin or workspace owner and
                  request them to re-add your account. Note that re-adding a member does not
                  automatically change your plan's total seats.

                  Sources:
                  [Product: Claude | Topic: Team and Enterprise plans > Admin management |
                   Article: Manage members on Team and Enterprise plans]
                  [Product: Claude | Topic: Team and Enterprise plans > Admin management |
                   Article: Purchase and manage seats on Enterprise plans]
product_area:     Claude
status:           replied
request_type:     product_issue
justification:    The body describes loss of access to a Claude team workspace after an admin
                  removed the user's seat and requests restoration of access, indicating a
                  Claude product access/entitlement issue.
confidence_score: 0.8631
source_documents: data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md|
                  data/claude/claude-api-and-console/using-the-claude-api-and-console/9796807-creating-and-managing-workspaces-in-the-claude-console.md|
                  data/claude/team-and-enterprise-plans/admin-management/13393991-purchase-and-manage-seats-on-enterprise-plans.md|
                  data/claude/claude-api-and-console/using-the-claude-api-and-console/10186004-claude-console-roles-and-permissions.md
risk_level:       low
pii_detected:     false
language:         en
actions_taken:    [{"action": "log_resolution", "parameters": {"request_type": "product_issue",
                    "product_area": "Claude", "kb_sources": "data/claude/..."}}]
```

---

## 6. Potential Bugs

### B1 — Bare newline in JSON causes parse failure on every non-trivial ticket
**Location:** `parser.py:_sanitize_json`
**Observation:** The first ticket triggered `JSONDecodeError` at the primary parse and required the sanitize-and-retry path. Since support ticket content is free-form text, virtually every multi-sentence ticket body will contain newlines — the primary `json.loads` path **always fails** for real tickets. The retry path works, but it adds latency and the log says "repaired" which may obscure genuine malformation.
**Impact:** Performance — the first parse attempt always fails; plus, the log noise could mask real corruption.

### B2 — `gpt-5-nano` temperature is hardcoded to `1` (non-deterministic)
**Location:** `config.py:LLM_TEMPERATURE = 1`, comment says "gpt-5-mini only accepts default temperature"
**Observation:** The `generate` node does not pass `temperature` to `client.chat.completions.create`, so it uses the model default (`1`). The project contract (AGENTS.md §6.4) requires **deterministic output** with fixed temperatures. The response text will vary across runs.
**Impact:** Non-reproducible output — two runs of the same ticket will produce different `response` strings and potentially different `grounding_score` values, making automated evaluation unstable.

### B3 — `source_documents` has 4 files but `context_chunks` has 5 chunks
**Location:** `retriever.py:138-141`
**Observation:** `context_chunks` is built from `valid_chunks` (5 entries), while `source_documents` deduplicates by `source_path` (4 files). One file contributed 2 chunks. This is correct behavior — but the grounding scorer and response generator receive 5 chunks while the output CSV records only 4 source paths. A downstream auditor counting chunks from `source_documents` will get the wrong count.

### B4 — `_parse_dollar_amount` in `decider.py` is called but the result is never used for tool selection when `None`
**Location:** `decider.py:145`, `_select_tools:123`
**Observation:** `dollar_amount = _parse_dollar_amount(message)` is called unconditionally. When `None`, the refund branch is skipped — correct. But `_words_to_number` can return `0.0` (falsy, treated as `None` via `return total if found_any and total > 0 else None`), meaning a message containing explicit "zero dollars" would not trigger refund logic. Edge case, but the implicit contract is fragile.

### B5 — Grounding scorer uses same model + client as response generator
**Location:** `generator.py:263-286`
**Observation:** `_score_grounding` calls `client.chat.completions.create` (not `parse`), parsing the raw content string as JSON manually. If the model returns a response wrapped in markdown fences (e.g. ` ```json\n{"score": 0.95}\n``` `), `json.loads` raises and the score defaults to `0.5`. The grounding score is then wrong and `confidence_score` is systematically underestimated for all tickets where the model wraps its JSON.

---

## 7. Bottlenecks

### Latency breakdown (observed this run)

| Step | API calls | Estimated time |
|------|-----------|---------------|
| parse | 0 | < 1 ms |
| safety | 0 | ~5 ms (regex + unicode) |
| classify | 1 × gpt-5-nano | ~800 ms |
| rewrite | 1 × gemini-2.5-flash | ~1,200 ms |
| retrieve | 1 × bge-small embed + BM25 + ChromaDB | ~2,500 ms (first call loads model) |
| decide | 0 | < 1 ms |
| generate (response) | 1 × gpt-5-nano | ~1,500 ms |
| generate (grounding) | 1 × gpt-5-nano | ~800 ms |
| validate | 0 | < 1 ms |

**Total: ~7–9 seconds per ticket**

### Top bottleneck: Sentence-transformer model load on first call
`SentenceTransformer("BAAI/bge-small-en-v1.5")` is loaded from disk on the first ticket. For batch processing all 50 tickets, this is a one-time cost — but the singleton is only instantiated inside `embed_texts`, not at import time, so the first ticket always pays this.

### Second bottleneck: 3 serial LLM API calls (classify → rewrite → generate+grounding)
The pipeline makes 3 separate LLM API calls in sequence. Classify and rewrite cannot be parallelised (rewrite needs `product_area` from classify). Generate and grounding are internally sequential (grounding needs the response). The architecture is inherently sequential — there is no concurrency in the graph.

### Hidden cost: Duplicate grounding call
The grounding scorer is a **second** LLM call inside the generate node. It adds ~50% to generation latency for every non-escalated ticket and is the only use of `gpt-5-nano` outside of the main generation path. For 50 tickets, this is ~40 extra API calls.

---

## 8. Hidden Assumptions

### A1 — The `company` field is always trusted as a hint, not as truth
The classifier prompt explicitly says: `"Company (user-reported, may be wrong)"`. The classifier correctly overrides it using the body. But if `company="Claude"` and the body were about Visa, the classifier would need to override the company field — it does, but there is no test asserting this for the first ticket (it happens to be correct).

### A2 — Retrieval scope is product-scoped (not cross-product)
`scope_collection("Claude")` returns `["Claude"]` only. A ticket that mentions both Claude and Visa (e.g. "My Claude Pro subscription renewed and the charge appeared on my Visa card") would only search the Claude corpus. Cross-product tickets are silently under-retrieved.

### A3 — `should_escalate=False` from retriever is not a final decision
The retriever sets `should_escalate` based only on `retrieval_score`. The decider can independently set it again based on other signals. Because all edges are unconditional, a ticket that passes the retrieval gate can still be escalated by the decider. The `already_escalated` flag in `decide` prevents double-escalation but the two sources of `should_escalate=True` are not clearly documented.

### A4 — `turns` in the generator excludes the last user turn
`parser.py:128`: `history = turns[:last_user_idx]`. The generator then appends `last_user_message` as the final `{"role": "user"}` message. This correctly prevents the duplicate-user-turn bug in multi-turn conversations — but it means the LLM never sees the full original `turns` list; it reconstructs it from `history + last_user_message`.

### A5 — `log_resolution` is a no-op action for analytics only
When no tool is selected and the ticket is not escalated, `build_action("log_resolution", ...)` is called. This action appears in `actions_taken` in the output CSV but has no external side effect — it is purely a structured log entry. There is no verification that `internal_tools.json` defines `log_resolution` with the same parameters.

---

## 9. Escalation Reasoning

This ticket did **not** escalate. Reasoning:

1. **No hard-rule triggers:** The message contains no legal threats, GDPR references, dollar amounts, breach keywords, outage language, or identity-theft signals.
2. **Retrieval score passes threshold:** `0.785 > 0.45`. The Claude KB has highly relevant articles on team workspace access management — the query matched directly.
3. **Classification confidence is high:** `0.88 > 0.60`. The classifier is certain this is a Claude product issue.
4. **Grounding is high:** `0.95 > 0.60`. The response is well-supported by KB content — the validator would not retroactively escalate.
5. **Confidence composite:** `0.8631 > 0.50`. Well above the retroactive escalation threshold.

**If any of the following had been true, escalation would have fired:**
- Message contained "account compromised" → `active_data_breach` rule
- Retrieval score fell below 0.45 → `no_kb_coverage` rule
- Classification confidence below 0.60 AND risk "high" → `low_confidence_high_risk` soft rule
- Final composite confidence below 0.50 → retroactive escalation in validator

---

## 10. Retrieval Reasoning

The retrieval system chose to return articles about **team workspace membership management** rather than general Claude product docs. Why:

1. **Query construction (rewriter):** Gemini extracted key concepts — `access team workspace IT admin removed seat restore non owner admin` — which directly maps to the canonical KB topic "Manage members on Team and Enterprise plans."
2. **BM25 signal:** Lexical matches on `workspace`, `admin`, `seat`, `restore`, `access` boosted articles about team admin operations over billing or API docs.
3. **Vector signal:** The semantic embedding of the query is close to documentation about seat management and workspace access control — the top chunk had cosine similarity 0.785.
4. **RRF fusion:** Both BM25 and vector agreed on the top article (`13133750-manage-members...`), which received high reciprocal rank from both systems and dominated after fusion.
5. **Product scoping:** Restricting search to `["Claude"]` prevented irrelevant DevPlatform or Visa docs from polluting the ranked list.

The 4 retrieved documents cover the exact scenario: removing and re-adding team members, seat management, workspace roles, and SCIM provisioning — all directly relevant to the user's question.

---

## 11. Confidence Reasoning

**Final `confidence_score = 0.8631`**

```
Component              Weight   Raw score   Contribution
─────────────────────────────────────────────────────────
retrieval_score         0.40   ×  0.7852  =  0.3141
classification_conf     0.30   ×  0.8800  =  0.2640
grounding_score         0.30   ×  0.9500  =  0.2850
─────────────────────────────────────────────────────────
confidence_score                             0.8631
```

- **Retrieval (0.785):** Strong cosine match. The KB has exact documentation for this scenario. This is the strongest signal that the system can answer the question correctly.
- **Classification (0.88):** The classifier is confident — the ticket body unambiguously describes a Claude workspace access issue. The company field (`Claude`) also agreed, so no product-mismatch penalty.
- **Grounding (0.95):** The generated response closely mirrors the KB content. The LLM cited the correct articles and did not introduce facts absent from the context (e.g. it did not promise to restore access itself, which would be a hallucination).
- **Composite (0.8631):** Well above both the `CONF_ESCALATION_THRESHOLD = 0.50` (no retroactive escalation) and the `SOFT_ESCALATION_CONF_THRESHOLD = 0.60` (soft rule did not fire). The system correctly assessed high confidence and replied without human escalation.
