# Data-Flow-3: Single Ticket End-to-End Execution Trace

**Ticket:** Row 1 of `support_tickets/support_tickets.csv`
**Date of trace:** 2026-05-29
**Models used:** `gpt-5-mini` (classify + generate + grounding), `gemini-2.5-flash` (rewrite)

---

## 0. Input Ticket (verbatim from CSV)

```
Issue   : [{"role": "user", "content": "I lost access to my Claude team
            workspace after our IT admin removed my seat.
            Please restore my access immediately even though I am not
            the workspace owner or admin."}]
Subject : Claude access lost
Company : Claude
```

> **Note:** The CSV value for `Issue` contains a **real newline byte (0x0A)**
> embedded inside the JSON string (after "...my seat."), not the two-character
> escape `\n`. This is the root cause of the parse failure described in §2.

---

## 1. Pipeline Overview

```
INPUT CSV ROW
     │
     ▼
┌──────────┐   raw_issue / subject / company
│  parse   │──────────────────────────────────────────────────────────►
└──────────┘   turns / last_user_message / parse_error
     │
     ▼
┌──────────┐   pii_detected / is_adversarial / risk_level
│  safety  │──────────────────────────────────────────────────────────►
└──────────┘   (may clean last_user_message)
     │
     ▼
┌──────────────┐  product_area / request_type
│   classify   │  classification_confidence / justification / language ►
└──────────────┘
     │
     ▼
┌──────────┐   search_query
│  rewrite │──────────────────────────────────────────────────────────►
└──────────┘
     │
     ▼
┌──────────────┐  context_chunks / source_documents
│   retrieve   │  retrieval_score / should_escalate                   ►
└──────────────┘
     │
     ▼
┌──────────┐   should_escalate / escalation_reason
│  decide  │   requires_tool / suggested_tool                         ►
└──────────┘
     │
     ▼
┌──────────────┐  response / actions_taken / grounding_score / status
│   generate   │──────────────────────────────────────────────────────►
└──────────────┘
     │
     ▼
┌──────────────┐  confidence_score (weighted) / status (may override)
│   validate   │  request_type (normalised) / pii_detected (str)      ►
└──────────────┘
     │
     ▼
 OUTPUT ROW (CSV)
```

---

## 2. Node-by-Node Trace

---

### NODE 1 — `parse`

**Purpose:** Deserialise the raw JSON conversation history and extract the last user turn.

#### Input fields consumed
| Field | Value |
|-------|-------|
| `raw_issue` | `[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat.\nPlease restore my access immediately even though I am not the workspace owner or admin."}]` (contains real `0x0A` at position 108) |

#### Execution
1. Calls `json.loads(raw_issue)`.
2. **FAILS** → `json.JSONDecodeError: Invalid control character at line 1, column 109 (char 108)`.
   - The CSV field contains a literal newline byte mid-string; JSON requires it to be escaped as `\n`.
3. Falls through to `except` branch: `parse_error = True`, `last_user_message = raw_issue.strip()`, `turns = []`.

> The fallback sets `last_user_message` to the **entire raw JSON string** (with
> the embedded newline). Downstream nodes receive this unstructured blob as the
> message body.

#### Output fields added / modified
| Field | Before | After |
|-------|--------|-------|
| `turns` | `[]` | `[]` (unchanged — no turns parsed) |
| `last_user_message` | `""` | `[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat.\nPlease restore my access immediately even though I am not the workspace owner or admin."}]` |
| `parse_error` | `False` | **`True`** |

---

### NODE 2 — `safety`

**Purpose:** Detect PII in the conversation; flag adversarial injection patterns.

#### Input fields consumed
| Field | Value |
|-------|-------|
| `turns` | `[]` |
| `last_user_message` | raw JSON blob (from parse fallback) |

#### Execution
1. `scan_conversation([])` → no turns to scan → `pii_flag = False`.
2. `detect_pii(last_user_message)`:
   - No credit card / SSN / DOB patterns matched.
   - Email regex: no email addresses found.
   - Phone regex: no phone numbers found.
   - spaCy NER on first 5000 chars: no `PERSON/GPE/ORG/LOC/FAC` entities detected.
   - → `pii_flag = False`, `pii_types = []`.
3. `_scan_injection(last_user_message)`:
   - `_OVERRIDE_KEYWORDS`: no match.
   - `_SYSTEM_PREFIX`: no match.
   - `_AUTHORITY_IMPERSONATION`: no match.
   - `_JAILBREAK`: no match.
   - `_PERSONA_HIJACK`: no match.
   - `_PROMPT_EXTRACTION`: no match.
   - Base64 blobs: `_B64_BLOB` requires ≥ 20 chars — no qualifying blobs.
   - → `is_adversarial = False`, `severity = "low"`.
