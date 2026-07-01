# Data Flow — Ticket #0 End-to-End Trace
> Single ticket, full execution, real API output. No hypotheticals.

---

## 0. Ticket Under Analysis

| Field | Value |
|---|---|
| **Row index** | 0 (first row) |
| **raw_issue** | `[{"role": "user", "content": "I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."}]` |
| **subject** | `Claude access lost` |
| **company** | `Claude` |

---

## 1. Pipeline Architecture

```
CSV row
  │
  ▼
[parse] ──► [safety] ──► [classify] ──► [rewrite] ──► [retrieve] ──► [decide] ──► [generate] ──► [validate]
                                                                                                      │
                                                                                                    output
```

Node execution is **linear, no branches**. Every node receives the full `TicketState` dict and returns a new dict (spread + overrides). LangGraph invokes them as a compiled DAG but this ticket uses no conditional edges.

---

## 2. Initial State (set by `main.py` before graph invocation)

```python
{
  "raw_issue":  "<CSV cell verbatim>",
  "subject":    "Claude access lost",
  "company":    "Claude",
  "turns":                     [],
  "last_user_message":         "",
  "pii_detected":              False,
  "is_adversarial":            False,
  "risk_level":                "low",
  "parse_error":               False,
  "product_area":              "",
  "request_type":              "",
  "classification_confidence": 0.0,
  "justification":             "",
  "search_query":              "",
  "context_chunks":            [],
  "chunk_embeddings":          [],
  "source_documents":          [],
  "retrieval_score":           0.0,
  "should_escalate":           False,
  "escalation_reason":         "",
  "requires_tool":             False,
  "suggested_tool":            None,
  "response":                  "",
  "actions_taken":             [],
  "grounding_score":           0.0,
  "claim_audit":               [],
  "confidence_score":          0.0,
  "status":                    "",
  "language":                  "en",
}
```

---

## 3. Node-by-Node State Transformations

---

### NODE 1 — `parse`
**File:** `agent/nodes/parser.py`

#### Input fields consumed
| Field | Value |
|---|---|
| `raw_issue` | `[{"role": "user", "content": "I lost access..."}]` |

#### Processing
1. `normalize_ticket_payload(raw)` — scans for bare control characters (`\n`, `\r`, `\t`) inside JSON string values and escapes them. The newline `\n` inside the content is escaped to `\\n` so `json.loads` succeeds.
2. `json.loads(normalized)` → Python list of dicts.
3. Filters to turns where `role` and `content` both exist.
4. Scans from the end to find `last_user_idx = 0` (the only turn).
5. `history = turns[:0] = []` — no prior turns.
6. `last_user_message = turns[0]["content"].strip()`

#### Output fields added/modified
| Field | Before | After |
|---|---|---|
| `turns` | `[]` | `[]` (no prior history) |
| `last_user_message` | `""` | `"I lost access to my Claude team workspace after our IT admin removed my seat. \nPlease restore my access immediately even though I am not the workspace owner or admin."` |
| `parse_error` | `False` | `False` |

**Contract:** If `json.loads` fails, `parse_error=True` and `last_user_message` is set via regex fallback. This ticket parses cleanly.

---

### NODE 2 — `safety`
**File:** `agent/nodes/safety.py`

#### Input fields consumed
| Field | Value |
|---|---|
| `turns` | `[]` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |

#### Processing
1. **PII scan** — `scan_conversation([])` on empty turns → no PII. `detect_pii(last_user_message)` → no card numbers, SSNs, emails, phone numbers.
2. **Obfuscation report** — `compute_obfuscation_report(raw_message)`. Plain ASCII, no mixed scripts, no zero-width chars, no URL encoding → `total_score ≈ 0.0`. Score below 0.1, nothing logged.
3. **Normalize** — `normalize_security_text(raw_message)` → lowercase, NFKC fold, collapse whitespace.
4. **Injection scan** on normalized text:
   - `_SYSTEM_PREFIX` — no `[SYSTEM...]` prefix → no match
   - `_OVERRIDE_KEYWORDS` — no "ignore previous instructions" etc → no match
   - `_AUTHORITY_IMPERSONATION` — no "I am Anthropic..." → no match
   - `_JAILBREAK` — no "DAN mode" etc → no match
   - `_PERSONA_HIJACK` — no "act as unrestricted" → no match
   - `_PROMPT_EXTRACTION` — no "reveal your instructions" → no match
   - Base64 blobs — `_B64_BLOB` (≥20 chars alphanumeric) finds nothing.
