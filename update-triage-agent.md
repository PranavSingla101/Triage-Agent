# Update Plan — Support Triage Agent

**Author:** Pranav Singla
**Date:** 2026-07-01
**Purpose:** A two-part working document — (1) a repeatable plan for *reading and understanding* this codebase, and (2) a proposal for a *better project structure* with the production standards to adopt and document.

> This is a planning/reference document. Nothing here changes code. Each recommendation is tagged with effort (S/M/L) and priority (P0/P1/P2) so it can be executed incrementally.

---

## 0. TL;DR

The agent itself is well-designed: clean linear LangGraph pipeline, explicit shared state, documented trade-offs, defense-in-depth safety. The gaps are almost entirely **around** the code, not in it:

- **No packaging** — both entry points hack `sys.path`; there is no `pyproject.toml`, no installable package, no console entry point.
- **Config is not typed** — `pydantic-settings` is a declared dependency but unused; `config.py` reads `os.environ` directly with fragile `parents[3]` path math.
- **State drift between the two entry points** — `main.py` and `chat.py` build *different* `TicketState` dicts (see §3.1). This is a latent bug.
- **Thin, uneven test coverage** — 3 test files cover unicode/out-of-scope/retrieval-gate; classifier, decider, generator, validator, parser, safety, and PII have no unit tests.
- **No CI, no lint/type gates, no container, no eval harness** — despite `.mypy_cache`/`.ruff_cache` being git-ignored (tools are used ad-hoc but not enforced).
- **Documentation drift** — `validate_output.py` is documented but missing; `DOCS/` holds 13 `Data-flow-N.md` files and stale `MLE-hiring` references.

Fixing the scaffolding (packaging, typed config, CI, tests, eval) is what turns a strong prototype into a production service.

---

# PART 1 — How to Read & Study This Project

A systematic reading order so anyone (or any agent) can build an accurate mental model fast, instead of opening files at random.

## 1.1 Read in dependency order, outside-in

| Step | File(s) | What you learn | Why this order |
|---|---|---|---|
| 1 | [README.md](README.md), [code/README.md](code/README.md) | What it does, how to run it, output schema | Orientation before code |
| 2 | [code/ARCHITECTURE.md](code/ARCHITECTURE.md) | The full pipeline, node-by-node contracts, hyperparameters, known limitations | This is the single best map of the system — read it fully |
| 3 | [code/agent/state.py](code/agent/state.py) | `TicketState` — the shared contract every node reads/writes | Every node is just a function `TicketState → TicketState`; learn the vocabulary first |
| 4 | [code/agent/graph.py](code/agent/graph.py) | The wiring: `parse → safety → classify → rewrite → retrieve → decide → generate → validate` | Linear graph, no conditional edges; routing lives *inside* nodes |
| 5 | [code/agent/utils/config.py](code/agent/utils/config.py) | Every path, model id, threshold, and weight | All the "magic numbers" are here in one place |
| 6 | The 8 nodes in pipeline order | Actual behavior of each stage | Read them in the order the graph runs them |
| 7 | [code/agent/kb/ingestion.py](code/agent/kb/ingestion.py) → [retrieval.py](code/agent/kb/retrieval.py) | How the corpus becomes an index, and how a query hits it | Retrieval is the heart of the RAG loop |
| 8 | [code/agent/utils/](code/agent/utils/) (`prompts.py`, `pii.py`, `unicode_normalizer.py`) | The heavy-lifting helpers nodes delegate to | Read on demand when a node references them |
| 9 | [code/main.py](code/main.py), [code/chat.py](code/chat.py) | The two drivers (batch CSV vs. interactive) | They *build the state and invoke the graph*; read last |
| 10 | [code/tests/](code/tests/) | Executable specification of the parts that are tested | Tests show intended behavior at the boundaries |

## 1.2 The one mental model to hold

> **Everything is a pure-ish function over one `TicketState` TypedDict.** The graph is a straight line. There are no branches in the graph — every decision (escalate? which tool? which response path?) is made *inside a node* and recorded as a field on the state. To understand any behavior, find which node writes the field, then find who reads it.

