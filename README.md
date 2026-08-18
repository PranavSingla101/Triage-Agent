<div align="center">

# 🎧 Support Triage Agent

**A multi-domain, grounded support-ticket triage agent built on a hybrid-RAG pipeline with LangGraph.**

Classifies incoming tickets across three products, retrieves grounded knowledge-base context,
decides on escalation and tool actions, generates a citation-backed reply, and emits a
schema-validated result — all in a single, traceable graph.

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![LangGraph](https://img.shields.io/badge/orchestration-LangGraph-orange)
![RAG](https://img.shields.io/badge/retrieval-BM25%20%2B%20Vector%20(RRF)-green)
![Status](https://img.shields.io/badge/status-prototype-yellow)

</div>

---

## Table of contents

- [What it does](#what-it-does)
- [Pipeline at a glance](#pipeline-at-a-glance)
- [Tech stack](#tech-stack)
- [Quickstart](#quickstart)
- [Usage](#usage)
- [Output schema](#output-schema)
- [Project layout](#project-layout)
- [Configuration](#configuration)
- [Testing](#testing)
- [Design highlights](#design-highlights)
- [Known limitations](#known-limitations)
- [Documentation](#documentation)

---

## What it does

The agent ingests support tickets (each a JSON conversation thread) and, for every ticket:

1. **Parses** the raw conversation into turns and isolates the last user message.
2. **Screens for safety** — detects PII (regex + Luhn + spaCy NER) and prompt-injection
   attempts, with Unicode/base64 normalization to defeat obfuscated attacks.
3. **Classifies** the product area (`Claude` / `DevPlatform` / `Visa`), request type, language,
   and a calibrated confidence — via structured LLM output.
4. **Rewrites** the ticket into an optimized keyword search query.
5. **Retrieves** grounded context using **hybrid retrieval** (BM25 + vector, fused with
   Reciprocal Rank Fusion, then reranked).
6. **Decides** whether to escalate (hard rules + soft rules) and which internal tools to call.
7. **Generates** a reply grounded *only* in retrieved chunks, with per-claim grounding scores
   computed from embedding similarity — or returns a deterministic template for
   escalation / out-of-scope cases.
8. **Validates** the final row against a strict output schema, computes a weighted confidence
   score, and applies retroactive escalation when confidence is too low.

Everything flows through one shared, typed state object (`TicketState`) across a **strictly
linear LangGraph** — routing decisions live inside nodes and are recorded in state, making every
run easy to trace end to end.

### Highlights

- 🔀 **Hybrid RAG** — BM25 (exact-match recall) + dense vectors (semantic recall), combined with
  RRF so no score normalization is needed.
- 🧾 **Grounded, cited answers** — each factual claim is scored against retrieved chunks by cosine
  similarity; unsupported claims are surfaced without a second LLM round-trip.
- 🛡️ **Adversarial hardening** — homoglyph / zero-width / fullwidth / HTML-entity / URL-encoding
  normalization and base64 decoding before injection scanning.
- 🔐 **PII-aware** — detection across every turn, plus response-side redaction of user-supplied PII.
- 🧯 **Fail-safe by design** — every node degrades gracefully; a schema-validation failure still
  writes a safe escalation row instead of crashing the batch.
- 🌍 **Multilingual** — replies in the ticket's language; localized templates for en/es/fr/pt/de.

---

## Pipeline at a glance

```
CSV row
   │
   ▼
[parse]     JSON decode + control-char sanitization → turns[], last_user_message
   │
   ▼
[safety]    PII (regex/Luhn/spaCy) + injection scan on normalized text → risk_level, is_adversarial
   │
   ▼
[classify]  structured LLM output → product_area, request_type, language, confidence
   │
   ▼
[rewrite]   LLM (temp=0) → search_query (5–15 keyword string, English)
   │
   ▼
[retrieve]  BM25 + vector → RRF fusion → rerank → top-5 chunks + retrieval_score
   │         (skipped for adversarial / invalid / out_of_scope; escalates if score < 0.45)
   ▼
[decide]    hard escalation rules + soft rule + tool-chain selection
   │
   ▼
[generate]  escalation template │ out_of_scope template │ grounded LLM reply
   │         grounding scored via embedding cosine similarity (no second LLM call)
   ▼
[validate]  weighted confidence, retroactive escalation, output-enum mapping, schema check
   │
   ▼
output.csv row
```

---

## Tech stack

| Layer | Choice | Notes |
|---|---|---|
| Language | Python 3.10+ | |
| Orchestration | **LangGraph** | Linear `StateGraph`; routing recorded in state |
| Classify + Generate | `gpt-5-nano` (OpenAI) | Structured output via `beta.chat.completions.parse` |
| Query rewrite | `gemini-2.5-flash` (Google) | `temperature=0` for deterministic keywords |
| Embeddings | `BAAI/bge-small-en-v1.5` | Local CPU inference, 384-dim, L2-normalized |
| Vector store | **ChromaDB** (HNSW cosine) | Per-product collections, persistent |
| Sparse retrieval | `rank-bm25` (BM25Okapi) | Pickled per-product index |
| Validation | **Pydantic v2** | Schema enforcement at classifier and output boundaries |
| PII detection | Regex + Luhn + spaCy NER | `en_core_web_sm` |
| CLI | **Typer** | Batch runner + interactive chat |

Knowledge base: Markdown corpora for **Claude**, **DevPlatform**, and **Visa** under `data/`.

---

## Quickstart

> **Prerequisites:** Python 3.10+, an OpenAI API key, and a Google (Gemini) API key.

```bash
# 1. Clone and enter the repo
git clone <your-repo-url> && cd Triage-agent

# 2. Create a virtual environment
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r code/requirements.txt

# 4. Download required NLP models
python -m spacy download en_core_web_sm
python -m nltk.downloader stopwords

# 5. Configure secrets
cp .env.example .env               # then edit .env and add your two API keys
```

`.env` needs exactly two values:

```ini
OPENAI_API_KEY=sk-...
GOOGLE_API_KEY=AIzaSy...
```

Then run the agent on the bundled sample tickets:

```bash
python code/main.py --rebuild-index \
  --input  support_tickets/support_tickets.csv \
  --output support_tickets/output.csv
```

The first run builds the retrieval index under `data/` (a BM25 cache + a Chroma vector store);
subsequent runs reuse it and re-embed only changed corpus files (SHA-256 diff).

---

## Usage

### Batch processing (default)

```bash
python code/main.py                       # uses default input/output paths
python code/main.py -i my_tickets.csv -o results.csv
```

Input CSV must contain at least the columns `Issue`, `Subject`, and `Company`.

### Interactive chat

```bash
python code/chat.py                        # ad-hoc, single-ticket terminal session
```

### Common flags

| Flag | Short | Default | Description |
|---|---|---|---|
| `--input` | `-i` | `support_tickets/support_tickets.csv` | Input tickets CSV |
| `--output` | `-o` | `support_tickets/output.csv` | Output CSV |
| `--ticket-id` | | `None` | Process a single row by 0-based index |
| `--resume` | | `False` | Skip rows already present in the output CSV |
| `--dry-run` | | `False` | Print output rows as JSON; write nothing |
| `--rebuild-index` | | `False` | Force a full corpus re-index |

```bash
python code/main.py --ticket-id 0 --dry-run     # inspect a single ticket, no writes
python code/main.py --resume                     # continue an interrupted batch
```

---

## Output schema

Each ticket produces one CSV row with 14 columns:

| Column | Type | Description |
|---|---|---|
| `issue` | str | Original issue JSON |
| `subject` | str | Ticket subject |
| `company` | str | Company field from input |
| `response` | str | User-facing reply (grounded or template) |
| `product_area` | str | `Claude` / `DevPlatform` / `Visa` / `None` |
| `status` | enum | `replied` \| `escalated` |
| `request_type` | enum | `product_issue` \| `feature_request` \| `bug` \| `invalid` |
| `justification` | str | Classifier reasoning (1–2 sentences) |
| `confidence_score` | float | 0.0–1.0 weighted score |
| `source_documents` | str | Pipe-delimited KB paths used |
| `risk_level` | enum | `low` \| `medium` \| `high` \| `critical` |
| `pii_detected` | str | `"true"` \| `"false"` |
| `language` | str | ISO 639-1 code |
| `actions_taken` | str | JSON array of tool calls |

**Confidence score:**

```
confidence = 0.40 × retrieval_score
           + 0.30 × classification_confidence
           + 0.30 × grounding_score
```

`invalid`, `out_of_scope`, and confirmed-adversarial tickets are pinned to `1.0`. Any ticket that
was `replied` but scores below `0.50` is retroactively escalated.

**Internal tools** (`data/api_specs/internal_tools.json`): `issue_refund`, `reset_password`,
`lock_account`, `escalate_to_human`, `modify_subscription`, `verify_identity`, `log_resolution`,
`out_of_scope`. `verify_identity` is always prepended before any destructive action.

---

## Project layout

```
.
├── code/                          # the agent
│   ├── main.py                    # CLI batch runner (Typer)
│   ├── chat.py                    # interactive terminal chat
│   ├── requirements.txt
│   ├── ARCHITECTURE.md            # full design documentation
│   ├── agent/
│   │   ├── graph.py               # LangGraph StateGraph wiring
│   │   ├── state.py               # TicketState TypedDict
│   │   ├── kb/                    # ingestion + hybrid retrieval
│   │   ├── nodes/                 # parse, safety, classify, rewrite,
│   │   │                          #   retrieve, decide, generate, validate
│   │   ├── tools/                 # build_action() against internal_tools.json
│   │   └── utils/                 # config, prompts, pii, unicode_normalizer, logging
│   └── tests/                     # unit tests
├── data/                          # KB corpus (Claude / DevPlatform / Visa) + api_specs
│                                  #   generated indexes live here too (.chromadb, .bm25_cache)
└── support_tickets/               # input CSV(s); output.csv is generated
```

---

## Configuration

All hyperparameters live in [code/agent/utils/config.py](code/agent/utils/config.py):

| Parameter | Default | Meaning |
|---|---|---|
| `RETRIEVAL_ESCALATION_THRESHOLD` | `0.45` | Escalate below this best cosine similarity |
| `CONF_ESCALATION_THRESHOLD` | `0.50` | Retroactively escalate below this confidence |
| `GROUNDING_SIM_THRESHOLD` | `0.70` | Min cosine similarity for a claim to count as supported |
| `RERANK_TOP_K` | `5` | Chunks passed to the generator |
| `RRF_K` | `60` | Reciprocal Rank Fusion constant |
| `CHUNK_MAX_TOKENS` / `CHUNK_OVERLAP_TOKENS` | `400` / `64` | Chunking window |

Secrets come only from environment variables (`OPENAI_API_KEY`, `GOOGLE_API_KEY`) — never hardcoded.

---

## Testing

```bash
pip install pytest
cd code && pytest
```

Current coverage focuses on the highest-risk logic:

- `tests/test_unicode_normalizer.py` — homoglyph / encoding canonicalization
- `tests/test_retrieval_gate.py` — retrieval skip/escalation gating
- `tests/test_out_of_scope.py` — out-of-scope classification and templating

---

## Design highlights

- **Hybrid retrieval + RRF** — BM25 catches exact matches (error codes, product names); vectors
  catch paraphrase; RRF fuses them without score normalization.
- **Deterministic grounding** — claims are scored against *all* retrieved chunks by embedding
  similarity, so a forgotten citation isn't penalized and mis-citations are surfaced in the audit.
- **Template short-circuits** — escalation and out-of-scope replies are localized templates, not
  LLM calls, so the model can never hallucinate a capability the service doesn't have.
- **Retrieval gating** — adversarial / invalid / out-of-scope tickets skip retrieval entirely so
  no KB paths leak into `source_documents`.
- **Fail-safe validation** — an `OutputRow` schema failure writes a safe escalation row instead of
  crashing the batch; `--resume` recovers from interruptions by index.

See [code/ARCHITECTURE.md](code/ARCHITECTURE.md) for node-by-node detail, the fault-tolerance
matrix, and a candid self-assessment.

---

## Known limitations

This is a prototype with documented rough edges (full list in
[ARCHITECTURE.md](code/ARCHITECTURE.md#known-limitations-and-trade-offs)):

- **Injection defense is blocklist-based** — paraphrased or cross-language injections can slip past
  the regex pattern families; there is no semantic second layer yet.
- **Tool selection is keyword-driven** — it can over-trigger (e.g. emitting a refund action on a
  ticket that only mentions a number).
- **Non-deterministic generation** — `gpt-5-nano` runs at its default temperature, so reply text
  and grounding can vary slightly between runs.
- **PII detector over-flags** — spaCy NER raises false positives on place/brand names.

For a prioritized, concrete plan to close these, see the engineering review in
[senior-eng-fixes.md](senior-eng-fixes.md).

---

## Documentation

| Doc | Purpose |
|---|---|
| [code/ARCHITECTURE.md](code/ARCHITECTURE.md) | Node-by-node design, fault tolerance, self-assessment |
| [senior-eng-fixes.md](senior-eng-fixes.md) | Agent-quality review: decision, failure, adversarial, state |

---

<div align="center">
<sub>Built with LangGraph · ChromaDB · BM25 · Pydantic</sub>
</div>