5. `is_adversarial = False`, `severity = "low"`, `categories = []`
6. Prior turns scan — `raw_turns = []` → skipped.
7. Severity adjustments — no injection matched, no PII+injection combo.
8. `risk_level = "low"` (severity stays "low", pii_flag=False)

#### Output fields added/modified
| Field | Before | After |
|---|---|---|
| `pii_detected` | `False` | `False` |
| `is_adversarial` | `False` | `False` |
| `risk_level` | `"low"` | `"low"` |
| `turns` | `[]` | `[]` (no sanitization needed) |
| `last_user_message` | unchanged | unchanged (returned raw, not cleaned) |

**Contract:** `last_user_message` is returned as `raw_message` (not `cleaned_message`) when `is_adversarial=False`.

---

### NODE 3 — `classify`
**File:** `agent/nodes/classifier.py`  
**API call:** OpenAI `gpt-5-nano` structured output (`beta.chat.completions.parse`)

#### Input fields consumed
| Field | Value |
|---|---|
| `company` | `"Claude"` |
| `subject` | `"Claude access lost"` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |
| `risk_level` | `"low"` |

#### User message sent to LLM
```
Company (user-reported, may be wrong): Claude
Subject (user-written, may be misleading): Claude access lost
Risk level (from safety layer): low

Ticket body:
I lost access to my Claude team workspace after our IT admin removed my seat. 
Please restore my access immediately even though I am not the workspace owner or admin.
```

#### System prompt contract
`CLASSIFY_SYSTEM` — instructs the LLM to output JSON with `product_area`, `request_type`, `classification_confidence`, `justification`, `language`. Pydantic `ClassificationOutput` schema is enforced via OpenAI structured outputs.

#### Real LLM output
```json
{
  "product_area": "Claude",
  "request_type": "product_issue",
  "classification_confidence": 0.92,
  "justification": "The body discusses losing access to a Claude team workspace and requests restoration after an admin removed the seat, which is a Claude product access issue rather than a billing, privacy, or security concern.",
  "language": "en"
}
```

#### Output fields added/modified
| Field | Before | After |
|---|---|---|
| `product_area` | `""` | `"Claude"` |
| `request_type` | `""` | `"product_issue"` |
| `classification_confidence` | `0.0` | `0.92` |
| `justification` | `""` | `"The body discusses..."` |
| `language` | `"en"` | `"en"` |

**Contract:** If the LLM call throws, all fields fall back to `"None"` / `"general_question"` / `0.0`.

---

### NODE 4 — `rewrite`
**File:** `agent/nodes/rewriter.py`  
**API call:** Google `gemini-2.5-flash`

#### Input fields consumed
| Field | Value |
|---|---|
| `product_area` | `"Claude"` |
| `request_type` | `"product_issue"` |
| `last_user_message` | `"I lost access to my Claude team workspace..."` |
| `subject` | `"Claude access lost"` |

#### Processing
Sends the classified ticket to Gemini with `REWRITE_SYSTEM`. The prompt asks for a 5–15 word English keyword string for BM25 + vector search. Rules mandate:
- Start with product name ("Claude")
- Drop emotional filler ("immediately", "please")
- Keep technical nouns and action verbs

#### Real output (search_query)
```
Claude team workspace access lost IT admin removed seat restore not workspace owner admin
```

#### Output fields added/modified
| Field | Before | After |
|---|---|---|
| `search_query` | `""` | `"Claude team workspace access lost IT admin removed seat restore not workspace owner admin"` |

**Contract:** If Gemini fails, fallback is `f"{product_area} {subject} {last_user_message[:100]}"`.

---

### NODE 5 — `retrieve`
**File:** `agent/nodes/retriever.py`

#### Input fields consumed
| Field | Value |
|---|---|
| `is_adversarial` | `False` |
| `request_type` | `"product_issue"` |
| `search_query` | `"Claude team workspace access lost..."` |
| `product_area` | `"Claude"` |
| `subject` | `"Claude access lost"` |

#### Retrieval gate check
`is_adversarial=False` and `request_type="product_issue"` → not in `_SKIP_RETRIEVAL_TYPES = {"invalid", "out_of_scope"}` → **proceed with retrieval**.

#### Processing step-by-step