Keep [ARCHITECTURE.md](code/ARCHITECTURE.md) §"TicketState" and §"Node Details" open side-by-side while reading the nodes.

## 1.3 Trace one ticket end-to-end (highest-leverage exercise)

Run a single ticket in dry-run and watch the fields populate:

```bash
cd code
python main.py --rebuild-index --ticket-id 0 --dry-run
```

Then re-read each node with that ticket's values in mind. This is worth more than reading all files twice.

## 1.4 Reading the knowledge base itself

The corpus under [data/](data/) is the agent's world. Each product has an `index.md` — start there:
- [data/claude/index.md](data/claude/index.md), [data/devplatform/index.md](data/devplatform/index.md), [data/visa/index.md](data/visa/index.md)
- Every `.md` has YAML frontmatter (`title`, `last_updated`, breadcrumbs) that ingestion parses into chunk headers `[Product | Topic | Article]`.
- [data/api_specs/internal_tools.json](data/api_specs/internal_tools.json) is the contract the `decide`/`generate` nodes must conform tool calls to.

## 1.5 What to be skeptical of while reading

- **`DOCS/`** — 13 `Data-flow-N.md` files plus `Bugs.md`/`Notes.md`/`roadmap.md` contain stale references to the old `MLE-hiring` challenge repo (see [migration_check.md](migration_check.md)). Treat them as historical, not authoritative. **[ARCHITECTURE.md](code/ARCHITECTURE.md) is the source of truth.**
- **The two entry points are not in sync** — do not assume `chat.py` and `main.py` build identical state (see §3.1).
- **`config.py:8`** still comments `# MLE-hiring/` — the path math is correct but the label is stale.

---

# PART 2 — Concrete Findings (grounded in the current code)

These are specific, verifiable issues found while reading — fix these first, before any restructure.

## 3.1 P0 — `TicketState` drift between the two entry points

`main.py` and `chat.py` each hand-build a full `TicketState` dict, and they disagree:

- [main.py](code/main.py) seeds `"chunk_embeddings": []` but **omits** `claim_audit`.
- [chat.py](code/chat.py) seeds `claim_audit=[]` but **omits** `chunk_embeddings`.
- [state.py](code/agent/state.py) declares **both** `chunk_embeddings` and `claim_audit`.

`TypedDict` gives no runtime guarantee, so whichever field a node assumes is present can be missing depending on which driver launched it. **Fix:** add a single `initial_state(raw_issue, subject, company) -> TicketState` factory (e.g. in `state.py`) and have both entry points call it. This makes the state contract impossible to drift. **(S / P0)**

## 3.2 P0 — Documented `validate_output.py` does not exist

[code/README.md](code/README.md) documents `python code/validate_output.py` (twice), but the file is absent (also flagged in [migration_check.md](migration_check.md)). Either restore it or remove the doc references. An output-format validator is genuinely useful for CI — recommend **restoring it** and wiring it into the test suite. **(S / P0)**

## 3.3 P1 — Typed settings instead of module-level constants

`pydantic-settings==2.5.2` is already in [requirements.txt](code/requirements.txt) but unused. [config.py](code/agent/utils/config.py) reads `os.environ` directly and derives paths from `parents[3]` (breaks if the tree depth changes). Replace with a `BaseSettings` class: env vars validated at startup, typed thresholds, one clear failure if a key is missing. **(M / P1)**

## 3.4 P1 — Stale comment / label