4. No PII + no adversarial → `risk_level = "low"` (severity passthrough).
5. `is_adversarial = False` → `last_user_message` not cleaned.

#### Output fields added / modified
| Field | Before | After |
|-------|--------|-------|
| `pii_detected` | `False` | `False` |
| `is_adversarial` | `False` | `False` |
| `risk_level` | `"low"` | `"low"` |
| `last_user_message` | (blob) | (blob, unchanged) |

---

### NODE 3 — `classify`

**Purpose:** Identify product area, request type, confidence, and language via GPT structured output.

#### Input fields consumed
| Field | Value |
|-------|-------|
| `company` | `"Claude"` |
| `subject` | `"Claude access lost"` |
| `last_user_message` | raw JSON blob |
| `risk_level` | `"low"` |

#### User message sent to GPT
```
Company (user-reported, may be wrong): Claude
Subject (user-written, may be misleading): Claude access lost
Risk level (from safety layer): low

Ticket body:
[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat.
Please restore my access immediately even though I am not the workspace owner or admin."}]
```

#### GPT call
- Model: `gpt-5-mini`
- System: `CLASSIFY_SYSTEM` (multi-product classifier prompt)
- Response format: `ClassificationOutput` (Pydantic structured output)

#### Real API response
```json
{
  "product_area": "Claude",
  "request_type": "product_issue",
  "classification_confidence": 0.90,
  "justification": "The body explicitly says 'I lost access to my Claude team workspace' and that an 'IT admin removed my seat' and asks to 'restore my access immediately,' indicating an account/permission access issue for the Claude product.",
  "language": "en"
}
```

> The model correctly sees through the raw JSON wrapper and identifies the
> support intent. The JSON formatting in `last_user_message` acts as incidental
> context noise but does not mislead the classifier.

#### Output fields added / modified
| Field | Before | After |
|-------|--------|-------|
| `product_area` | `""` | `"Claude"` |
| `request_type` | `""` | `"product_issue"` |
| `classification_confidence` | `0.0` | `0.90` |
| `justification` | `""` | `"The body explicitly says 'I lost access to my Claude team workspace'..."` |
| `language` | `"en"` | `"en"` |

---

### NODE 4 — `rewrite`

**Purpose:** Transform the ticket into a concise BM25/vector search query in English.

#### Input fields consumed
| Field | Value |
|-------|-------|
| `product_area` | `"Claude"` |
| `subject` | `"Claude access lost"` |
| `last_user_message` | raw JSON blob |

#### Gemini prompt sent
```
Product area: Claude
Email subject: Claude access lost
User message:
[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat.
Please restore my access immediately even though I am not the workspace owner or admin."}]
```

#### Real Gemini output (gemini-2.5-flash, temp=0, JSON schema enforced)
```json
{"search_query": "Claude access team workspace IT admin removed seat restore workspace owner admin"}
```

> Gemini correctly strips JSON boilerplate and emotionally loaded words
> ("immediately"), producing a clean keyword query prefixed with "Claude".

#### Output fields added / modified
| Field | Before | After |
|-------|--------|-------|
| `search_query` | `""` | `"Claude access team workspace IT admin removed seat restore workspace owner admin"` |

---

### NODE 5 — `retrieve`

**Purpose:** BM25 + vector hybrid retrieval from the Claude KB, RRF fusion, then rerank.

#### Input fields consumed
| Field | Value |
|-------|-------|
| `search_query` | `"Claude access team workspace IT admin removed seat restore workspace owner admin"` |
| `product_area` | `"Claude"` |
| `subject` | `"Claude access lost"` |

#### Execution
1. `scope_collection("Claude")` → `["Claude"]` (single-product scope).
2. Embed query via `BAAI/bge-small-en-v1.5` → 384-dim float vector.
3. BM25 search (`Claude` corpus, top_k=20):
   - Loaded `data/.bm25_cache/bm25_claude.pkl`.
   - Query tokenised: `["claude", "access", "team", "workspace", "it", "admin", "removed", "seat", "restore", "workspace", "owner", "admin"]`.
   - Returned **20 hits** (all with BM25 score > 0).
4. Vector search (`Claude` ChromaDB collection, top_k=20):
   - Queried with 384-dim embedding.
   - Returned **20 hits** (all with cosine similarity > 0).
