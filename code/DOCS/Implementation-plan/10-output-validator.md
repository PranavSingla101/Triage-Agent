# Phase 10 — Output Validator & CSV Writer

## Goal

Every ticket must produce a valid, schema-compliant output row — even on internal error.
The `validate` node is the **last node** in the graph. It must never crash the pipeline.

---

## Current State

| File | State |
|---|---|
| `code/agent/nodes/validator.py` | Stub — returns state unchanged |
| `code/main.py` | CSV writer complete; reads `confidence_score` directly from state |
| `code/agent/utils/config.py` | Weights + thresholds already defined (`CONF_WEIGHT_*`, `CONF_ESCALATION_THRESHOLD`) |
| `code/agent/nodes/classifier.py` | Exports `map_request_type()` for normalising `request_type` |

The validator node is the **only missing piece** before end-to-end processing works.

---

## Step-by-Step Plan

---

### Step 10.1 — Define `OutputRow` Pydantic model

**File:** `code/agent/nodes/validator.py`

Define a Pydantic `BaseModel` that mirrors every field `main.py` reads out of state.
This model acts as the schema gate — if construction fails, we catch `ValidationError` and
return a safe fallback row.

```python
from pydantic import BaseModel, field_validator
from typing import Literal

class OutputRow(BaseModel):
    issue:              str
    subject:            str
    company:            str
    response:           str
    product_area:       str
    status:             Literal["replied", "escalated"]
    request_type:       Literal["product_issue", "feature_request", "bug", "invalid"]
    justification:      str
    confidence_score:   float
    source_documents:   str   # pipe-separated string
    risk_level:         Literal["low", "medium", "high", "critical"]
    pii_detected:       Literal["true", "false"]
    language:           str
    actions_taken:      str   # JSON-serialised list string
```

**Why a model here and not in main.py?**
The validator node runs inside the graph, so it can still modify state before `main.py`
reads the result. Catching `ValidationError` here (not in `main.py`) lets us write a
safe fallback state instead of crashing or writing a corrupt row.

---

### Step 10.2 — Implement the confidence score formula

**File:** `code/agent/nodes/validator.py`

```
confidence_score = (
    CONF_WEIGHT_RETRIEVAL       * retrieval_score
  + CONF_WEIGHT_CLASSIFICATION  * classification_confidence
  + CONF_WEIGHT_GROUNDING       * grounding_score
)
```

Constants already in `config.py`:
- `CONF_WEIGHT_RETRIEVAL = 0.40`
- `CONF_WEIGHT_CLASSIFICATION = 0.30`
- `CONF_WEIGHT_GROUNDING = 0.30`

**Special-case overrides (applied after the formula, in priority order):**

| Condition | `confidence_score` | Why |
|---|---|---|
| `request_type == "invalid"` | `1.0` | Correct detection of spam/noise is certain |
| `is_adversarial == True` | `1.0` | Deterministic rule-based detection |
| `parse_error == True` | `0.0` | Cannot score what couldn't be parsed |

Apply special cases **before** the retroactive escalation check (step 10.3).

**Implementation note:** Read all three scores with safe defaults (0.0) — upstream nodes may not
have run if there was an early parse error.

```python
retrieval_score           = state.get("retrieval_score", 0.0) or 0.0
classification_confidence = state.get("classification_confidence", 0.0) or 0.0
grounding_score           = state.get("grounding_score", 0.0) or 0.0
```

---

### Step 10.3 — Apply retroactive escalation

**File:** `code/agent/nodes/validator.py`

After computing `confidence_score`:

```python
if (
    confidence_score < CONF_ESCALATION_THRESHOLD   # < 0.50
    and state.get("status") == "replied"
):
    status = "escalated"
    escalation_reason = state.get("escalation_reason") or "low_confidence"
else:
    status = state.get("status") or "escalated"
```

**Why only flip "replied" → "escalated"?**
If the generator already chose "escalated", the confidence score cannot undo that.
This only promotes under-confident replies to escalated.

---

### Step 10.4 — Normalise `request_type`

**File:** `code/agent/nodes/validator.py`

Import `map_request_type` from the classifier (already exported in Phase 5):

```python
from agent.nodes.classifier import map_request_type
```

Apply it to the internal `request_type` stored on state. The internal classifier type can be
things like `"billing"`, `"fraud"`, `"legal_threat"` — `map_request_type()` converts these to
the output enum: `"product_issue" | "feature_request" | "bug" | "invalid"`.

```python
raw_rt = state.get("request_type") or "invalid"
output_rt = map_request_type(raw_rt)
```

---

### Step 10.5 — Normalise all other output fields

**File:** `code/agent/nodes/validator.py`

| Field | Normalisation rule |
|---|---|
| `risk_level` | Must be `"low" \| "medium" \| "high" \| "critical"`. Default to `"low"` if missing or unrecognised. |
| `pii_detected` | Boolean → lowercase string: `"true"` or `"false"` |
| `source_documents` | List of paths → `"\|".join(...)`. Empty list → `""` |
| `actions_taken` | List of dicts → `json.dumps(...)`. Fallback to `"[]"` |
| `product_area` | Pass through as-is (empty string is valid for ambiguous tickets) |
| `language` | Default to `"en"` if missing or empty |
| `justification` | Default to `""` if missing |
| `response` | Default to `""` if missing |

---

### Step 10.6 — Serialise and validate with `OutputRow`

**File:** `code/agent/nodes/validator.py`

Build the `OutputRow` inside a try/except block:

