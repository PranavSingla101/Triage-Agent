# Support Triage Agent — Setup & Run Instructions

Processes support tickets across three domains (Claude, DevPlatform, Visa) using a hybrid RAG pipeline. Reads from `support_tickets/support_tickets.csv`, writes 14 output columns to `support_tickets/output.csv`.

---

## Prerequisites

- Python 3.10+
- `OPENAI_API_KEY` — used for classify and generate nodes (`gpt-5-nano`)
- `GOOGLE_API_KEY` — used for query rewrite node (`gemini-2.5-flash`)

---

## Installation

```bash
# From repo root
python -m venv .venv

# Windows
.venv\Scripts\activate

# macOS / Linux
source .venv/bin/activate

pip install -r code/requirements.txt

# Required NLP model downloads
python -m spacy download en_core_web_sm
python -m nltk.downloader stopwords
```

---

## Configuration

```bash
cp .env.example .env
```

Edit `.env`:

```ini
OPENAI_API_KEY=sk-...
GOOGLE_API_KEY=AIzaSy...
```

Optional overrides (defaults shown):

```ini
TICKETS_INPUT=support_tickets/support_tickets.csv
TICKETS_OUTPUT=support_tickets/output.csv
DATA_DIR=data
```

---

## Running the Agent

### Full run (all tickets)

```bash
python code/main.py
```

On first run, the agent builds a local ChromaDB vector index and BM25 pickles from the `data/` corpus. This takes ~2–4 minutes. Subsequent runs load from cache and skip unchanged files (SHA-256 diff).

**Runtime:** ~1.5–2 minutes for 79 tickets after index is built.  
**Time limit:** 3 minutes (per evaluation spec).

### Custom input / output CSV

Use `--input` / `-i` and `--output` / `-o` to supply any CSV paths instead of the defaults:

```bash
python code/main.py --input path/to/my_tickets.csv --output path/to/results.csv
```

The input file must have at least the columns `Issue`, `Subject`, and `Company`. The output file is created (with headers) if it does not exist. Example with short flags:

```bash
python code/main.py -i tickets_batch2.csv -o out_batch2.csv
```

### Single ticket

```bash
python code/main.py --ticket-id 0
```

Processes only the row at 0-based index `0`. Works with custom paths too:

```bash
python code/main.py -i my_tickets.csv -o my_output.csv --ticket-id 3
```

### Resume interrupted run

```bash
python code/main.py --resume
```

Reads existing output CSV, skips already-written rows by index. Works with custom paths:

```bash
python code/main.py -i my_tickets.csv -o my_output.csv --resume
```

### Dry run (no writes, prints JSON to stdout)

```bash
python code/main.py --dry-run
python code/main.py --ticket-id 5 --dry-run
python code/main.py -i my_tickets.csv --dry-run
```

### Force rebuild KB index

```bash
python code/main.py --rebuild-index
```

Deletes ChromaDB collections and BM25 pickles, re-indexes all corpus files from scratch.

### CLI flags reference

| Flag | Short | Default | Description |
|---|---|---|---|
| `--input` | `-i` | `support_tickets/support_tickets.csv` | Path to input tickets CSV |
| `--output` | `-o` | `support_tickets/output.csv` | Path to write output CSV |
| `--ticket-id` | | `None` | Process single row by 0-based index |
| `--resume` | | `False` | Skip rows already present in output CSV |
| `--dry-run` | | `False` | Print output rows as JSON; do not write |
| `--rebuild-index` | | `False` | Force re-index corpus from scratch |

---

## Output Schema

All 14 columns are written to `support_tickets/output.csv`:

| Column | Type | Description |
|---|---|---|
| `issue` | str | Original issue JSON |
| `subject` | str | Ticket subject |
| `company` | str | Company field from input |
| `response` | str | User-facing reply (grounded or template) |
| `product_area` | str | `Claude` / `DevPlatform` / `Visa` / `None` |
| `status` | enum | `replied` or `escalated` |
| `request_type` | enum | `product_issue`, `feature_request`, `bug`, or `invalid` |
| `justification` | str | Classifier reasoning (1–2 sentences) |
| `confidence_score` | float | 0.0–1.0 weighted score |
| `source_documents` | str | Pipe-delimited relative KB paths used |
| `risk_level` | enum | `low`, `medium`, `high`, or `critical` |
| `pii_detected` | str | `"true"` or `"false"` |
| `language` | str | ISO 639-1 code (e.g. `en`, `fr`, `es`) |
| `actions_taken` | str | JSON array of tool calls |