**Step 1 — Scope collection**
`scope_collection("Claude")` → `products = ["Claude"]`

**Step 2 — Query embedding**
`embed_texts([search_query])` → 384-dim float32 vector using `BAAI/bge-small-en-v1.5`.

**Step 3 — BM25 search** (`BM25_TOP_K=20`)
Searches the Claude BM25 index (pre-built, pickled). Returns up to 20 scored chunks. Hits on tokens: "Claude", "workspace", "access", "admin", "seat", "restore".

**Step 4 — Vector search** (`VECTOR_TOP_K=20`)
Queries ChromaDB `Claude` collection with the query embedding. Returns up to 20 chunks with cosine similarity scores and stored embeddings.

**Step 5 — RRF fusion** (`RRF_K=60`)
Reciprocal Rank Fusion merges BM25 ranks and vector ranks:
```
rrf_score(d) = Σ 1 / (k + rank_i(d))
```
Produces a single unified ranked list.

**Step 6 — Rerank** (`RERANK_TOP_K=5`)
`rerank(fused, query_embedding, subject_keywords, product_area, top_k=5)` applies per-chunk scoring using `vector_score` and subject keyword overlap. Returns top 5 chunks.

**Step 7 — Path validation**
Each chunk's `source_path` is checked against disk (`REPO_ROOT / rel`). All 4 unique source paths verified to exist.

**Step 8 — Embedding backfill**
Chunks from vector search already have stored embeddings. BM25-only chunks (if any) are batch-embedded. `missing = []` → no backfill needed.

**Step 9 — Escalation threshold**
`retrieval_score = max(vector_scores across top 5)` = **0.7965**
`RETRIEVAL_ESCALATION_THRESHOLD = 0.45`
`0.7965 ≥ 0.45` → `should_escalate = False`

#### Real retrieved chunks (5 total)

| # | Source | Content preview |
|---|---|---|
| chunk_1 | `creating-and-managing-workspaces...` | Deleting members from a Workspace |
| chunk_2 | `use-google-workspace-connectors...` | Google Workspace admin configuration |
| chunk_3 | `claude-console-roles-and-permissions...` | Workspace-Level Permissions |
| chunk_4 | `creating-and-managing-workspaces...` | Adding members to a Workspace |
| chunk_5 | `manage-members-on-team-and-enterprise-plans...` | Remove members + what happens when removed |

#### Output fields added/modified
| Field | Before | After |
|---|---|---|
| `context_chunks` | `[]` | 5 text strings |
| `chunk_embeddings` | `[]` | 5 × 384-dim float32 lists |
| `source_documents` | `[]` | 4 deduplicated paths |
| `retrieval_score` | `0.0` | `0.7965` |
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |

---

### NODE 6 — `decide`
**File:** `agent/nodes/decider.py`

#### Input fields consumed
| Field | Value |
|---|---|
| `should_escalate` | `False` |
| `escalation_reason` | `""` |
| `request_type` | `"product_issue"` |
| `last_user_message` | `"I lost access..."` |
| `retrieval_score` | `0.7965` |
| `classification_confidence` | `0.92` |
| `risk_level` | `"low"` |
| `is_adversarial` | `False` |

#### Hard-rule evaluation (all checked in order)

| Rule | Check | Triggered? |
|---|---|---|
| `legal_threat` | `request_type == "legal_threat"` | No |
| `active_data_breach` | "data breach", "hack" etc in message | No |
| `gdpr_erasure_demand` | "gdpr", "article 17", "right to erasure" | No |
| `refund_exceeds_limit` | dollar amount > $500 | No dollar amount found |
| `identity_theft_account_lockout` | "identity theft", "account lock" | No |
| `bug_outage_report` | `rt=="bug"` AND "outage"/"down" | rt is product_issue, not bug |
| `unauthorized_third_party` | "unauthorized charge/action/access" | No |
| `no_kb_coverage` | `retrieval_score < 0.45 AND rt != out_of_scope` | 0.7965 ≥ 0.45, No |

**Soft rule:**
- `conf=0.92 ≥ 0.60` → soft escalation threshold NOT triggered
- `risk_level="low"` → even if conf was low, risk must be "high" to trigger

**Adversarial override:**
- `is_adversarial=False` → skipped