```python
import json
import logging
from pydantic import ValidationError

logger = logging.getLogger(__name__)

try:
    row = OutputRow(
        issue=...,
        subject=...,
        # ... all 14 fields
    )
    # Write validated values back to state
    return {
        **state,
        "confidence_score": row.confidence_score,
        "status": row.status,
        "request_type": row.request_type,
        "risk_level": row.risk_level,
        # pii_detected, source_documents, actions_taken stay in state as
        # their native Python types — main.py serialises them
    }
except ValidationError as exc:
    logger.error("validator | ValidationError — writing fallback escalation row: %s", exc)
    return _fallback_state(state)
```

**Note on what to write back:** The validator writes computed scalar fields back to state
(`confidence_score`, `status`, `request_type`, `risk_level`). It does NOT change
`source_documents` / `pii_detected` / `actions_taken` to serialised strings — those stay as
native Python types because `main.py` serialises them when building `output_row`.

---

### Step 10.7 — Implement `_fallback_state()`

**File:** `code/agent/nodes/validator.py`

Called only when `OutputRow` construction raises `ValidationError`.
Returns a state with safe, schema-compliant defaults that `main.py` can write without error.

```python
def _fallback_state(state: TicketState) -> TicketState:
    return {
        **state,
        "confidence_score": 0.0,
        "status": "escalated",
        "request_type": "invalid",
        "risk_level": "low",
        "response": "An internal error occurred. Your ticket has been escalated for manual review.",
        "actions_taken": [],
        "source_documents": [],
        "grounding_score": 0.0,
    }
```

---

### Step 10.8 — Handle `parse_error` path

**File:** `code/agent/nodes/validator.py`

`parse_error` is set by the parser node when the `issue` field cannot be decoded.
In that case:
- `confidence_score = 0.0`
- `status` must be forced to `"escalated"` (regardless of what generator set)
- `escalation_reason = "parse_error"` (set on state for logging)

This is handled naturally by the special-case override in step 10.2 and the retroactive
escalation in step 10.3 (confidence 0.0 < 0.50 threshold).

---

### Step 10.9 — Wire the node into the validate function

**File:** `code/agent/nodes/validator.py`

Full function signature:

```python
def validate(state: TicketState) -> TicketState:
    ...
```

The function is already imported into `agent/graph.py` and registered as the `validate` node —
no graph changes needed.

Structured log at the end:

```python
logger.info(
    "validator | status=%s request_type=%s confidence=%.3f retroactive_escalation=%s",
    final_status, final_request_type, confidence_score, was_retroactively_escalated,
)
```

---

### Step 10.10 — CSV writer review (main.py)

**File:** `code/main.py`

The current `output_row` construction in `main.py` already handles serialisation correctly:

```python
"confidence_score":   round(result.get("confidence_score", 0.0), 4),
"source_documents":   "|".join(result.get("source_documents", [])),
"pii_detected":       str(result.get("pii_detected", False)).lower(),
"actions_taken":      json.dumps(result.get("actions_taken", [])),
"status":             result.get("status") or "escalated",
"request_type":       result.get("request_type") or "invalid",
```

After the validator node runs, `status` and `request_type` are already normalised and
`confidence_score` is already computed — so the `or "escalated"` / `or "invalid"` fallbacks in
`main.py` should never trigger for well-processed tickets. They remain as a last-resort
guard in case of catastrophic failure.

**No changes needed to `main.py`.** The validator node output drops straight into the
existing serialisation.

---

### Step 10.11 — Run `validate_output.py`

```
python code/validate_output.py
```

Fix any structural errors reported. Common issues to watch for:
- `confidence_score` outside [0.0, 1.0]
- `status` not in `{"replied", "escalated"}`
- `request_type` not in allowed enum
- `pii_detected` not `"true"` or `"false"` (string, not bool)
- `actions_taken` not valid JSON

---

## Complete `validator.py` Structure

```
validator.py
├── imports
│   ├── json, logging
│   ├── pydantic (BaseModel, ValidationError)
│   ├── TicketState (agent.state)
│   ├── map_request_type (agent.nodes.classifier)
│   └── config constants (CONF_WEIGHT_*, CONF_ESCALATION_THRESHOLD)
│
├── OutputRow(BaseModel)          — schema gate, 14 fields
│
├── _fallback_state()             — safe defaults on ValidationError
│
└── validate(state) -> TicketState
    ├── 1. Read scores with 0.0 defaults
    ├── 2. Compute weighted confidence_score
    ├── 3. Apply special-case overrides (invalid, adversarial, parse_error)
    ├── 4. Apply retroactive escalation (< 0.50 + "replied" → "escalated")
    ├── 5. map_request_type() → output enum
    ├── 6. Normalise risk_level, pii_detected, source_documents, actions_taken
    ├── 7. Construct OutputRow (try/except ValidationError → _fallback_state)
    ├── 8. Write normalised scalars back to state
    └── 9. Structured INFO log
```

---

## Exit Criteria

- [ ] `python code/validate_output.py` passes with 0 errors on output from 5 test tickets
- [ ] Ticket with `parse_error=True` → `confidence_score=0.0`, `status="escalated"`
- [ ] Ticket with `request_type="invalid"` → `confidence_score=1.0`
- [ ] Ticket where combined score < 0.50 and generator said "replied" → flipped to "escalated"
- [ ] No `ValidationError` logged during normal-path processing
- [ ] `confidence_score` is in [0.0, 1.0] for all rows
