# Phase 3 — LangGraph Graph Skeleton

**Goal:** A runnable LangGraph graph wired end-to-end with stub nodes, integrated into `main.py` so that a single ticket flows from CSV row to output row without crashing.

**Prerequisite state (from Phases 1 & 2):**
- All 8 stub node files exist and return `state` unchanged
- `TicketState` TypedDict is complete in `agent/state.py`
- `build_index()` is wired into `main.py` startup
- ChromaDB + BM25 indexes are built and verified
- `output.csv` header is confirmed correct (14/14 columns)

---

## Task 3.1 — Implement `agent/graph.py`

**File:** `code/agent/graph.py`  
**Status:** Currently just a 2-line comment stub — needs full implementation.

### What to build

Wire a `StateGraph(TicketState)` with the following 9 nodes and their edges:

```
parse → safety → classify → rewrite → retrieve → decide
                                                    ↓
                                         [conditional branch]
                                        /                    \
                                  generate               escalate_stub
                                        \                    /
                                         →  validate  ←─────
                                               ↓
                                            (end)
```

### Step-by-step implementation

**Step 1 — Imports**

```python
from langgraph.graph import StateGraph, END
from agent.state import TicketState
from agent.nodes.parser    import parse
from agent.nodes.safety    import safety
from agent.nodes.classifier import classify
from agent.nodes.rewriter  import rewrite
from agent.nodes.retriever import retrieve
from agent.nodes.decider   import decide
from agent.nodes.generator import generate
from agent.nodes.validator import validate
```

**Step 2 — Define the graph builder**

```python
def build_graph():
    builder = StateGraph(TicketState)
```

**Step 3 — Add all nodes**

Nine nodes total. The `escalate` path reuses the `generate` node (it already handles the escalation path internally via `state["should_escalate"]`), but for clarity add a thin inline lambda or a separate stub:

| Node name  | Function   | Notes |
|------------|------------|-------|
| `parse`    | `parse`    | Deserializes `raw_issue` → `turns`, `last_user_message` |
| `safety`   | `safety`   | PII + injection screening |
| `classify` | `classify` | GPT-4o-mini structured output |
| `rewrite`  | `rewrite`  | Gemini query rewriter |
| `retrieve` | `retrieve` | Hybrid BM25 + vector + RRF |
| `decide`   | `decide`   | Sets `should_escalate`, `suggested_tool` |
| `generate` | `generate` | Both reply and escalation paths live here |
| `validate` | `validate` | Schema check, confidence scoring, CSV write |

```python
    builder.add_node("parse",    parse)
    builder.add_node("safety",   safety)
    builder.add_node("classify", classify)
    builder.add_node("rewrite",  rewrite)
    builder.add_node("retrieve", retrieve)
    builder.add_node("decide",   decide)
    builder.add_node("generate", generate)
    builder.add_node("validate", validate)
```

**Step 4 — Set entry point**

```python
    builder.set_entry_point("parse")
```

**Step 5 — Add linear edges (parse → safety → … → decide)**

```python
    builder.add_edge("parse",    "safety")
    builder.add_edge("safety",   "classify")
    builder.add_edge("classify", "rewrite")
    builder.add_edge("rewrite",  "retrieve")
    builder.add_edge("retrieve", "decide")
```

**Step 6 — Add conditional edge at `decide`**

The condition function reads `state["should_escalate"]`. Both paths converge on `validate`:

```python
def _route_after_decide(state: TicketState) -> str:
    return "generate"   # generate handles both reply and escalate internally

builder.add_conditional_edges(
    "decide",
    _route_after_decide,
    {"generate": "generate"},
)
```

> **Why single branch?** The `generate` node checks `state["should_escalate"]` internally and either calls the human-escalation tool or runs the RAG answer path. This keeps the graph linear and avoids duplicating the validate edge. If a true fork is needed later (e.g. different token budgets for escalated vs reply), split into `generate_reply` and `generate_escalate`.

**Step 7 — Edge from `generate` → `validate` → END**

```python
    builder.add_edge("generate", "validate")
    builder.add_edge("validate", END)
```

**Step 8 — Compile and return**

```python
    return builder.compile()

graph = build_graph()
```

**Full file (`agent/graph.py`):**

