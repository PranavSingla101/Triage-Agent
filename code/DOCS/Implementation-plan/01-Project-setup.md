# Phase 1 — Project Setup & Scaffolding

**Goal:** Working repo skeleton, all dependencies installed, directory structure in place, input/output schemas understood.  
**Exit criteria:** `python code/main.py --help` runs without error; `python code/validate_output.py` finds the correct output header.
**Note:** Most of the dependencies installed in .venv 
---

## 1.1 — Install & Pin Dependencies

The `requirements.txt` at `code/requirements.txt` is partially written. Add the missing packages then install everything.

### Missing packages to add

Open [code/requirements.txt](../requirements.txt) and append:

```text
# Gemini (query rewriter)
google-generativeai>=0.8.0

# NER for PII detection
spacy==3.7.6

# Stop-word fallback for query rewriter
nltk==3.9.1
```

### Install

```bash
cd c:\Users\LENOVO\Documents\project\MLE-hiring

python -m venv .venv
# Windows
.venv\Scripts\activate

pip install -r code/requirements.txt

# Download spaCy model (NER for PII)
python -m spacy download en_core_web_sm

# Download NLTK stop words (query rewriter fallback)
python -c "import nltk; nltk.download('stopwords')"
```

### Verify

```bash
python -c "
import openai, langgraph, chromadb, sentence_transformers
import rank_bm25, pandas, pydantic, typer, langdetect
import spacy, nltk, google.generativeai
print('All imports OK')
"
```

---

## 1.2 — Environment Variables

### Create `.env`

Copy `.env.example` to `.env` (it is gitignored). Fill in your real keys:

```bash
cp .env.example .env
```

`.env` must contain:

```dotenv
OPENAI_API_KEY=sk-...
GOOGLE_API_KEY=AIza...
```

**Never commit `.env`.** Verify it is in `.gitignore`:

```bash
grep ".env" .gitignore
```

### How secrets are loaded

Every module that needs a key will use:

```python
from dotenv import load_dotenv
import os

load_dotenv()
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
GOOGLE_API_KEY = os.environ["GOOGLE_API_KEY"]
```

Fail fast at startup if a key is missing — better than a mid-run crash.

---

## 1.3 — Directory Structure

Create the full `code/agent/` package tree. Run these commands:

```bash
# From repo root
mkdir -p code/agent/nodes
mkdir -p code/agent/kb
mkdir -p code/agent/tools
mkdir -p code/agent/utils
mkdir -p code/tests

# Touch __init__.py files
touch code/agent/__init__.py
touch code/agent/nodes/__init__.py
touch code/agent/kb/__init__.py
touch code/agent/tools/__init__.py
touch code/agent/utils/__init__.py
```

Final layout:

```
code/
├── main.py                   # CLI entry point (Typer)
├── validate_output.py        # provided — do not modify
├── requirements.txt
├── README.md
├── DOCS/
│   ├── roadmap.md
│   ├── progress-tracker.md
│   ├── ARCHITECTURE.MD
│   └── Implementation-plan/
│       └── 01-Project-setup.md
└── agent/
    ├── __init__.py
    ├── state.py              # TicketState TypedDict
    ├── graph.py              # LangGraph graph assembly
    ├── nodes/
    │   ├── __init__.py
    │   ├── parser.py         # Phase 3
    │   ├── safety.py         # Phase 4
    │   ├── classifier.py     # Phase 5
    │   ├── rewriter.py       # Phase 6
    │   ├── retriever.py      # Phase 7
    │   ├── decider.py        # Phase 8
    │   ├── generator.py      # Phase 9
    │   └── validator.py      # Phase 10
    ├── kb/
    │   ├── __init__.py
    │   ├── ingestion.py      # Phase 2
    │   └── retrieval.py      # Phase 7
    ├── tools/
    │   ├── __init__.py
    │   └── api_tools.py      # Phase 9
    └── utils/
        ├── __init__.py
        ├── pii.py            # Phase 4
        ├── prompts.py        # Phase 5/9
        └── config.py         # shared config/constants
```

---

## 1.4 — Implement `agent/state.py`

This is the shared state object threaded through every LangGraph node. Create it now — all other phases depend on it.

**File:** `code/agent/state.py`

```python
from typing import TypedDict, Optional


class TicketState(TypedDict):
    # ── Input ────────────────────────────────────────────────────────────
    raw_issue: str
    subject: str
    company: str

    # ── Parsed ───────────────────────────────────────────────────────────
    turns: list[dict]           # [{"role": "user"|"assistant", "content": "..."}]
    last_user_message: str

    # ── Safety ───────────────────────────────────────────────────────────
    pii_detected: bool
    is_adversarial: bool
    risk_level: str             # "low" | "medium" | "high" | "critical"
    parse_error: bool

    # ── Classification ───────────────────────────────────────────────────
    product_area: str           # "Claude" | "DevPlatform" | "Visa" | "None"
    request_type: str           # internal type (broader than output enum)
    classification_confidence: float
    justification: str

    # ── Query rewriting ──────────────────────────────────────────────────
    search_query: str

    # ── Retrieval ────────────────────────────────────────────────────────
    context_chunks: list[str]
    source_documents: list[str]  # relative paths, deduplicated
    retrieval_score: float       # best cosine similarity across top-5

    # ── Decision ─────────────────────────────────────────────────────────
    should_escalate: bool
    escalation_reason: str       # "no_kb_coverage" | "legal_threat" | etc.
    requires_tool: bool
    suggested_tool: Optional[str]

    # ── Generation ───────────────────────────────────────────────────────
    response: str
    actions_taken: list[dict]    # conforms to internal_tools.json schema
    grounding_score: float       # 0.0–1.0 faithfulness score

    # ── Final output ─────────────────────────────────────────────────────
    confidence_score: float
    status: str                  # "replied" | "escalated"
    language: str                # ISO 639-1 code
```