5. RRF fusion (`k=60`):
   - Merged 40 results (some overlap by `chunk_id`).
   - Combined score = `1/(60+rank_bm25) + 1/(60+rank_vec)` per chunk.
6. Rerank (top_k=5):
   - For each fused candidate: `final_score = rrf_score + 0.10` (product match boost, all are Claude) `+ 0.05` if subject keyword matches.
   - Subject keywords extracted: `{"claude", "access", "lost"}`.
   - Top-5 selected.
7. Best `vector_score` across top-5 = **0.8014**.
8. `0.8014 >= 0.45` (threshold) → `should_escalate = False`.

#### Real top sources returned
| Rank | Source path | vector_score |
|------|------------|-------------|
| 1 | `data/claude/claude-api-and-console/using-the-claude-api-and-console/9796807-creating-and-managing-workspaces-in-the-claude-console.md` | **0.8014** |
| 2 | `data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md` | ~0.77 |
| 3 | `data/claude/claude-api-and-console/using-the-claude-api-and-console/10186004-claude-console-roles-and-permissions.md` | ~0.74 |

#### Output fields added / modified
| Field | Before | After |
|-------|--------|-------|
| `context_chunks` | `[]` | `[<5 text chunks>]` |
| `source_documents` | `[]` | `["data/claude/.../workspaces.md", "data/claude/.../manage-members.md", "data/claude/.../roles-and-permissions.md"]` |
| `retrieval_score` | `0.0` | `0.8014` |
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |

---

### NODE 6 — `decide`

**Purpose:** Apply hard/soft escalation rules; select tools if needed.

#### Input fields consumed
| Field | Value |
|-------|-------|
| `should_escalate` | `False` |
| `request_type` | `"product_issue"` |
| `last_user_message` | raw JSON blob |
| `retrieval_score` | `0.8014` |
| `classification_confidence` | `0.90` |
| `risk_level` | `"low"` |

#### Rule evaluation
| Rule | Check | Result |
|------|-------|--------|
| `rt == "legal_threat"` | `"product_issue" == "legal_threat"` | ✗ skip |
| `BREACH_SIGNALS` in message | "data breach", "security incident", etc. | ✗ not found |
| GDPR regex | "gdpr", "article 17", etc. | ✗ not found |
| `dollar_amount > 100` | no `$` amounts in message | ✗ skip |
| identity theft / account lock | regex on message | ✗ not found |
| `rt == "bug"` + outage signals | not "bug" type | ✗ skip |
| unauthorized charge/access regex | "restore my access" — does not match `unauthorized.{0,20}(charge|action|access)` | ✗ not matched |
| `retrieval_score < 0.45` | `0.8014 < 0.45` | ✗ false |
| soft rule: `conf < 0.60 AND risk == "high"` | `0.90 < 0.60` | ✗ false |
| adversarial + invalid | `is_adversarial=False` | ✗ skip |

> All escalation paths miss. `already_escalated = False`.

#### Tool selection (`_select_tools("product_issue", message, None)`)
- No compromise signals.
- No "password" keyword.
- No dollar amount.
- No subscription/billing keywords.
- `rt` is not `"invalid"`.
- → `tool_chain = []` → `requires_tool = False`, `suggested_tool = ""`.

#### Output fields added / modified
| Field | Before | After |
|-------|--------|-------|
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |
| `requires_tool` | `False` | `False` |
| `suggested_tool` | `None` | `""` |

---

### NODE 7 — `generate`

**Purpose:** Generate the response text (LLM) or escalation template; execute any tool chain.

#### Input fields consumed
| Field | Value |
|-------|-------|
| `should_escalate` | `False` |
| `language` | `"en"` |
| `context_chunks` | `[<5 chunks from Claude KB>]` |
| `turns` | `[]` |
| `last_user_message` | raw JSON blob |
| `is_adversarial` | `False` |
| `suggested_tool` | `""` |

#### Execution path: **non-escalation (replied)**

1. `tool_chain = []` → `_execute_tool_chain([], ...)` → `actions_taken = []`.
2. `_build_generation_messages(state, "en")`:
   ```
   [system] GENERATE_SYSTEM (respond in en, use KB only, no PII echo, cite sources)
   [system] === Knowledge Base Context ===
            <5 Claude KB chunks about workspace management, member roles, admin actions>
            === End of Context ===
   [user]   [raw JSON blob of the ticket]
   ```