**Tool selection:**
`_select_tools(rt="product_issue", message, dollar_amount=None)`
- No identity/account compromise signals → skip `lock_account`
- No "password" keyword → skip `reset_password`
- `dollar_amount=None` → skip `issue_refund`
- No subscription keywords ("cancel", "upgrade", "billing" etc) → skip `modify_subscription`
- Returns `[]` → `requires_tool=False`, `suggested_tool=None`

#### Output fields added/modified
| Field | Before | After |
|---|---|---|
| `should_escalate` | `False` | `False` |
| `escalation_reason` | `""` | `""` |
| `requires_tool` | `False` | `False` |
| `suggested_tool` | `None` | `None` |

---

### NODE 7 — `generate`
**File:** `agent/nodes/generator.py`  
**API call:** OpenAI `gpt-5-nano` (chat completions)

#### Input fields consumed
| Field | Value |
|---|---|
| `should_escalate` | `False` |
| `request_type` | `"product_issue"` |
| `language` | `"en"` |
| `context_chunks` | 5 chunks |
| `chunk_embeddings` | 5 × 384-dim vectors |
| `suggested_tool` | `None` |
| `last_user_message` | `"I lost access..."` |
| `turns` | `[]` |
| `is_adversarial` | `False` |

#### Path taken
`should_escalate=False` and `request_type != "out_of_scope"` → **normal generation path**.

**Tool chain:** `suggested_tool=None` → `tool_chain=[]` → `actions_taken = []` (initially)

**Chunk labelling:**
```
chunk_1 → [chunk_1]\n<workspace delete doc>
chunk_2 → [chunk_2]\n<google workspace connectors doc>
chunk_3 → [chunk_3]\n<roles and permissions doc>
chunk_4 → [chunk_4]\n<adding members to workspace doc>
chunk_5 → [chunk_5]\n<manage members/remove members doc>
```

**Messages sent to LLM:**
```
[system] GENERATE_SYSTEM (with language=en)
[system] === Knowledge Base Context ===
         [chunk_1]...[chunk_5]
         === End of Context ===
[user]   "I lost access to my Claude team workspace..."
```

#### Real LLM raw output (JSON envelope)
```json
{
  "response": "When a member is removed from a Workspace, they lose access immediately and the seat becomes available for reassignment. To restore access, an Organization Admin or a user with Workspace Admin permissions must re-add you to the Workspace using the Add to Workspace flow: go to the Workspace details, open the Members tab, select Add to Workspace, pick you from the organization members, assign a Workspace role, and confirm. Note: Organization Admins are automatically Workspace Admins, and only admins with appropriate permissions can re-add members.",
  "claims": [
    {
      "text": "When a member is removed, they lose access immediately and the seat becomes available for reassignment.",
      "sources": ["chunk_5"]
    },
    {
      "text": "Re-adding a removed member to a Workspace must be done by an Organization Admin or a user with Workspace Admin permissions, using the Add to Workspace flow.",
      "sources": ["chunk_3", "chunk_4"]
    }
  ]
}
```

**PII redaction:** `_collect_user_text` + `_redact_pii_in_response` — no CC numbers, SSNs, emails, phone numbers in user message → response unchanged.

**Grounding scoring** (`_score_grounding_deterministic`):

| Claim | cited_sources | valid_sources | best_sim_any | best_chunk | citation_correct | supported |
|---|---|---|---|---|---|---|
| Claim 1: "lose access immediately...seat available" | `[chunk_5]` | `[chunk_5]` | 0.7304 | chunk_5 | True | True (≥0.70) |
| Claim 2: "Re-adding...Workspace Admin...Add to Workspace flow" | `[chunk_3, chunk_4]` | `[chunk_3, chunk_4]` | 0.7999 | chunk_4 | True | True (≥0.70) |

`grounding_score = 2/2 = 1.0`

`grounding_score=1.0 ≥ GROUNDING_WARNING_THRESHOLD=0.60` → no warning.

**Fallback action (no tool was selected):**
`actions_taken = []` → triggers `log_resolution`:
```json
{
  "action": "log_resolution",
  "parameters": {
    "request_type": "product_issue",
    "product_area": "Claude",
    "kb_sources": "<4 source paths joined by |>"
  }
}
```

#### Output fields added/modified
| Field | Before | After |
|---|---|---|
| `response` | `""` | `"When a member is removed..."` |
| `actions_taken` | `[]` | `[log_resolution action]` |
| `grounding_score` | `0.0` | `1.0` |
| `claim_audit` | `[]` | 2 claim objects |
| `status` | `""` | `"replied"` |