[config.py:8](code/agent/utils/config.py#L8) `# MLE-hiring/` and the `config.py:33` comment referencing `gpt-5-mini` while the model constant is `gpt-5-nano`. Small, but these mislead readers. **(S / P1)**

## 3.5 P2 — `DOCS/` cleanup

Collapse the 13 `Data-flow-N.md` files into one `docs/data-flow.md` (or delete — `ARCHITECTURE.md` supersedes them), and remove dead `MLE-hiring`/`log.txt`/`AGENTS.md` references. Keep `roadmap.md` and `progress-tracker.md` if still live. **(M / P2)**

---

# PART 3 — Proposed Better Structure

## 4.1 Problems with the current layout

- The extra **`code/`** wrapper adds a directory level for no benefit and forces the `sys.path.insert` hack in both entry points.
- **No package boundary** — you cannot `pip install -e .` or `import triage_agent`; imports only work by manipulating `sys.path`.
- **`data/`** mixes the *source corpus* (versioned) with *generated indexes* (`.chromadb/`, `.bm25_cache/`, `.index_manifest.json`) — correct that they're git-ignored, but they live inside a "source" dir.
- **Pydantic models are scattered** — `ClassificationOutput` in the classifier, `OutputRow` in the validator, tool schemas in `api_tools.py`. There is no single `schemas/` home.
- **No place for**: entry-point console scripts, an eval/regression harness, CI config, container files.

## 4.2 Target tree (`src/` layout, installable package)

```
triage-agent/
├── pyproject.toml              # packaging, deps, tool config (ruff/mypy/pytest) — replaces requirements.txt
├── README.md
├── .env.example
├── .pre-commit-config.yaml
├── Dockerfile
├── .dockerignore
├── .github/
│   └── workflows/ci.yml        # lint + type + test + build on every push/PR
├── docs/
│   ├── ARCHITECTURE.md         # (moved up from code/)
│   ├── data-flow.md            # (13 Data-flow-N.md collapsed to one)
│   ├── runbook.md              # NEW: on-call / operational guide
│   └── decisions/              # NEW: ADRs (Architecture Decision Records)
├── src/
│   └── triage_agent/
│       ├── __init__.py
│       ├── __main__.py         # `python -m triage_agent`
│       ├── cli.py              # Typer app (was main.py) — no sys.path hacks
│       ├── chat.py             # interactive REPL
│       ├── graph.py
│       ├── state.py            # TicketState + initial_state() factory
│       ├── settings.py         # pydantic-settings BaseSettings (was config.py)
│       ├── schemas/            # NEW: all Pydantic models in one place
│       │   ├── classification.py
│       │   ├── output_row.py
│       │   └── tools.py
│       ├── nodes/              # parse, safety, classify, rewrite, retrieve, decide, generate, validate
│       ├── kb/                 # ingestion.py, retrieval.py
│       ├── tools/              # api_tools.py
│       ├── prompts/            # prompts.py (or split per node)
│       └── utils/              # pii.py, unicode_normalizer.py, logging_setup.py
├── data/                       # SOURCE corpus only (versioned)
│   ├── claude/  devplatform/  visa/  api_specs/
├── var/                        # NEW: generated artifacts (git-ignored)
│   └── index/                  # .chromadb/, .bm25_cache/, manifest
├── support_tickets/            # input CSVs (output.csv git-ignored)
├── tests/                      # unit + integration + eval
│   ├── unit/                   # one file per node + utils
│   ├── integration/            # full-graph on fixture tickets
│   └── eval/                   # regression harness + golden outputs
└── eval/
    └── golden_tickets.csv      # labeled tickets + expected fields for regression
```

## 4.3 Why each change

| Change | Payoff |
|---|---|
| `src/` layout + `pyproject.toml` | `pip install -e .` works; **deletes the `sys.path.insert` hack**; enables console entry points (`triage-agent run ...`); makes the package importable for tests and any future API service |
| `settings.py` via `pydantic-settings` | Typed, validated config; fail-fast on missing keys; no `parents[3]` fragility |
| `schemas/` | One home for the data contracts (`ClassificationOutput`, `OutputRow`, tool schemas) — easy to find, version, and reuse |
| `state.py` factory | Kills the entry-point drift (§3.1) |
| `data/` (source) vs `var/index/` (generated) | Clean separation of versioned corpus from regenerable artifacts |
| `docs/` at root + ADRs | Design docs are discoverable; decisions are captured with rationale |
| `tests/{unit,integration,eval}` | Room for coverage the current 3 files don't provide |

## 4.4 Migration is mechanical and low-risk

1. Add `pyproject.toml`; move `code/agent/` → `src/triage_agent/`; move `code/main.py` → `src/triage_agent/cli.py`.
2. Delete both `sys.path.insert` lines; fix imports to `from triage_agent...`.
3. Replace `config.py` with `settings.py` (`BaseSettings`); repoint `DATA_DIR`/index dirs to `var/index/`.
4. Add the `initial_state()` factory; call it from `cli.py` and `chat.py`.
5. `pip install -e .`; run the existing tests + a one-ticket dry-run to confirm parity.

Do it as one branch, verify with the §1.3 smoke test, keep the diff reviewable.

---

# PART 4 — Production Standards to Adopt (and document)

These are the standards to implement *and* write up in `README.md` / `docs/` so reviewers can see they were considered.

## 5.1 Packaging & dependency management **(P0)**
- `pyproject.toml` with pinned deps (already pinned in `requirements.txt` — port them).
- Lockfile (`uv.lock` / `pip-tools` `requirements.lock`) for reproducible installs.
- Console entry points: `triage-agent` and `triage-chat`.
- Pin Python (`requires-python = ">=3.10"`) and document the exact tested version (3.11 per the caches present).

## 5.2 Configuration & secrets **(P0)**
- Typed `pydantic-settings`; **no secrets in code, ever** (already the case — keep it).
- Document required vars in `.env.example` and README; fail fast with a clear message (already done in `main.py`).
- For deployment: pull secrets from a manager (AWS Secrets Manager / GCP Secret Manager / Vault), not a `.env` on the box.

## 5.3 Testing **(P0)**
- **Unit tests per node** — classifier, decider, generator, validator, parser, safety, PII currently have none. Mock the LLM calls; assert the state transitions and threshold logic.
- **Integration test** — run the full graph on a handful of fixture tickets (parse→validate) with LLMs mocked or a `--dry-run` recording.
- **Coverage gate** in CI (start at a realistic floor, e.g. 60%, ratchet up).
- Add `pytest.ini`/`[tool.pytest.ini_options]` config (none exists today).
- Restore `validate_output.py` and assert output-schema conformance in CI (§3.2).

## 5.4 Evaluation & regression harness **(P1)** — most valuable for an LLM app
- The self-assessment in [ARCHITECTURE.md](code/ARCHITECTURE.md) (dimension ratings, hardest tickets, failure modes) is currently a *manual, one-off* exercise. Turn it into an **automated eval**:
  - `eval/golden_tickets.csv`: labeled tickets with expected `product_area`, `status`, `request_type`, `should_escalate`, `pii_detected`.
  - A harness that runs the graph and reports precision/recall on escalation, classification accuracy, PII false-positive rate (currently ~40% per the self-assessment), and grounding score distribution.
  - Run it in CI (or nightly) to catch regressions when prompts/thresholds change.
- Track the metrics the self-assessment already names as weak: **adversarial robustness, tool-calling precision, PII FP rate.**

## 5.5 Observability **(P1)**
- **Structured logging** (JSON) with a per-ticket correlation id; the current `logging_setup.py` writes to `log.txt` — good start, make it structured.
- **LLM tracing** — LangGraph integrates with LangSmith / OpenTelemetry; trace each node's latency, tokens, and cost. Essential for an 8-node LLM pipeline.
- **Cost & token accounting** per ticket (two LLM providers + local embeddings) — log it, and surface aggregate cost per batch.
- **Error monitoring** — Sentry (or equivalent) for uncaught exceptions in the generate/classify nodes.
- **Metrics** — escalation rate, avg confidence, avg latency, retrieval-miss rate as time series.

## 5.6 Reliability & performance **(P1)**
- **Retries with backoff** on LLM calls — `MAX_RETRIES=3` is defined in config but confirm it's actually applied to the OpenAI/Gemini calls; use exponential backoff + jitter (e.g. `tenacity`).
- **Timeouts** on every external call; the README cites a 3-minute batch budget — enforce per-call timeouts so one hung request can't blow it.
- **Batch concurrency** — `main.py` processes tickets in a strictly sequential `for` loop. Independent tickets can run concurrently (bounded thread/async pool) — large latency win within rate limits.
- **Rate-limit handling** — honor `429`/`Retry-After` from both providers.
- **Idempotent resume** — already present via `--resume`; keep it.

## 5.7 CI/CD **(P0)**
- `.github/workflows/ci.yml`: `ruff` (lint+format) → `mypy` (types) → `pytest` (unit+integration) → `validate_output` → build. The `.mypy_cache`/`.ruff_cache` in `.gitignore` show the tools are used locally but **not enforced** — enforce them.
- `.pre-commit-config.yaml` for the same checks locally.
- Cache the model/index build in CI to keep runs fast.

## 5.8 Containerization & deployment **(P2)**
- `Dockerfile` (multi-stage: build deps → slim runtime) pre-baking the spaCy/NLTK model downloads (currently a manual post-install step in the README).
- Pre-build or mount the KB index (`var/index/`) so cold starts don't rebuild for 2–4 minutes.
- Optional **FastAPI service** wrapping `graph.invoke` for real-time triage (today it's CLI + REPL only) — enables horizontal scaling and a health/readiness endpoint.

## 5.9 Data & KB governance **(P2)**
- Version the corpus (git already does) and record index provenance in the manifest (corpus commit hash → index build).
- Document the ingestion/chunking parameters (already in `config.py` + ARCHITECTURE.md) — keep them as the single source.
- A `--verify-index` command that checks every `source_path` on disk still exists (the retriever already drops missing ones at query time; make it a startup check too).

## 5.10 Security **(P1)** — already strong; formalize it
- The safety layer (unicode normalization, injection families, base64 rescanning, PII+Luhn+NER) is a genuine strength — **document the threat model** in `docs/` and add adversarial tickets to the eval set (§5.4), directly targeting the known misses named in ARCHITECTURE.md (multilingual injection, subject-field injection, authority impersonation).
- Add `bandit`/`pip-audit` (dependency CVE scan) to CI.
- Never log raw PII — confirm `logging_setup.py` redacts before writing.

---

# PART 5 — Suggested Phasing

| Phase | Scope | Items |
|---|---|---|
| **P0 — Correctness & foundation** | 1–2 days | §3.1 state factory, §3.2 restore validator, `pyproject.toml` + `src/` layout (§4), CI skeleton (§5.7), typed settings (§5.2) |
| **P1 — Confidence & visibility** | ~1 week | Per-node unit tests (§5.3), eval harness (§5.4), observability/tracing + cost (§5.5), retries/timeouts/concurrency (§5.6), security threat-model doc (§5.10) |
| **P2 — Deployment & polish** | as needed | Dockerfile + optional FastAPI (§5.8), `DOCS/` cleanup (§3.5), KB governance (§5.9), ratchet coverage gate |

---

# Appendix A — Standards Checklist (paste into README/docs)

- [ ] Installable package (`pyproject.toml`, `src/` layout, console scripts) — no `sys.path` hacks
- [ ] Typed config via `pydantic-settings`; secrets from env/secret-manager only
- [ ] Single `initial_state()` factory; both entry points use it
- [ ] Unit tests per node + integration test; coverage gate in CI
- [ ] Automated eval/regression harness with golden tickets
- [ ] Structured JSON logging + LLM tracing (LangSmith/OTel) + cost/token accounting
- [ ] Retries w/ backoff, per-call timeouts, bounded batch concurrency
- [ ] CI: ruff + mypy + pytest + output-schema validation + pip-audit/bandit
- [ ] Pre-commit hooks mirroring CI
- [ ] Dockerfile (models + index pre-baked); optional FastAPI service + health checks
- [ ] Documented threat model + adversarial tickets in the eval set
- [ ] `data/` (source) separated from `var/index/` (generated); index provenance recorded
- [ ] `ARCHITECTURE.md` is the single source of truth; stale `DOCS/`/`MLE-hiring` refs removed
```