### Confidence score formula

```
confidence = 0.40 × retrieval_score
           + 0.30 × classification_confidence
           + 0.30 × grounding_score
```

Overrides: `invalid`, `out_of_scope`, and confirmed adversarial tickets all receive `confidence = 1.0`. Tickets with `confidence < 0.50` that were marked `replied` are retroactively escalated.

---

## Validate Output Format

```bash
python code/validate_output.py
```

Checks column names, enum values, and row count. Does not evaluate response quality.

---

## Codebase Layout

```
code/
├── main.py                      # CLI entry point (Typer)
├── validate_output.py           # Format-only validation script
├── requirements.txt
├── README.md                    # This file
├── ARCHITECTURE.MD              # Full design documentation
└── agent/
    ├── graph.py                 # LangGraph StateGraph wiring
    ├── state.py                 # TicketState TypedDict
    ├── kb/
    │   ├── ingestion.py         # Corpus parsing, chunking, embedding, ChromaDB + BM25 indexing
    │   └── retrieval.py         # BM25 search, vector search, RRF fusion, reranker
    ├── nodes/
    │   ├── parser.py            # JSON decode + control-char sanitization
    │   ├── safety.py            # PII detection + adversarial input scanning
    │   ├── classifier.py        # gpt-5-nano structured classification
    │   ├── rewriter.py          # gemini-2.5-flash query optimization
    │   ├── retriever.py         # KB lookup executor
    │   ├── decider.py           # Escalation rules + tool selection
    │   ├── generator.py         # Response generation + grounding + PII redaction
    │   └── validator.py         # Confidence scoring + output schema normalization
    ├── tools/
    │   └── api_tools.py         # build_action(): validates against internal_tools.json
    └── utils/
        ├── config.py            # All hyperparameters and paths
        ├── prompts.py           # CLASSIFY_SYSTEM, REWRITE_SYSTEM, GENERATE_SYSTEM
        ├── pii.py               # Regex + Luhn + spaCy NER PII detection
        ├── unicode_normalizer.py # Homoglyph/encoding canonicalization for injection scanning
        └── logging_setup.py     # Structured logging to log.txt
```

---

## Key Design Decisions

**Hybrid retrieval (BM25 + vector):** BM25 handles exact-match recall (error codes, product names); vector search handles semantic similarity. RRF fusion combines both without requiring score normalization. Top-5 chunks after reranking feed the generator.

**Retrieval skip for adversarial/invalid/out_of_scope:** These ticket types get no KB citations. Adversarial tickets would otherwise leak corpus structure; invalid/out_of_scope tickets have no relevant KB content.

**Template responses for escalation and out-of-scope:** Avoids LLM hallucination for cases where content grounding is impossible. Localized to en/es/fr/pt/de.

**Grounding via embedding cosine similarity:** Each factual claim in the LLM's response is scored against all retrieved chunks. A claim is supported if any chunk exceeds cosine similarity 0.70. This catches unsupported claims without a second LLM round-trip.

**verify_identity prerequisite:** The `decide` node always prepends `verify_identity` before `issue_refund` or `modify_subscription`. Destructive actions are never executed without prior identity verification.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ERROR: OPENAI_API_KEY not set` | Missing `.env` | `cp .env.example .env` and fill in keys |
| `ModuleNotFoundError: No module named 'spacy'` | Deps not installed | `pip install -r code/requirements.txt` |
| `OSError: Can't find model 'en_core_web_sm'` | spaCy model missing | `python -m spacy download en_core_web_sm` |
| `LookupError: nltk stopwords` | NLTK data missing | `python -m nltk.downloader stopwords` |
| Slow first run | Building KB index from scratch | Expected; subsequent runs load from cache |
| `output.csv` has wrong row count | Partial run | `python code/main.py --resume` to complete |
| Validation warnings | Format errors | `python code/validate_output.py` for detailed report |