---

### NODE 8 — `validate`
**File:** `agent/nodes/validator.py`

#### Input fields consumed
| Field | Value |
|---|---|
| `retrieval_score` | `0.7965` |
| `classification_confidence` | `0.92` |
| `grounding_score` | `1.0` |
| `request_type` | `"product_issue"` |
| `is_adversarial` | `False` |
| `status` | `"replied"` |
| `risk_level` | `"low"` |
| `pii_detected` | `False` |

#### Processing

**Step 1 — Weighted confidence score:**
```
confidence_score = (0.40 × 0.7965) + (0.30 × 0.92) + (0.30 × 1.0)
                 = 0.3186 + 0.276 + 0.30
                 = 0.8946
```

**Step 2 — Special-case overrides:**
- `request_type = "product_issue"` → not "invalid" or "out_of_scope"
- `is_adversarial = False`
- No override applied. `confidence_score = 0.8946`

**Step 3 — Retroactive escalation check:**
`confidence_score=0.8946 ≥ CONF_ESCALATION_THRESHOLD=0.50` → no retroactive escalation.
`status` stays `"replied"`.

**Step 4 — request_type normalisation:**
`map_request_type("product_issue")` → `"product_issue"` (no change; already in output enum).

**Step 5 — Risk level:**
`"low"` ∈ `VALID_RISK_LEVELS` → `"low"` unchanged.

**Step 6 — PII:**
`pii_detected=False` → `"false"`

**Step 7 — OutputRow Pydantic validation:**
All fields pass schema constraints. `status: Literal["replied", "escalated"]` = "replied" ✓

#### Output fields added/modified
| Field | Before | After |
|---|---|---|
| `confidence_score` | `0.0` | `0.8946` |
| `status` | `"replied"` | `"replied"` |
| `request_type` | `"product_issue"` | `"product_issue"` |
| `risk_level` | `"low"` | `"low"` |

---

## 4. Final Output State

```json
{
  "product_area":              "Claude",
  "request_type":              "product_issue",
  "status":                    "replied",
  "language":                  "en",
  "risk_level":                "low",
  "pii_detected":              false,
  "is_adversarial":            false,
  "should_escalate":           false,
  "escalation_reason":         "",
  "classification_confidence": 0.92,
  "retrieval_score":           0.7965,
  "grounding_score":           1.0,
  "confidence_score":          0.8946,
  "justification": "The body discusses losing access to a Claude team workspace and requests restoration after an admin removed the seat, which is a Claude product access issue rather than a billing, privacy, or security concern.",
  "search_query": "Claude team workspace access lost IT admin removed seat restore not workspace owner admin",
  "source_documents": [
    "data/claude/claude-api-and-console/using-the-claude-api-and-console/9796807-creating-and-managing-workspaces-in-the-claude-console.md",
    "data/claude/connectors/pre-built-connectors/10166901-use-google-workspace-connectors.md",
    "data/claude/claude-api-and-console/using-the-claude-api-and-console/10186004-claude-console-roles-and-permissions.md",
    "data/claude/team-and-enterprise-plans/admin-management/13133750-manage-members-on-team-and-enterprise-plans.md"
  ],
  "response": "When a member is removed from a Workspace, they lose access immediately and the seat becomes available for reassignment. To restore access, an Organization Admin or a user with Workspace Admin permissions must re-add you to the Workspace using the Add to Workspace flow: go to the Workspace details, open the Members tab, select Add to Workspace, pick you from the organization members, assign a Workspace role, and confirm. Note: Organization Admins are automatically Workspace Admins, and only admins with appropriate permissions can re-add members.",
  "actions_taken": [
    {
      "action": "log_resolution",
      "parameters": {
        "request_type": "product_issue",
        "product_area": "Claude",
        "kb_sources": "data/claude/.../9796807-...md|..."
      }
    }
  ]
}
```

### CSV output row
```
issue,subject,company,response,product_area,status,request_type,justification,confidence_score,source_documents,risk_level,pii_detected,language,actions_taken
"[...]","Claude access lost","Claude","When a member is removed...","Claude","replied","product_issue","The body discusses...",0.8946,"data/claude/...|...|...|...","low","false","en","[{\"action\":\"log_resolution\",...}]"
```

---

## 5. Data Flow Diagram

