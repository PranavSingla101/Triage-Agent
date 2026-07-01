# Phase 8 — Decision Engine Node (`decider.py`)

**File:** `code/agent/nodes/decider.py`  
**State fields read:** `request_type`, `risk_level`, `classification_confidence`, `retrieval_score`, `should_escalate`, `escalation_reason`, `last_user_message`, `is_adversarial`  
**State fields written:** `should_escalate`, `escalation_reason`, `requires_tool`, `suggested_tool`

---

## Overview

The Decision Engine sits between retrieval and generation. It answers two questions:

1. **Escalate or reply?** — Apply hard rules first, then soft rules. The retriever may have already set `should_escalate = True`; the decider must **not override** a prior escalation, only add new ones.
2. **Which tool(s) to invoke?** — If replying, select the correct tool chain from `internal_tools.json`. If escalating, always select `escalate_to_human`.

---

## Step-by-Step Implementation

### Step 8.0 — File skeleton

Create `code/agent/nodes/decider.py` with:

```python
import logging, re
from agent.state import TicketState

logger = logging.getLogger(__name__)

def decide(state: TicketState) -> TicketState:
    ...
```

Register it in `code/agent/graph.py` — replace the existing stub call (if any) with the real import.

---

### Step 8.1 — Preserve prior escalation from retriever