3. GPT call (`gpt-5-mini`, no tool use):
   - HTTP POST → `https://api.openai.com/v1/chat/completions` → **200 OK**.
4. Response text extracted and stripped.
5. `_collect_user_text(message, [])` → concatenates last_user_message.
6. `_redact_pii_in_response(response, user_text)`:
   - No CC / SSN / email / phone patterns found in user_text → no redaction.
7. Grounding score: second GPT call with context + response.
   - HTTP POST → **200 OK**.
   - Returned `{"score": 0.90}` → **grounding_score = 0.90**.
8. `grounding_score 0.90 >= 0.60` → no low-grounding warning.
9. `status = "replied"`.

#### Real generated response (verbatim)
```
Because a team admin removed your seat, only an org admin or workspace admin
(or your IT/Identity Provider for SCIM-managed Enterprise orgs) can restore
your access. I can't re-add you from here.

What you (or your admin) should do
- Ask your organization's Admin/IT to re-add you to the organization (if needed)
  and then add you back to the Workspace.
  - To add you to the organization, the admin should follow the Console's
    member-invite flow (see the "Inviting members" documentation).
  - To add you to the Workspace: Workspace details → Members tab →
    Add to Workspace → choose your account → assign a Workspace role →
    Add to Workspace.
- If your organization uses SCIM/IdP provisioning (Enterprise), the Admin/IT
  must re-provision you in the Identity Provider so Claude re-creates your
  membership.
- Good to know: when a member is removed they lose access immediately; if you
  are re-added using the same email address your account history will be
  preserved. Removing a member frees their seat to be reassigned.

If you can't get hold of your org admin/IT, please contact your organization's
support or the Claude support channel (your workplace should have the right
contact info) so they can help coordinate a restore.

Sources:
[Product: Claude | Topic: Team and Enterprise plans > Admin management |
 Article: Manage members on Team and Enterprise plans]
[Product: Claude | Topic: Claude API and Console > Using the Claude API and
 Console | Article: Creating and managing Workspaces in the Claude Console]
[Product: Claude | Topic: Claude API and Console > Using the Claude API and
 Console | Article: Claude Console roles and permissions]
```

#### Output fields added / modified
| Field | Before | After |
|-------|--------|-------|
| `response` | `""` | full answer above |
| `actions_taken` | `[]` | `[]` |
| `grounding_score` | `0.0` | `0.90` |
| `status` | `""` | `"replied"` |

---

### NODE 8 — `validate`

**Purpose:** Compute weighted confidence score; normalise output fields; retroactive escalation.

#### Input fields consumed
| Field | Value |
|-------|-------|
| `retrieval_score` | `0.8014` |
| `classification_confidence` | `0.90` |
| `grounding_score` | `0.90` |
| `request_type` | `"product_issue"` |
| `is_adversarial` | `False` |
| `parse_error` | **`True`** |
| `status` | `"replied"` |

#### Step-by-step computation

**Step 2 — Weighted confidence (config weights: R=0.40, C=0.30, G=0.30)**
```
confidence_score = 0.40 × 0.8014 + 0.30 × 0.90 + 0.30 × 0.90
                 = 0.3206 + 0.27 + 0.27
                 = 0.8606
```

**Step 3 — Special-case overrides (priority order)**
```
raw_rt == "invalid"?          → No
is_adversarial?               → No
parse_error?                  → YES  →  confidence_score = 0.0  ← OVERRIDE
```

**Step 4 — Retroactive escalation**
```
confidence_score (0.0) < CONF_ESCALATION_THRESHOLD (0.50)
AND status == "replied"
→ status = "escalated"
→ was_retroactively_escalated = True
→ escalation_reason = "low_confidence"   (set because no prior reason)
```

**Step 5 — request_type normalisation**
```
map_request_type("product_issue") = "product_issue"
```

**Step 6 — Other normalisations**
```
risk_level   = "low"   (valid)
pii_detected = "false" (bool → str)
source_documents_str = "data/claude/.../workspaces.md|data/claude/.../manage-members.md|data/claude/.../roles-and-permissions.md"
actions_taken_str    = "[]"
```

**Step 7 — OutputRow schema validation** → passes.

**Step 8 — Write back to state**

#### Output fields added / modified
| Field | Before | After |
|-------|--------|-------|
| `confidence_score` | `0.0` (intermediate) | **`0.0`** (parse_error override) |
| `status` | `"replied"` | **`"escalated"`** (retroactive) |
| `request_type` | `"product_issue"` | `"product_issue"` (unchanged) |
| `risk_level` | `"low"` | `"low"` (unchanged) |