```python
from langgraph.graph import StateGraph, END
from agent.state import TicketState
from agent.nodes.parser    import parse
from agent.nodes.safety    import safety
from agent.nodes.classifier import classify
from agent.nodes.rewriter  import rewrite
from agent.nodes.retriever import retrieve
from agent.nodes.decider   import decide
from agent.nodes.generator import generate
from agent.nodes.validator import validate


def _route_after_decide(state: TicketState) -> str:
    return "generate"


def build_graph():
    builder = StateGraph(TicketState)

    builder.add_node("parse",    parse)
    builder.add_node("safety",   safety)
    builder.add_node("classify", classify)
    builder.add_node("rewrite",  rewrite)
    builder.add_node("retrieve", retrieve)
    builder.add_node("decide",   decide)
    builder.add_node("generate", generate)
    builder.add_node("validate", validate)

    builder.set_entry_point("parse")

    builder.add_edge("parse",    "safety")
    builder.add_edge("safety",   "classify")
    builder.add_edge("classify", "rewrite")
    builder.add_edge("rewrite",  "retrieve")
    builder.add_edge("retrieve", "decide")

    builder.add_conditional_edges(
        "decide",
        _route_after_decide,
        {"generate": "generate"},
    )

    builder.add_edge("generate", "validate")
    builder.add_edge("validate", END)

    return builder.compile()


graph = build_graph()
```

**Exit check:** `from agent.graph import graph` in a Python shell should not raise.

---

## Task 3.2 — Confirm and harden stub nodes

**Status:** All 8 stub files already exist and return `state` unchanged. They will pass through graph invocation without crashing, which is all Phase 3 needs.

### What to verify for each stub

Each node must:
1. Accept exactly `(state: TicketState) -> TicketState`
2. Return the full state dict (not a partial dict)
3. Not raise on a minimal initial state

### Minimal initial state for testing

```python
initial_state: TicketState = {
    "raw_issue": '[{"role": "user", "content": "How do I cancel my subscription?"}]',
    "subject":   "Cancel subscription",
    "company":   "Claude",
    # all other fields start as None / empty
    "turns": [],
    "last_user_message": "",
    "pii_detected": False,
    "is_adversarial": False,
    "risk_level": "low",
    "parse_error": False,
    "product_area": "",
    "request_type": "",
    "classification_confidence": 0.0,
    "justification": "",
    "search_query": "",
    "context_chunks": [],
    "source_documents": [],
    "retrieval_score": 0.0,
    "should_escalate": False,
    "escalation_reason": "",
    "requires_tool": False,
    "suggested_tool": None,
    "response": "",
    "actions_taken": [],
    "grounding_score": 0.0,
    "confidence_score": 0.0,
    "status": "",
    "language": "en",
}
```

> **Note:** LangGraph's `StateGraph` with a `TypedDict` state will merge partial dict returns from nodes — returning `state` unchanged is valid. Each node can return only the keys it modified in later phases.

---

## Task 3.3 — Wire `main.py` for ticket processing

**File:** `code/main.py`  
**Current state:** Calls `build_index()` then prints `"Phase 2 complete — graph not yet wired."` and exits.

### What to add

Replace the stub print with a full ticket processing loop:

**Step 1 — Import graph and output utilities**

```python
from agent.graph import graph
import csv
import json
from agent.utils.config import OUTPUT_COLUMNS
```

**Step 2 — Read input CSV**

```python
df = pd.read_csv(input_csv)
```

**Step 3 — Handle `--resume`: find already-processed row indices**

```python
processed_indices: set[int] = set()
if resume and output_csv.exists():
    existing = pd.read_csv(output_csv)
    processed_indices = set(existing.index.tolist())
```

**Step 4 — Ensure output CSV exists with header**

```python
if not output_csv.exists() or output_csv.stat().st_size == 0:
    with open(output_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
```

**Step 5 — Filter rows for `--ticket-id`**

```python
if ticket_id is not None:
    rows = df.iloc[[ticket_id]].iterrows()
else:
    rows = df.iterrows()
```

**Step 6 — Main processing loop with tqdm**