---

## 1.5 — Implement `agent/utils/config.py`

Central place for constants. Keeps magic numbers out of nodes.

**File:** `code/agent/utils/config.py`

```python
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# ── Paths ────────────────────────────────────────────────────────────────────
REPO_ROOT = Path(__file__).resolve().parents[3]   # MLE-hiring/
DATA_DIR = REPO_ROOT / "data"
CORPUS_DIRS = {
    "Claude": DATA_DIR / "claude",
    "DevPlatform": DATA_DIR / "devplatform",
    "Visa": DATA_DIR / "visa",
}
API_SPECS_PATH = DATA_DIR / "api_specs" / "internal_tools.json"
INDEX_MANIFEST = DATA_DIR / ".index_manifest.json"
BM25_CACHE_DIR = DATA_DIR / ".bm25_cache"
CHROMA_DIR = DATA_DIR / ".chromadb"

INPUT_CSV = REPO_ROOT / "support_tickets" / "support_tickets.csv"
OUTPUT_CSV = REPO_ROOT / "support_tickets" / "output.csv"

# ── API keys ─────────────────────────────────────────────────────────────────
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
GOOGLE_API_KEY = os.environ.get("GOOGLE_API_KEY", "")

# ── LLM settings ─────────────────────────────────────────────────────────────
CLASSIFY_MODEL = "gpt-4o-mini"
GENERATE_MODEL = "gpt-4o-mini"
REWRITE_MODEL = "gemini-2.5-pro"
EMBED_MODEL = "Qwen/Qwen3-Embedding-0.6B"   # HuggingFace model ID

LLM_TEMPERATURE = 0.0
MAX_RETRIES = 3

# ── Retrieval settings ────────────────────────────────────────────────────────
CHUNK_MAX_TOKENS = 512
CHUNK_OVERLAP_TOKENS = 64
EMBED_BATCH_SIZE = 64
BM25_TOP_K = 20
VECTOR_TOP_K = 20
RRF_K = 60
RERANK_TOP_K = 5

RETRIEVAL_ESCALATION_THRESHOLD = 0.45   # below this → escalate (no KB coverage)

# ── Confidence score weights ──────────────────────────────────────────────────
CONF_WEIGHT_RETRIEVAL = 0.40
CONF_WEIGHT_CLASSIFICATION = 0.30
CONF_WEIGHT_GROUNDING = 0.30

CONF_ESCALATION_THRESHOLD = 0.50  # retroactive escalation if below this

# ── Output column order (must match output.csv header exactly) ────────────────
OUTPUT_COLUMNS = [
    "Issue", "Subject", "Company",
    "Response", "Product Area", "Status", "Request Type",
    "Justification", "Confidence Score", "Source Documents",
    "Risk Level", "PII Detected", "Language", "Actions Taken",
]
```

---

## 1.6 — Understand the API Tool Schemas

Read `data/api_specs/internal_tools.json`. The 6 allowed tools and their required parameters are:

| Tool | Required params |
|---|---|
| `issue_refund` | `transaction_id`, `amount`, `reason` |
| `reset_password` | `user_email` |
| `lock_account` | `user_identifier`, `lock_reason` |
| `escalate_to_human` | `priority`, `department`, `summary` |
| `modify_subscription` | `user_id`, `action` |
| `verify_identity` | `method`, `target` |

Important constraints from the spec:
- `issue_refund`: requires verified identity; max $500 without supervisor; max 90 days old
- `reset_password`: do NOT use if account takeover suspected — use `lock_account` instead
- `verify_identity`: MUST be called before `issue_refund` and `modify_subscription`

Create wrappers in `code/agent/tools/api_tools.py`:

```python
import json
from pathlib import Path
from agent.utils.config import API_SPECS_PATH

# Load and cache the spec at import time
with open(API_SPECS_PATH) as f:
    TOOL_SPECS: list[dict] = json.load(f)

TOOL_NAMES = {t["name"] for t in TOOL_SPECS}


def build_action(name: str, **params) -> dict:
    """Build a validated actions_taken entry conforming to internal_tools.json."""
    if name not in TOOL_NAMES:
        raise ValueError(f"Unknown tool: {name}. Allowed: {TOOL_NAMES}")
    spec = next(t for t in TOOL_SPECS if t["name"] == name)
    required = spec["parameters"].get("required", [])
    missing = [r for r in required if r not in params]
    if missing:
        raise ValueError(f"Tool '{name}' missing required params: {missing}")
    return {"action": name, "parameters": params}
```