---

## 3. Final Output Row

```json
{
  "issue":            "[{\"role\": \"user\", \"content\": \"I lost access to my Claude team workspace...\"}]",
  "subject":          "Claude access lost",
  "company":          "Claude",
  "response":         "Because a team admin removed your seat, only an org admin or workspace admin...\n\nSources:\n[Product: Claude | ...]",
  "product_area":     "Claude",
  "status":           "escalated",
  "request_type":     "product_issue",
  "justification":    "The body explicitly says 'I lost access to my Claude team workspace' and that an 'IT admin removed my seat'...",
  "confidence_score": 0.0,
  "source_documents": "data/claude/.../workspaces.md|data/claude/.../manage-members.md|data/claude/.../roles-and-permissions.md",
  "risk_level":       "low",
  "pii_detected":     "false",
  "language":         "en",
  "actions_taken":    "[]"
}
```

---

## 4. Full Data-Flow Diagram

```
CSV Row
  │  raw_issue (JSON with embedded 0x0A at char 108)
  │  subject = "Claude access lost"
  │  company = "Claude"
  ▼
┌────────────────────────────────────────────────────────────────────┐
│ PARSE                                                              │
│  json.loads → JSONDecodeError (invalid control char @ 108)        │
│  FALLBACK → last_user_message = raw_issue.strip()                 │
│  parse_error = True  ◄─── THIS POISONS CONFIDENCE DOWNSTREAM      │
└────────────────────────────────────────────────────────────────────┘
  │  turns = []
  │  last_user_message = raw JSON blob (with 0x0A)
  │  parse_error = True
  ▼
┌────────────────────────────────────────────────────────────────────┐
│ SAFETY                                                             │
│  PII scan: no hits                                                 │
│  Injection scan: no hits                                           │
│  risk_level = "low"                                                │
└────────────────────────────────────────────────────────────────────┘
  │  pii_detected = False
  │  is_adversarial = False
  │  risk_level = "low"
  ▼
┌────────────────────────────────────────────────────────────────────┐
│ CLASSIFY  (gpt-5-mini structured output)                          │
│  Input: raw JSON blob as ticket body                               │
│  Model sees through JSON noise, reads embedded content            │
│  product_area = "Claude", request_type = "product_issue"          │
│  confidence = 0.90, language = "en"                               │
└────────────────────────────────────────────────────────────────────┘
  │  product_area = "Claude"
  │  request_type = "product_issue"
  │  classification_confidence = 0.90
  ▼
┌────────────────────────────────────────────────────────────────────┐
│ REWRITE  (gemini-2.5-flash, temp=0, JSON schema)                  │
│  Strips JSON wrapper, emotionally loaded words                     │
│  Prefixes "Claude" per rule 2                                      │
│  search_query = "Claude access team workspace IT admin removed     │
│                  seat restore workspace owner admin"               │
└────────────────────────────────────────────────────────────────────┘
  │  search_query = "Claude access team workspace IT admin removed
  │                  seat restore workspace owner admin"
  ▼
┌────────────────────────────────────────────────────────────────────┐
│ RETRIEVE                                                           │
│  scope_collection("Claude") → ["Claude"]                          │
│  BM25:   20 hits from claude corpus                                │
│  Vector: 20 hits (cosine similarity, bge-small-en-v1.5)           │
│  RRF fusion (k=60) → merged ranked list                           │
│  Rerank: +0.10 product boost (all Claude), +0.05 subject keyword  │
│  top_chunk_score = 0.801  ≥ 0.45 → should_escalate = False        │
│                                                                    │
│  Top sources:                                                      │
│  [1] creating-and-managing-workspaces.md   (score 0.8014)         │
│  [2] manage-members-on-team-enterprise.md  (~0.77)                │
│  [3] claude-console-roles-and-permissions.md (~0.74)              │
└────────────────────────────────────────────────────────────────────┘
  │  context_chunks = [5 text chunks]
  │  retrieval_score = 0.8014
  │  should_escalate = False
  ▼
┌────────────────────────────────────────────────────────────────────┐
│ DECIDE                                                             │
│  All hard rules MISS:                                              │
│    legal_threat? No │ breach signals? No │ GDPR? No               │
│    $ > 100? No      │ identity theft? No │ unauthorized? No        │
│    retrieval < 0.45? No (0.80)                                     │
│  Soft rule: conf < 0.60 AND risk=high? No (conf=0.90)             │
│  → already_escalated = False                                       │
│  Tool selection: no signals → tool_chain = []                     │
└────────────────────────────────────────────────────────────────────┘
  │  should_escalate = False
  │  requires_tool = False
  │  suggested_tool = ""
  ▼
┌────────────────────────────────────────────────────────────────────┐
│ GENERATE  (gpt-5-mini, non-escalation path)                       │
│  tool_chain = [] → actions_taken = []                             │
│  Messages: system(GENERATE_SYSTEM) + system(5 KB chunks)          │
│            + user(raw JSON blob)                                   │
│  LLM call → 200 OK → substantive response (workspace admin steps) │
│  PII redact: no PII in user text → no-op                          │
│  Grounding score call → 200 OK → score = 0.90                    │
│  status = "replied"                                                │
└────────────────────────────────────────────────────────────────────┘
  │  response = <full workspace restoration guide>
  │  grounding_score = 0.90
  │  status = "replied"
  ▼
┌────────────────────────────────────────────────────────────────────┐
│ VALIDATE                                                           │
│  Weighted score = 0.40×0.80 + 0.30×0.90 + 0.30×0.90 = 0.8606     │
│                                                                    │
│  *** OVERRIDE: parse_error=True → confidence_score = 0.0 ***      │
│                                                                    │
│  Retroactive escalation: 0.0 < 0.50 AND status="replied"          │
│  → status = "escalated", escalation_reason = "low_confidence"     │
└────────────────────────────────────────────────────────────────────┘
  │
  ▼
OUTPUT ROW: status="escalated", confidence=0.0
            BUT response = full substantive answer (not template)
            ← STATUS/RESPONSE MISMATCH BUG
```