```python
from tqdm import tqdm

for idx, row in tqdm(rows, total=len(df), desc="Processing tickets"):
    if idx in processed_indices:
        continue

    # Build initial state from CSV row
    initial_state: TicketState = {
        "raw_issue":  str(row.get("issue", "[]")),
        "subject":    str(row.get("subject", "")),
        "company":    str(row.get("company", "")),
        # zero-value defaults for all other fields
        "turns": [],
        "last_user_message": "",
        "pii_detected": False,
        "is_adversarial": False,
        "risk_level": "low",
        "parse_error": False,
        "product_area": "",
        "request_type": "",
        "classification_confidence": 0.0,
        "justification": "",
        "search_query": "",
        "context_chunks": [],
        "source_documents": [],
        "retrieval_score": 0.0,
        "should_escalate": False,
        "escalation_reason": "",
        "requires_tool": False,
        "suggested_tool": None,
        "response": "",
        "actions_taken": [],
        "grounding_score": 0.0,
        "confidence_score": 0.0,
        "status": "",
        "language": "en",
    }

    result = graph.invoke(initial_state)

    output_row = {
        "ticket_id":                 row.get("ticket_id", idx),
        "status":                    result.get("status", "escalated"),
        "product_area":              result.get("product_area", ""),
        "request_type":              result.get("request_type", "invalid"),
        "confidence_score":          round(result.get("confidence_score", 0.0), 4),
        "pii_detected":              str(result.get("pii_detected", False)).lower(),
        "risk_level":                result.get("risk_level", "low"),
        "actions_taken":             json.dumps(result.get("actions_taken", [])),
        "response":                  result.get("response", ""),
        "source_documents":          "|".join(result.get("source_documents", [])),
        "language":                  result.get("language", "en"),
        "escalation_reason":         result.get("escalation_reason", ""),
        "classification_confidence": round(result.get("classification_confidence", 0.0), 4),
        "is_adversarial":            str(result.get("is_adversarial", False)).lower(),
    }

    if dry_run:
        typer.echo(json.dumps(output_row, indent=2))
    else:
        with open(output_csv, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS)
            writer.writerow(output_row)
```

> **Key design choices:**
> - **Append-on-write** (`"a"` mode, opened per row): crash-safe — no rows lost if the process dies mid-run. Phases 10/11 keep this pattern.
> - **`--resume` by index**: uses row index not ticket_id (ticket_id may not be unique or present in all datasets).
> - **`--dry-run`**: prints JSON, never touches the output file.
> - Column names in `output_row` must exactly match `OUTPUT_COLUMNS` from `config.py`.

---

## Task 3.4 — Smoke test

**Goal:** Run the full graph on 1 ticket and confirm output.csv gets a valid row.

### Test command

```
.venv\Scripts\python.exe code\main.py --ticket-id 0 --dry-run
```

**Expected output (dry-run):**
```json
{
  "ticket_id": "...",
  "status": "",
  "product_area": "",
  "request_type": "",
  "confidence_score": 0.0,
  "pii_detected": "false",
  "risk_level": "low",
  "actions_taken": "[]",
  "response": "",
  "source_documents": "",
  "language": "en",
  "escalation_reason": "",
  "classification_confidence": 0.0,
  "is_adversarial": "false"
}
```

All fields will be empty/zero since stubs pass state through unchanged — that is correct for Phase 3.

**Then run for real (write to file):**
```
.venv\Scripts\python.exe code\main.py --ticket-id 0
```

**Verify output.csv has exactly 1 data row:**
```
.venv\Scripts\python.exe code\validate_output.py
```

The validator will report `1/89 rows` with a warning about missing rows — that is expected until Phase 12.

---

## Exit Criteria Checklist

- [ ] `from agent.graph import graph` imports without error
- [ ] `graph.invoke(initial_state)` on the minimal state dict above completes without raising
- [ ] `python code/main.py --ticket-id 0 --dry-run` prints a JSON row with all 14 column keys
- [ ] `python code/main.py --ticket-id 0` writes exactly 1 row to `output.csv`
- [ ] `python code/validate_output.py` shows 0 structural errors (row count warning is OK)
- [ ] `python code/main.py --ticket-id 0 --resume` skips the row already written (prints nothing)

---

## Common Pitfalls

| Problem | Fix |
|---|---|
| `KeyError` on `TicketState` field access inside a node | Use `state.get("field", default)` — TypedDicts don't enforce key presence at runtime when accessed as dicts |
| `langgraph` import fails | `pip install langgraph` — check `.venv\Scripts\pip.exe list` |
| Graph compiles but `invoke` raises `GraphRecursionError` | Check that `validate` has an edge to `END`, not back to any node |
| `csv.DictWriter` raises `ValueError: dict contains fields not in fieldnames` | `output_row` keys must exactly match `OUTPUT_COLUMNS` — no extras, no omissions |
| `--resume` re-processes all rows | Row index comparison must match — `df.iterrows()` yields `(int_index, row)`, check `int` vs `str` comparison |

---

## What Phase 3 Does NOT Do

Phase 3 establishes the skeleton only. The following are explicitly deferred:

- **No real node logic** — all 8 nodes still pass state through unchanged
- **No real CSV writer node** — writing happens directly in `main.py` loop (the `validate` node stub does nothing yet)
- **No error handling per ticket** — added in Phase 10 (try/except with fallback escalation row)
- **No `tqdm` bar over full dataset** — can add after smoke test passes, not a Phase 3 blocker
- **No `--resume` full verification** — verify only that the flag is wired; full test in Phase 11

The goal is: **one ticket in, one row out, no crash**.