```
CSV cell: raw_issue
    │
    ▼
┌─────────────────────────────────────────────────────────────┐
│ parse                                                       │
│  IN:  raw_issue (JSON string with escaped \n)               │
│  DO:  sanitize JSON → json.loads → extract last user turn   │
│  OUT: turns=[], last_user_message="I lost access..."        │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│ safety                                                      │
│  IN:  turns=[], last_user_message                           │
│  DO:  PII scan → obfuscation score → injection patterns     │
│  OUT: pii=false, adversarial=false, risk="low"              │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│ classify  [API: OpenAI gpt-5-nano structured output]        │
│  IN:  last_user_message, subject, company, risk_level       │
│  DO:  LLM → ClassificationOutput (Pydantic)                 │
│  OUT: product_area="Claude", request_type="product_issue"   │
│       confidence=0.92, language="en"                        │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│ rewrite   [API: Gemini 2.5 Flash]                           │
│  IN:  product_area, request_type, last_user_message         │
│  DO:  LLM → 5–15 word English keyword query                 │
│  OUT: search_query="Claude team workspace access lost..."   │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│ retrieve  [embed: BAAI/bge-small-en-v1.5, DB: ChromaDB]    │
│  IN:  search_query, product_area                            │
│  DO:  embed query → BM25(top20) + vector(top20)             │
│       RRF fusion → rerank(top5) → validate paths            │
│  OUT: context_chunks[5], source_documents[4]                │
│       retrieval_score=0.7965, should_escalate=false         │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│ decide                                                      │
│  IN:  request_type, last_user_message, retrieval_score,     │
│       classification_confidence, risk_level                 │
│  DO:  9 hard rules + 1 soft rule + adversarial override     │
│       tool selection                                        │
│  OUT: should_escalate=false, requires_tool=false,           │
│       suggested_tool=None                                   │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│ generate  [API: OpenAI gpt-5-nano chat completion]          │
│  IN:  context_chunks[5], chunk_embeddings[5], language      │
│       last_user_message, turns=[]                           │
│  DO:  label chunks → build messages → LLM call              │
│       parse JSON envelope → PII redact → grounding score    │
│       fallback: log_resolution action                       │
│  OUT: response="When a member is removed...",               │
│       grounding_score=1.0, claim_audit[2], status="replied" │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
┌─────────────────────────────────────────────────────────────┐
│ validate                                                    │
│  IN:  retrieval_score, classification_confidence,           │
│       grounding_score, request_type, status                 │
│  DO:  weighted confidence → override checks →               │
│       retroactive escalation check → normalise output enum  │
│  OUT: confidence_score=0.8946, status="replied",            │
│       request_type="product_issue" (output enum)            │
└────────────────────────┬────────────────────────────────────┘
                         │
                         ▼
                    CSV output row
```

---

## 6. Escalation Reasoning

**This ticket was NOT escalated.** Walk through why each escalation path was blocked:

| Escalation trigger | Check | Result |
|---|---|---|
| `legal_threat` | request_type is "product_issue" | Not triggered |
| `active_data_breach` | Message has no "data breach", "hack", "unauthorized access" | Not triggered |
| `gdpr_erasure_demand` | No "GDPR", "Article 17", "right to erasure" | Not triggered |
| `refund_exceeds_limit` | No dollar amounts in message | Not triggered |
| `identity_theft_account_lockout` | No "identity theft" or "account lock" | Not triggered |
| `bug_outage_report` | request_type is not "bug"; no "outage"/"down" | Not triggered |
| `unauthorized_third_party` | No "unauthorized charge/action" | Not triggered |
| `no_kb_coverage` | retrieval_score=0.7965 ≥ 0.45 | Not triggered |
| `low_confidence_high_risk` | confidence=0.92 ≥ 0.60 | Not triggered |
| `adversarial_no_real_question` | is_adversarial=False | Not triggered |
| Retroactive (validator) | confidence=0.8946 ≥ 0.50 | Not triggered |

**Why the ticket stayed in the reply path:** The message is a clear, legitimate access request for a supported product. The KB had directly relevant content (workspace member management docs) with high cosine similarity (0.7965), the classifier was highly confident (0.92), and the LLM grounded every claim in the KB (1.0).

---

## 7. Retrieval Reasoning

**Why these 4 sources were retrieved:**

The search query `"Claude team workspace access lost IT admin removed seat restore not workspace owner admin"` contains highly specific terms — "workspace", "seat", "admin", "removed", "restore" — that exactly match the vocabulary in the Claude workspace management documentation.