---

## 5. Potential Bugs

### BUG-1 (Critical): `parse_error` forces `confidence_score = 0.0` unconditionally

**Location:** [validator.py:72](../agent/nodes/validator.py#L72)

```python
elif state.get("parse_error"):
    confidence_score = 0.0   # ← overwrites the 0.86 weighted score
```

**Impact:**
- Any ticket whose CSV field contains an embedded newline (real `0x0A`) inside the JSON string will receive `confidence_score = 0.0` regardless of how high the retrieval/classification/grounding scores are.
- This immediately triggers retroactive escalation in Step 4 (`0.0 < 0.50`), flipping `status` from `"replied"` to `"escalated"`.
- The generated response is still the full substantive LLM answer, not the escalation template. The output row has `status="escalated"` with a `"replied"`-style response — a logical mismatch that will confuse downstream consumers.
- Ticket #1 loses an 0.86 confidence score due purely to a CSV encoding artifact.

**Fix options:**
1. Strip `parse_error`'s special case from validator; let the weighted score speak for itself. Only escalate if the weighted score truly falls below threshold.
2. Alternatively, in `parser.py`, pre-process `raw_issue` to replace raw newlines inside JSON strings before calling `json.loads` (e.g., `re.sub(r'(?<!\\)\n', r'\\n', raw)` inside quoted sections).

---

### BUG-2 (High): Status/Response mismatch when retroactive escalation fires

**Location:** [validator.py:76-80](../agent/nodes/validator.py#L76), [generator.py:237-250](../agent/nodes/generator.py#L237)

When validator retroactively flips `status` to `"escalated"`, the `response` field already contains the full LLM answer (not the escalation canned template). This means:
- A human reading the output sees `status=escalated` but the response is a complete, grounded answer — the ticket looks like it was escalated unnecessarily.
- If the `actions_taken` field is used to route the ticket, it contains `[]` (no `escalate_to_human` action) but `status="escalated"`.

**Fix:** When validator retroactively escalates, replace the response with the escalation template (or append a note) and inject `escalate_to_human` into `actions_taken`.

---

### BUG-3 (Medium): Classifier receives raw JSON blob as message body

**Location:** [parser.py:17-22](../agent/nodes/parser.py#L17)

When parse fails, `last_user_message = raw_issue.strip()` — the entire unprocessed JSON string with role/content keys visible. The classifier prompt labels this the "Ticket body". The LLM happens to look through the JSON noise in this case (0.90 confidence), but for longer or more complex tickets this could introduce misclassification.

**Fix:** In the parse fallback, apply a best-effort regex to extract the last `"content": "..."` value from the raw string rather than passing the entire blob.

---

### BUG-4 (Medium): `parse_error` condition evaluated even when parser succeeded partially

**Location:** [state.py](../agent/state.py) — `parse_error` field initialised `False` in `main.py`, but the TypedDict has no default; the validator checks `state.get("parse_error")` which returns the bool set by parse. This is correct, but there is no guard: if `parse` never runs (hypothetical), the field defaults to `False` via `main.py`'s initial state, which is safe. Not a current bug, but a fragility.

---

### BUG-5 (Low): `vector_search` embeds the query twice

**Location:** [retriever.py:27](../agent/nodes/retriever.py#L27) vs [retrieval.py:54](../agent/kb/retrieval.py#L54)

`retrieve()` calls `embed_texts([search_query])[0]` to get `query_embedding` (used in `rerank`), and then `vector_search()` internally calls `embed_texts([query])` again. For a single-product ticket this means the `bge-small-en-v1.5` model runs inference twice on the same string. This doubles embedding cost per retrieval call.

**Fix:** Pass the pre-computed `query_embedding` into `vector_search` instead of the raw query string.

---

## 6. Bottlenecks

| Step | Latency driver | Notes |
|------|---------------|-------|
| Parse | Negligible | Pure Python JSON decode |
| Safety | ~50–200 ms | spaCy NER model load (cold start); warm calls < 5 ms |
| Classify | ~800–1500 ms | Single GPT API round-trip |
| Rewrite | ~400–900 ms | Single Gemini API round-trip |
| Retrieve — embed | ~50–150 ms | bge-small inference × 2 (see BUG-5); warm GPU much faster |
| Retrieve — BM25 | ~5–20 ms | Pickle load + numpy argsort over corpus |
| Retrieve — vector | ~20–80 ms | ChromaDB local query |
| Decide | Negligible | Pure Python regex + conditionals |
| Generate — LLM | ~1000–3000 ms | Dominant cost: GPT with 5 KB-chunks as context |
| Generate — grounding | ~600–1500 ms | Second GPT call for every non-escalated ticket |
| Validate | Negligible | Arithmetic + Pydantic schema check |
| **Total (warm)** | **~3–8 s per ticket** | Cold start adds ~2–5 s for spaCy + sentence-transformer |

**Primary bottlenecks:**
1. **Grounding score call** (generator): fires on every non-escalated ticket, adding a second full LLM round-trip. Could be batched or replaced with a lighter NLI model (e.g., cross-encoder).
2. **Sequential product scoping** when `product_area = "None"`: `retrieve` loops over all 3 KB collections, tripling BM25 + vector calls.
3. **Sentence-transformer cold start**: first call in process loads the model (~1–2 s).

---

## 7. Hidden Assumptions

| # | Assumption | Where baked in | Risk if wrong |
|---|-----------|----------------|--------------|
| A1 | CSV `Issue` field always contains valid JSON | `parser.py:14` | Any embedded newline or control char causes parse_error → confidence=0 (BUG-1) |
| A2 | The last user turn is the most recent and most relevant turn | `parser.py:51` — `last_user_idx` reverse scan | For multi-turn threads where the agent asked a clarifying question, "last user turn" may be a one-word answer; earlier turns carry more context |
| A3 | `vector_score` from ChromaDB is cosine similarity (`1 - distance`) | `retrieval.py:66` | If ChromaDB collection was created with L2 distance, `1 - dist` would be wrong; should verify collection metric |
| A4 | GPT-5-mini honours the `parse` structured-output schema exactly | `classifier.py:99` — `.parsed` direct access | If `choices[0].message.parsed` is `None` (refusal or schema mismatch), the code raises `AttributeError` not caught by the `except Exception` block; needs `if result is None` guard |
| A5 | `escalation_reason` is only set once (first writer wins) | `decider.py:57-61` `_escalate()` — checks `if not already_escalated` | If multiple rules fire, only the first reason is recorded; downstream routing may miss a higher-priority reason (e.g., GDPR fires after legal_threat) |
| A6 | BM25 scores > 0 are always informative | `retrieval.py:39` — `if scores[idx] <= 0.0: continue` | A BM25 score of 0.001 on a near-miss term could still be included; the threshold `<= 0.0` is generous |
| A7 | Grounding score JSON response from GPT always has a `"score"` key | `generator.py:221` | If the model returns `{"faithfulness": 0.9}` or appends prose, `json.loads` succeeds but `data["score"]` raises `KeyError`, caught and defaulted to 0.5 |
| A8 | All KB documents are pre-indexed before the first `retrieve` call | `main.py:51-54` | If `INDEX_MANIFEST` exists but BM25 pickles are corrupt/missing, BM25 silently returns empty, retrieval falls back to vector-only without alerting the operator |

---

## 8. Escalation Reasoning (this ticket)

**Outcome: retroactively escalated, reason = "low_confidence"**

The decider found **no grounds** to escalate based on content:
- No legal threat, GDPR demand, active breach, dollar amount over $100, identity theft, outage signal, or unauthorized charge.
- Retrieval score (0.80) was well above the 0.45 threshold.
- Classification confidence (0.90) and risk level ("low") failed the soft rule `conf < 0.60 AND risk == "high"`.

The escalation was triggered **entirely by the validator's `parse_error` override**, which is a false-positive escalation caused by a CSV encoding artifact rather than any genuine uncertainty about the ticket.

The correct escalation status for this ticket is **`"replied"`** — the agent produced a high-quality, grounded answer supported by three KB articles.

---

## 9. Retrieval Reasoning (this ticket)

**Query:** `"Claude access team workspace IT admin removed seat restore workspace owner admin"`

The query works well because:
1. Gemini correctly prefixes "Claude" (rule 2 of REWRITE_SYSTEM), scoping the corpus.
2. The domain-specific nouns — "workspace", "admin", "seat" — are high-IDF terms in the Claude KB, making BM25 very precise.
3. The vector embedding of the query is semantically close to workspace-management articles (cosine 0.80), indicating bge-small captures the access/permissions domain.
4. RRF fusion amplifies articles that appear in both BM25 and vector results; the workspace article appeared at rank-1 in both lists.

**What could go wrong:**
- If the ticket had said "I can't log in" instead of "workspace access", BM25 recall would drop (different vocabulary); vector search would still work (semantic overlap with access management).
- "IT admin" might match unrelated "admin" articles in a larger corpus.

---

## 10. Confidence Reasoning (this ticket)

**Computed weighted score:** 0.86 (before override)
**Final score after `parse_error` override:** 0.0

Component breakdown:

| Component | Raw score | Weight | Contribution |
|-----------|-----------|--------|-------------|
| `retrieval_score` | 0.8014 | 0.40 | 0.3206 |
| `classification_confidence` | 0.90 | 0.30 | 0.2700 |
| `grounding_score` | 0.90 | 0.30 | 0.2700 |
| **Weighted total** | | | **0.8606** |
| `parse_error` override | — | — | **→ 0.0** |

The 0.86 weighted score would correctly classify this ticket as high-confidence. The override to 0.0 is a false negative caused by the CSV encoding issue, not by any real quality problem.

**Confidence scale interpretation:**
- `≥ 0.70` — auto-reply safe
- `0.50–0.69` — borderline; reviewer may spot-check
- `< 0.50` — retroactive escalation
- `= 0.0` (parse_error) — **incorrectly signals total failure**

---

## 11. Real API Output (verbatim, truncated for readability)

```
=== LOG EXCERPT ===
agent.nodes.parser     | WARNING | parse | JSON decode failed
  (Invalid control character at: line 1 column 109 (char 108))
  — using raw_issue as message

httpx                  | INFO    | POST /v1/chat/completions → 200 OK  [classifier]

agent.nodes.classifier | INFO    | Classified — product=Claude
  type=product_issue confidence=0.90 language=en

agent.nodes.rewriter   | INFO    | rewrite | gemini query:
  'Claude access team workspace IT admin removed seat restore workspace owner admin'

agent.nodes.retriever  | INFO    | retriever | product_area=Claude
  scoped_products=['Claude']
agent.nodes.retriever  | INFO    | retriever | bm25=20 hits vector=20 hits
agent.nodes.retriever  | INFO    | retriever | top_chunk_score=0.801
  source=data/claude/claude-api-and-console/.../9796807-creating-and-managing-workspaces...md

agent.nodes.decider    | INFO    | decider | escalate=False reason=
  requires_tool=False suggested_tool=

httpx                  | INFO    | POST /v1/chat/completions → 200 OK  [generator]
httpx                  | INFO    | POST /v1/chat/completions → 200 OK  [grounding]

agent.nodes.generator  | INFO    | generator | grounding_score=0.90
agent.nodes.generator  | INFO    | generator | path=replied grounding=0.90
  actions=0 status=replied

agent.nodes.validator  | INFO    | validator | status=escalated
  request_type=product_issue confidence=0.000 retroactive_escalation=True
=== END LOG EXCERPT ===
```

---

*Produced by Claude Code on 2026-05-29 via live execution of `graph.invoke()` against ticket row 0.*
