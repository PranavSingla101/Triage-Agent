# Notes

Quick-reference orientation for working in this codebase — current facts and pointers, not
design rationale. For depth, see the docs map at the bottom.

## What this is

A LangGraph agent that triages inbound support tickets across three product domains (Claude,
DevPlatform, Visa): classifies each ticket, retrieves grounded context via hybrid BM25 + vector
search, decides whether to escalate or answer, generates a cited reply, and writes a
schema-validated output row. Runs as a CSV batch job or a paste-one-ticket-at-a-time terminal tool.

**Status:** prototype, hardening toward production.

## Quick facts

| | |
|---|---|
| Orchestration | LangGraph `StateGraph`, strictly linear, no conditional edges |
| Classify + generate | `gpt-5-nano` (OpenAI), structured output |
| Query rewrite | `gemini-2.5-flash` (Google), temp 0 |
| Embeddings | `BAAI/bge-small-en-v1.5`, local CPU, 384-dim |
| Vector store | ChromaDB (HNSW cosine), per-product collections |
| Sparse retrieval | `rank-bm25`, pickled per-product index |
| Validation | Pydantic v2 |
| CLI | Typer |

Key thresholds (`code/agent/utils/config.py`): retrieval escalates below `0.45` cosine similarity;
confidence retroactively escalates below `0.50`; confidence = `0.40·retrieval + 0.30·classification
+ 0.30·grounding`; top 5 chunks passed to the generator.

## Pipeline

```
parse → safety → classify → rewrite → retrieve → decide → generate → validate
```

Every node is a function over one shared `TicketState` dict. No branching in the graph itself —
routing decisions are made inside nodes and recorded as state fields.

## Directory map

```
code/
├── main.py                # CLI batch runner (Typer)
├── chat.py                 # paste one ticket, get its output row (no conversation state)
├── agent/
│   ├── state.py             # TicketState TypedDict — the shared contract
│   ├── graph.py              # StateGraph wiring
│   ├── nodes/                # parser, safety, classifier, rewriter, retriever, decider,
│   │                          #   generator, validator — one file per pipeline stage
│   ├── kb/
│   │   ├── ingestion.py        # corpus → chunks → embeddings → index
│   │   └── retrieval.py        # BM25 + vector search, RRF fusion
│   ├── tools/api_tools.py    # builds tool-call actions against internal_tools.json
│   └── utils/
│       ├── config.py           # every model id, path, and threshold
│       ├── prompts.py          # CLASSIFY_SYSTEM / REWRITE_SYSTEM / GENERATE_SYSTEM
│       ├── pii.py               # regex + Luhn + spaCy NER PII detection
│       └── unicode_normalizer.py  # homoglyph/zero-width/base64 normalization for injection scanning
└── tests/                   # pytest — unicode normalizer, retrieval gate, out-of-scope
```

`data/` holds the KB corpus (Markdown, per product) plus generated indexes (`.chromadb/`,
`.bm25_cache/`, git-ignored). `support_tickets/` holds input/output CSVs.

## Running it

```bash
python code/main.py --rebuild-index -i support_tickets/support_tickets.csv -o support_tickets/output.csv
python code/chat.py                    # interactive single-ticket session
cd code && pytest                       # test suite
```

Needs `OPENAI_API_KEY` and `GOOGLE_API_KEY` in `.env`. Full flag reference and setup steps are in
the root [README.md](../../README.md).

## Known current gaps

Not a full list — see the docs below for detail. Worth knowing up front:

- `validate_output.py` is referenced by `config.py` (`OUTPUT_COLUMNS` comment) and by the README,
  but the file does not exist anywhere in the repo.
- Several nodes (`safety`, `decide`, and the embedding calls inside `retrieve`/`generate`) have no
  `try/except` of their own, so a failure there crashes the whole batch run rather than just the
  one ticket — `graph.invoke()` in `main.py` is also unwrapped.
- Injection detection is regex-based with an LLM second layer (`semantic_injection.py`) that runs
  only when the patterns come back clean. The LLM pass fails open, so an API outage silently
  degrades detection back to regex-only.
- No CI, lint/type gate, or automated eval harness yet — testing is 3 targeted unit-test files.

## Docs map

| Doc | Use it for |
|---|---|
| [README.md](../../README.md) | Setup, usage, CLI flags, output schema |
| [ARCHITECTURE.md](../ARCHITECTURE.md) | Full design: node contracts, hyperparameters, fault-tolerance matrix |
| [project-overview.md](project-overview.md) | Mission, target metrics, scope, safety guarantees |
| [Nodes-mapped.md](Nodes-mapped.md) | Per-node walkthrough of current behavior |
| [suggested-improvements.md](suggested-improvements.md) | Gap analysis, current vs. recommended per node |
| [roadmap.md](roadmap.md) | Phased plan to close those gaps — the active backlog |
| [progress-tracker.md](progress-tracker.md) | Build history and notable fixes, oldest to newest |
| [senior-eng-fixes.md](../../senior-eng-fixes.md) | Decision-logic, failure-handling, and state-ownership review |