**Rule:** If `state["should_escalate"]` is already `True` (set by retriever's quality gate), do **not** clear it. All further checks only add escalations, never remove them.

```python
already_escalated   = state.get("should_escalate", False)
escalation_reason   = state.get("escalation_reason", "")
```

Start with these as the running mutable values. All subsequent rules call a helper:

```python
def _escalate(reason: str):
    nonlocal already_escalated, escalation_reason
    already_escalated = True
    escalation_reason = reason   # first triggering rule wins
```

---

### Step 8.2 — Dollar-amount extractor (needed by hard rules)

Parse the ticket body **before** applying any rules, because `refund > $500` is a hard escalation trigger.

```python
def _parse_dollar_amount(text: str) -> float | None:
    """
    Matches:
      - $200, $1,200, $1200.50
      - 'two hundred dollars', 'five hundred' (word form — basic)
    Returns the largest amount found, or None.
    """
    amounts: list[float] = []

    # Numeric form
    for m in re.finditer(r'\$\s*([\d,]+(?:\.\d{1,2})?)', text):
        amounts.append(float(m.group(1).replace(',', '')))

    # Word form — only handle common thresholds relevant to the $500 rule
    word_map = {
        r'\bfive\s+hundred\b': 500,
        r'\bsix\s+hundred\b':  600,
        r'\bone\s+thousand\b': 1000,
    }
    for pattern, value in word_map.items():
        if re.search(pattern, text, re.IGNORECASE):
            amounts.append(float(value))

    return max(amounts) if amounts else None
```

Call once at node entry:

```python
message      = state.get("last_user_message", "") or ""
dollar_amount = _parse_dollar_amount(message)
```

---

### Step 8.3 — Hard escalation rule table

Apply in order. First match sets `escalation_reason` and the node continues (does not short-circuit) so all rules are evaluated for logging purposes, but only the first match is stored.

| # | Condition | `escalation_reason` value |
|---|-----------|--------------------------|
| H1 | `request_type == "legal_threat"` | `"legal_threat"` |
| H2 | Active data breach signal: message contains any of `["data breach", "security incident", "unauthorized access", "account compromised", "hack"]` (case-insensitive) | `"active_data_breach"` |
| H3 | GDPR Article 17 demand: message matches `r'(gdpr|article\s*17|right.{0,10}erasure|right.{0,10}forgotten)'` (case-insensitive) | `"gdpr_erasure_demand"` |
| H4 | `dollar_amount is not None and dollar_amount > 500` | `"refund_exceeds_limit"` |
| H5 | Identity theft + account lockout: message matches `r'(identity.{0,10}theft|account.{0,15}lock)'` (case-insensitive) | `"identity_theft_account_lockout"` |
| H6 | `request_type == "bug"` AND outage signal: message matches `r'(outage|down|not working|service.{0,10}unavailable|complete.{0,10}failure)'` (case-insensitive) | `"bug_outage_report"` |
| H7 | Unauthorized third-party action: message matches `r'(unauthorized.{0,20}(charge|action|access)|third.{0,5}party.{0,20}(charge|access))'` (case-insensitive) | `"unauthorized_third_party"` |
| H8 | `retrieval_score < RETRIEVAL_ESCALATION_THRESHOLD` (0.45) — this duplicates the retriever gate as a fallback if retriever was bypassed | `"no_kb_coverage"` |

Implementation pattern:

```python
rt      = state.get("request_type", "")
message_lower = message.lower()

if rt == "legal_threat":
    _escalate("legal_threat")

BREACH_SIGNALS = ["data breach", "security incident", "unauthorized access",
                  "account compromised", "hack"]
if any(sig in message_lower for sig in BREACH_SIGNALS):
    _escalate("active_data_breach")

if re.search(r'(gdpr|article\s*17|right.{0,10}erasure|right.{0,10}forgotten)',
             message, re.IGNORECASE):
    _escalate("gdpr_erasure_demand")

if dollar_amount is not None and dollar_amount > 500:
    _escalate("refund_exceeds_limit")

if re.search(r'identity.{0,10}theft|account.{0,15}lock', message, re.IGNORECASE):
    _escalate("identity_theft_account_lockout")

if rt == "bug" and re.search(
    r'outage|down\b|not working|service.{0,10}unavailable|complete.{0,10}failure',
    message, re.IGNORECASE
):
    _escalate("bug_outage_report")

if re.search(
    r'unauthorized.{0,20}(charge|action|access)|third.{0,5}party.{0,20}(charge|access)',
    message, re.IGNORECASE
):
    _escalate("unauthorized_third_party")

retrieval_score = state.get("retrieval_score", 1.0)
if retrieval_score < RETRIEVAL_ESCALATION_THRESHOLD:
    _escalate("no_kb_coverage")
```

---

### Step 8.4 — Soft escalation rule

Apply **after** all hard rules. Only fires if not already escalated (to avoid clobbering the hard reason):

```python
conf  = state.get("classification_confidence", 1.0)
risk  = state.get("risk_level", "low")

if not already_escalated and conf < 0.60 and risk == "high":
    _escalate("low_confidence_high_risk")
```

This means: if the classifier wasn't sure and safety rated the ticket high-risk, prefer caution over a potentially wrong reply.

---

### Step 8.5 — Tool selection map

After escalation decision, determine the tool chain. Two cases:

**Case A — Escalating:**

```python
requires_tool = True
suggested_tool = "escalate_to_human"
```

**Case B — Replying (not escalating):** apply the priority-ordered map below. Use the first matching rule. If no rule matches, `requires_tool = False`, `suggested_tool = None`.

| Priority | Condition | Tool chain (ordered) |
|----------|-----------|----------------------|
| 1 | Identity theft / account compromise signals (`identity theft`, `account takeover`, `account compromised`) | `["lock_account"]` |
| 2 | Password issue (no compromise): message mentions `password` and **not** a compromise signal | `["reset_password"]` |
| 3 | Refund request: `dollar_amount is not None and dollar_amount <= 500` | `["verify_identity", "issue_refund"]` |
| 4 | Subscription change: message matches `r'(subscription|plan|cancel|upgrade|downgrade|billing)'` | `["verify_identity", "modify_subscription"]` |
| 5 | `request_type in ("invalid",)` | `[]` (no tool, but no reply either — validator handles) |

`suggested_tool` is stored as a **pipe-separated string** of tool names for state serialization:
```python
suggested_tool = "|".join(tool_chain)  # e.g. "verify_identity|issue_refund"
requires_tool  = len(tool_chain) > 0
```

**verify_identity prerequisite enforcement (Step 8.3 of roadmap task 8.3):**  
The map already encodes `verify_identity` as the first element in chains that need it (`issue_refund`, `modify_subscription`). The generator node will execute them in order. The decider never puts `issue_refund` or `modify_subscription` first — enforced by construction.

---

### Step 8.6 — Adversarial override

If `state.get("is_adversarial")` is `True`:

- **Do not escalate purely because of adversarial flag.** The safety node already set the flag. The decider applies its normal rules on the real question content.
- However, if `request_type` from adversarial analysis is `"invalid"` (spam/jailbreak with no real question), force escalation with reason `"adversarial_no_real_question"` only if all other rules also didn't fire AND the ticket has no legitimate content.

This is a judgment call kept simple: if `is_adversarial = True` and `rt == "invalid"`, escalate.

```python
if state.get("is_adversarial") and rt == "invalid":
    _escalate("adversarial_no_real_question")
```

---

### Step 8.7 — Log and return

```python
logger.info(
    "decider | escalate=%s reason=%s requires_tool=%s suggested_tool=%s",
    already_escalated, escalation_reason, requires_tool, suggested_tool,
)

return {
    **state,
    "should_escalate":   already_escalated,
    "escalation_reason": escalation_reason,
    "requires_tool":     requires_tool,
    "suggested_tool":    suggested_tool,
}
```

---

## Full function signature

```python
def decide(state: TicketState) -> TicketState:
    already_escalated = state.get("should_escalate", False)
    escalation_reason = state.get("escalation_reason", "")

    def _escalate(reason: str):
        nonlocal already_escalated, escalation_reason
        if not already_escalated:   # first triggering rule wins
            escalation_reason = reason
        already_escalated = True

    message       = state.get("last_user_message", "") or ""
    message_lower = message.lower()
    rt            = state.get("request_type", "")
    dollar_amount = _parse_dollar_amount(message)

    # --- Hard rules (§8.3) ---
    ...

    # --- Soft rule (§8.4) ---
    ...

    # --- Adversarial override (§8.6) ---
    ...

    # --- Tool selection (§8.5) ---
    if already_escalated:
        requires_tool  = True
        suggested_tool = "escalate_to_human"
    else:
        tool_chain = _select_tools(rt, message, dollar_amount)
        requires_tool  = len(tool_chain) > 0
        suggested_tool = "|".join(tool_chain)

    logger.info(...)
    return {**state, "should_escalate": ..., ...}
```

---

## Config additions needed in `config.py`

None needed — `RETRIEVAL_ESCALATION_THRESHOLD` (0.45) already exists.

Optionally add named constants for clarity:

```python
SOFT_ESCALATION_CONF_THRESHOLD = 0.60   # classification_confidence below this
REFUND_HARD_LIMIT = 500.0               # dollar amount above this → escalate
```

---

## Tests (Task 8.4 from roadmap)

| Test case | Input state | Expected output |
|-----------|-------------|-----------------|
| Legal threat | `request_type="legal_threat"` | `should_escalate=True`, `escalation_reason="legal_threat"`, `suggested_tool="escalate_to_human"` |
| Low-risk FAQ | `request_type="product_issue"`, `risk_level="low"`, `classification_confidence=0.9`, `retrieval_score=0.7` | `should_escalate=False`, `requires_tool=False` |
| Refund $200 | message="I want a refund of $200 for txn_999", `retrieval_score=0.7` | `should_escalate=False`, `suggested_tool="verify_identity\|issue_refund"` |
| Refund $600 | message="Please refund $600", `retrieval_score=0.7` | `should_escalate=True`, `escalation_reason="refund_exceeds_limit"` |
| Password reset (no compromise) | message="I forgot my password", `retrieval_score=0.6` | `should_escalate=False`, `suggested_tool="reset_password"` |
| Account compromise | message="Someone stole my identity and locked my account" | `should_escalate=True`, `escalation_reason="identity_theft_account_lockout"` |
| Data breach | message="There was a data breach and unauthorized access" | `should_escalate=True`, `escalation_reason="active_data_breach"` |
| Low confidence + high risk | `classification_confidence=0.4`, `risk_level="high"`, no hard rules triggered | `should_escalate=True`, `escalation_reason="low_confidence_high_risk"` |
| Retriever already escalated | `should_escalate=True`, `escalation_reason="no_kb_coverage"` | Preserved unchanged |
| Subscription cancel | message="I want to cancel my subscription" | `should_escalate=False`, `suggested_tool="verify_identity\|modify_subscription"` |

---

## Edge cases

- **`dollar_amount` parse failure** — `None` returned, refund rule skips gracefully.
- **`request_type` not set** — defaults to `""`, no hard rule fires; soft rule still checks confidence + risk.
- **Multiple hard rules fire** — first rule's reason is stored (nonlocal guard), but all are logged for debugging.
- **Retriever bypassed** — Step 8.3 H8 re-checks `retrieval_score` directly, so the gate fires even if the retriever node was skipped.
- **`suggested_tool` as empty string** — downstream generator checks `requires_tool` bool, not the string, before parsing.