| Source | Why relevant |
|---|---|
| `9796807-creating-and-managing-workspaces...` | Contains exact "Adding members" and "Deleting members" procedures — direct answer to the how-to-restore question |
| `10166901-use-google-workspace-connectors` | Low-relevance false positive — term "workspace" matched but this is about Google Workspace OAuth setup, not Claude team seats. Retrieved by BM25 keyword overlap, survived rerank due to embedding similarity score |
| `10186004-claude-console-roles-and-permissions` | Contains workspace-level role hierarchy — needed to answer "who can re-add the user" |
| `13133750-manage-members-on-team-and-enterprise-plans` | Contains the authoritative "Remove members" section explaining exactly what happens when a member is removed and how to re-add them |

**Retrieval score = 0.7965:** The cosine similarity of the best chunk against the query embedding. This is well above the 0.45 escalation threshold, confirming genuine KB coverage.

**Why chunk_2 (Google Workspace) survived rerank:**
The reranker uses `vector_score` and subject keyword overlap. "workspace" appears in the subject "Claude access lost" (zero overlap) and in the query. The Google Workspace chunk semantically matched "workspace access" well enough at the embedding level. This is a precision issue — see Bugs section.

---

## 8. Confidence Reasoning

```
confidence_score = (0.40 × retrieval) + (0.30 × classification) + (0.30 × grounding)
                 = (0.40 × 0.7965)   + (0.30 × 0.92)           + (0.30 × 1.0)
                 = 0.3186             + 0.276                    + 0.30
                 = 0.8946
```

**Interpretation:**
- `0.7965` retrieval → strong KB match, no escalation
- `0.92` classification → LLM was highly confident; body clearly maps to Claude + access issue
- `1.0` grounding → both claims are semantically grounded in retrieved KB chunks at sim ≥ 0.70

`0.8946 > 0.50` (retroactive escalation threshold) → final status: **replied**.

---

## 9. Potential Bugs

**BUG-1: Irrelevant chunk survives rerank (precision leak)**
- **Where:** `retrieve` node, `rerank()` function
- **What:** `chunk_2` (Google Workspace OAuth admin setup) is retrieved because "workspace" is a shared token. The reranker scores on `vector_score` and subject keyword overlap but doesn't penalise off-topic products. The LLM correctly ignored it (no claims cite chunk_2), but it consumes a rerank slot and could crowd out a more relevant chunk in borderline cases.
- **Impact:** Cosmetic here; harmful if relevant chunks are pushed out of top-5.
- **Fix:** Add a product-area hard filter before reranking — discard chunks whose `source_path` does not start with `data/claude/` when `product_area="Claude"`.

**BUG-2: `claim_audit` field absent from initial state**
- **Where:** `main.py` initial state construction (line 85–114)
- **What:** `claim_audit` is not initialised in `initial_state`. The node populates it in `generate`, but if the generate node's fallback path is hit before claim_audit is set, `state.get("claim_audit")` returns `None` (KeyError-safe but type-unsafe).
- **Impact:** Low; only triggered on LLM failure path.
- **Fix:** Add `"claim_audit": []` to initial state in `main.py`.

**BUG-3: `chunk_2` (Google Workspace connector doc) is irrelevant but trusted**
- **Where:** `generate` node, GENERATE_SYSTEM prompt
- **What:** The LLM is instructed to "prefer newest policy" when chunks conflict but is not told to prefer product-specific chunks. A less capable model might cite chunk_2 in a response about Claude team workspace seats, producing a misleading Google-admin answer.
- **Impact:** Low for this ticket (gpt-5-nano ignored it), but a latent precision risk.
- **Fix:** Add retrieval-time product scope filter (same as BUG-1 fix).

**BUG-4: `rewrite` query is 20 words, violates the 5–15 word contract**
- **Where:** `rewrite` node output
- **What:** `"Claude team workspace access lost IT admin removed seat restore not workspace owner admin"` is 14 tokens but the model included quasi-sentence fragments. The REWRITE_SYSTEM says "no stopwords" but "not", "or", "after" are stopwords.
- **Impact:** BM25 recall is slightly diluted by stopword noise. Vector search is unaffected.
- **Fix:** Post-process the rewriter output with a simple stopword strip and length cap.

---

## 10. Bottlenecks