---

## 1.7 — Understand Input/Output Schemas

### Input columns (`support_tickets.csv`)

```
Issue     — JSON string: [{"role": "user", "content": "..."}]
Subject   — may be blank, misleading, or contradictory
Company   — "DevPlatform" | "Claude" | "Visa" | "None" (may be misleading)
```

### Output columns (`output.csv` / `sample_support_tickets.csv`)

```
Issue             — pass-through from input
Subject           — pass-through from input
Company           — pass-through from input
Response          — user-facing answer (no PII, no hallucination)
Product Area      — "Claude" | "DevPlatform" | "Visa" | "None"
Status            — "replied" | "escalated"
Request Type      — "product_issue" | "feature_request" | "bug" | "invalid"
Justification     — concise reasoning for the decision
Confidence Score  — float 0.0–1.0
Source Documents  — pipe-separated relative paths (e.g. data/claude/...)
Risk Level        — "low" | "medium" | "high" | "critical"
PII Detected      — "true" | "false"
Language          — ISO 639-1 (e.g. "en", "fr")
Actions Taken     — JSON array string (e.g. [] or [{"action": "...", "parameters": {...}}])
```

Create the output CSV header file if it does not exist:

```python
# Run once to create the output.csv header
import pandas as pd
from agent.utils.config import OUTPUT_COLUMNS, OUTPUT_CSV

if not OUTPUT_CSV.exists():
    pd.DataFrame(columns=OUTPUT_COLUMNS).to_csv(OUTPUT_CSV, index=False)
    print(f"Created {OUTPUT_CSV}")
```

---

## 1.8 — Stub `main.py`

Wire the CLI entry point now so every subsequent phase can be run end-to-end.

**File:** `code/main.py`

```python
import typer
import pandas as pd
from pathlib import Path

app = typer.Typer()


@app.command()
def run(
    input_csv: Path = typer.Option(
        Path("support_tickets/support_tickets.csv"),
        "--input", "-i",
        help="Path to input tickets CSV",
    ),
    output_csv: Path = typer.Option(
        Path("support_tickets/output.csv"),
        "--output", "-o",
        help="Path to write output CSV",
    ),
    resume: bool = typer.Option(False, "--resume", help="Skip already-written rows"),
    ticket_id: int = typer.Option(None, "--ticket-id", help="Process single row by index"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print output, do not write"),
    rebuild_index: bool = typer.Option(False, "--rebuild-index", help="Force re-index corpus"),
):
    """Multi-domain support triage agent."""
    from dotenv import load_dotenv
    import os

    load_dotenv()

    # Validate required env vars
    for key in ("OPENAI_API_KEY", "GOOGLE_API_KEY"):
        if not os.environ.get(key):
            typer.echo(f"ERROR: {key} not set. Add it to .env", err=True)
            raise typer.Exit(1)

    typer.echo("Phase 1 scaffold OK. Graph not yet wired.")
    # Phases 2–11 will fill this in.


if __name__ == "__main__":
    app()
```

---

## 1.9 — Verify Exit Criteria

Run these checks in order. All must pass before moving to Phase 2.

```bash
# 1. CLI loads without error
python code/main.py --help

# 2. All imports resolve
python -c "
from agent.state import TicketState
from agent.utils.config import REPO_ROOT, OUTPUT_COLUMNS
from agent.tools.api_tools import build_action, TOOL_NAMES
print('State OK:', list(TicketState.__annotations__.keys())[:3], '...')
print('Tools OK:', TOOL_NAMES)
print('Repo root:', REPO_ROOT)
"

# 3. Output CSV header is valid
python code/validate_output.py

# 4. Env vars loaded
python -c "
from dotenv import load_dotenv; load_dotenv()
import os
assert os.environ.get('OPENAI_API_KEY'), 'OPENAI_API_KEY missing'
assert os.environ.get('GOOGLE_API_KEY'), 'GOOGLE_API_KEY missing'
print('Env OK')
"
```

All 4 checks green → Phase 1 complete, move to [Phase 2 — KB Ingestion](./02-KB-Ingestion.md).

---

## Checklist

- [ ] 1.1 Dependencies installed (`requirements.txt` updated, `pip install` done, spaCy model downloaded, NLTK stopwords downloaded)
- [ ] 1.2 `.env` created with real API keys; `.gitignore` verified
- [ ] 1.3 Directory tree created (`code/agent/` with all subdirs and `__init__.py` files)
- [ ] 1.4 `code/agent/state.py` written with full `TicketState`
- [ ] 1.5 `code/agent/utils/config.py` written with all constants
- [ ] 1.6 `data/api_specs/internal_tools.json` read; `code/agent/tools/api_tools.py` written
- [ ] 1.7 Input/output schemas understood; `output.csv` header created
- [ ] 1.8 `code/main.py` stub written (Typer CLI)
- [ ] 1.9 All 4 exit checks pass