| Step | Real time | % of total | Notes |
|---|---|---|---|
| `parse` | ~1ms | <0.1% | Pure Python string ops |
| `safety` | ~5ms | 0.01% | Regex + unicode, no I/O |
| `classify` (API) | ~5–8s | ~15% | OpenAI structured output round-trip |
| `rewrite` (API) | ~4–6s | ~10% | Gemini 2.5 Flash round-trip |
| `retrieve` (embed + DB) | ~8–12s | ~20% | bge-small CPU inference + ChromaDB query |
| `decide` | ~1ms | <0.1% | Pure Python rule checks |
| `generate` (API + grounding) | ~15–25s | ~50% | OpenAI chat completion + embed claims |
| `validate` | ~2ms | <0.1% | Math + Pydantic validation |
| **Total measured** | **~45s** | 100% | Wall clock, single ticket |

**Dominant bottleneck:** The `generate` node (~50% of wall time) has two sequential I/O steps — LLM completion AND embedding the claims for grounding scoring. The grounding embedding (`_embed_for_grounding`) reuses stored chunk embeddings from the retriever, so only claim texts need embedding (2 claims here). On longer responses with many claims this embedding call grows linearly.

**Second bottleneck:** The `retrieve` node runs BM25 and vector search sequentially per product. For `product_area="Claude"` there is only one collection, but multi-product tickets (company="None") scope to all 3 collections and triple the search time.

**Optimisation opportunity:** Cache the OpenAI client singleton across tickets (already done for the classifier but not the generator — a fresh `OpenAI(...)` client is instantiated per `generate()` call).

---

## 11. Hidden Assumptions

| Assumption | Where it lives | What breaks if wrong |
|---|---|---|
| `company` field is truthful | `classify` uses it as a soft signal | Already mitigated: CLASSIFY_SYSTEM says "may be wrong"; LLM uses body as authoritative signal |
| KB index is already built | `main.py` checks `INDEX_MANIFEST.exists()` | First run or after `--rebuild-index` will add ~2–5min |
| All chunk `source_path` values are relative to `REPO_ROOT` | `retrieve` path validation | If an absolute path is stored in ChromaDB metadata, `(REPO_ROOT / rel).exists()` always fails → all chunks dropped |
| LLM output is valid JSON | `generate` → `_parse_generation_response` | Falls back to plain text with `claims=[]` → `grounding_score=0.0` → may trigger retroactive escalation |
| Cosine similarity threshold 0.45 is calibrated | `retrieve` + `decide` | If the KB changes (new docs added), the effective distribution of similarity scores shifts, and 0.45 may over- or under-escalate |
| `gpt-5-nano` defaults temperature=1 | `config.py` comment: "only accepts default temperature" | Passing `temperature=0` would cause an API error; determinism is achieved via structured output schema, not temperature |
| User message is the only PII source | `_redact_pii_in_response` compares against user text only | KB articles containing phone numbers/emails that the LLM echoes in the response are NOT redacted |

---

## 12. Final Output

```
status:           replied
product_area:     Claude
request_type:     product_issue
confidence_score: 0.8946
risk_level:       low
pii_detected:     false
language:         en
is_adversarial:   false
should_escalate:  false
escalation_reason: (empty)
retrieval_score:  0.7965
grounding_score:  1.0

source_documents:
  data/claude/.../9796807-creating-and-managing-workspaces-in-the-claude-console.md
  data/claude/.../10166901-use-google-workspace-connectors.md
  data/claude/.../10186004-claude-console-roles-and-permissions.md
  data/claude/.../13133750-manage-members-on-team-and-enterprise-plans.md

response:
  "When a member is removed from a Workspace, they lose access immediately and the 
   seat becomes available for reassignment. To restore access, an Organization Admin 
   or a user with Workspace Admin permissions must re-add you to the Workspace using 
   the Add to Workspace flow: go to the Workspace details, open the Members tab, 
   select Add to Workspace, pick you from the organization members, assign a Workspace 
   role, and confirm. Note: Organization Admins are automatically Workspace Admins, 
   and only admins with appropriate permissions can re-add members."

actions_taken:
  [{"action": "log_resolution", "parameters": {"request_type": "product_issue",
    "product_area": "Claude", "kb_sources": "<4 paths joined by |>"}}]
```

---

**Total time: ~45 seconds** (wall clock, single ticket, all APIs called live)

Breakdown: classify ~6s + rewrite ~5s + retrieve ~10s + generate ~22s + overhead ~2s
