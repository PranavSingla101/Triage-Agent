# Phase 11 — CLI Wiring (Typer)

**Roadmap reference:** Phase 11, tasks 11.1–11.4  
**Status:** Tasks 11.1 / 11.2 / 11.3 — **already complete** in `code/main.py`.  
Task 11.4 (structured JSON logging) — **not yet done**.

---

## Current State

`code/main.py` already implements the following from the roadmap:

| Task | Item | Done? |
|---|---|---|
| 11.1 | `--input`, `--output`, `--resume`, `--ticket-id`, `--dry-run`, `--rebuild-index` | ✅ |
| 11.2 | Startup sequence: load .env → validate keys → build_index → compile graph → process | ✅ |
| 11.3 | `tqdm` progress bar over ticket loop | ✅ |
| 11.4 | Structured JSON-lines logging to `log.txt`, PII stripped | ❌ |

All nodes (`classifier`, `rewriter`, `retriever`, `decider`, `generator`, `validator`, `safety`) already use
`logging.getLogger(__name__)` with `logger.info(...)` calls. But the root logger is never configured —
those messages go nowhere. Task 11.4 is to wire a proper root logging configuration so every `logger.info/warning/error`
in the entire pipeline is captured as a JSON line in `log.txt`, with PII fields redacted.

---

## Task 11.4 — Structured JSON Logging

### What to build

A single logging setup function that:
1. Creates a `JsonLineFormatter` — formats each `LogRecord` as a compact JSON object on one line.
2. Attaches a `FileHandler` targeting `log.txt` (in the repo root, gitignored) and a `StreamHandler`
   for the terminal (human-readable, not JSON).
3. Applies PII field redaction before any log record is written.
4. Is called once, at the start of `main.py`'s `run()` function, before any node imports run.

### Where to put it

New file: `code/agent/utils/logging_setup.py`

Called from `main.py` like:
```python
from agent.utils.logging_setup import configure_logging
configure_logging(log_file=Path("log.txt"))
```

---

## Step-by-step implementation

### Step 1 — Create `code/agent/utils/logging_setup.py`

**Purpose:** centralised logging configuration — one call wires the whole pipeline.

```
code/agent/utils/logging_setup.py
```

#### 1a — `JsonLineFormatter` class

Subclass `logging.Formatter`. Override `format(record)`:
- Build a dict with these keys every time:
  ```
  ts        – ISO-8601 timestamp (record.asctime with microseconds)
  level     – record.levelname  ("INFO", "WARNING", "ERROR")
  logger    – record.name       (e.g. "agent.nodes.classifier")
  msg       – _redact(record.getMessage())
  ```
- If `record.exc_info` is set, add `"exc"` key with the formatted traceback (one-liner, no raw secrets).
- Call `_redact()` on the final message string before serialising.
- Return `json.dumps(obj, ensure_ascii=False)`.

#### 1b — `_redact(text: str) -> str` helper

Apply regex substitutions (same patterns as `pii.py`) to mask values in log lines:
- Credit card numbers → `[CC-REDACTED]`
- SSNs (`\d{3}-\d{2}-\d{4}`) → `[SSN-REDACTED]`
- Email addresses → `[EMAIL-REDACTED]`
- Phone numbers (10+ digit sequences) → `[PHONE-REDACTED]`
- API key patterns (`sk-[A-Za-z0-9]{20,}`, `AIza[A-Za-z0-9_-]{35}`) → `[KEY-REDACTED]`

This is the last-defence line — PII should already be stripped by `safety.py`, but any raw value
that leaks into a log message (e.g. from a traceback) is caught here.

#### 1c — `configure_logging(log_file: Path, level: int = logging.INFO)` function

```python
def configure_logging(log_file: Path, level: int = logging.INFO) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)

    json_handler = logging.FileHandler(log_file, encoding="utf-8")
    json_handler.setFormatter(JsonLineFormatter())

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(
        logging.Formatter("%(levelname)s  %(name)s  %(message)s")
    )
    console_handler.setLevel(logging.WARNING)   # terminal: warnings and above only

    root = logging.getLogger()
    root.setLevel(level)
    root.addHandler(json_handler)
    root.addHandler(console_handler)
```

Key decisions:
- **File handler**: `INFO` and above → captures every structured log from every node.
- **Console handler**: `WARNING` and above → terminal stays quiet during normal runs; errors/warnings still visible.
- Root logger level set to `INFO` so child loggers inherit correctly without per-logger setLevel calls.
- `ensure_ascii=False` in `json.dumps` — support non-ASCII content (multi-language tickets).

---

### Step 2 — Wire `configure_logging` into `main.py`

In `main.py`, inside `run()`, call `configure_logging` **immediately after** `load_dotenv()` and **before** any agent imports:

```python
from agent.utils.logging_setup import configure_logging
configure_logging(log_file=Path(__file__).resolve().parent.parent / "log.txt")
```

Why before agent imports: some modules (e.g. `kb/ingestion.py`) may log at module-level or in `build_index()`.
Configuring the logger first means those messages are captured.

The `log.txt` path resolves to `MLE-hiring/log.txt` (one level above `code/`), already gitignored.

---

### Step 3 — Verify existing node loggers need no changes

All 8 nodes use:
```python
logger = logging.getLogger(__name__)
logger.info(...)
```

Because `configure_logging` sets the **root** logger, all child loggers inherit it automatically.
No per-file changes needed.

Spot-check the most verbose loggers to confirm their `logger.info(...)` calls do not embed raw PII:

| File | What it logs |
|---|---|
| `nodes/classifier.py` | `product_area`, `request_type`, `confidence` — no raw text |
| `nodes/safety.py` | `risk_level`, `pii_types` list — never PII values |
| `nodes/generator.py` | `status`, `grounding_score` — no raw message content |
| `nodes/retriever.py` | `retrieval_score`, `chunk count` — no raw text |
| `kb/retrieval.py` | `top_k counts`, `fallback warnings` — no raw text |

`_redact()` in `JsonLineFormatter` is still applied as a final guard on every record.

---

### Step 4 — Add `log.txt` to `.gitignore`

Confirm `log.txt` (repo root) is already covered by `.gitignore`.
The file holds user prompts and structured agent decisions — must never be committed.

Check entry exists:
```
log.txt
```

If missing, add it. Do not add `*.txt` globally (that would exclude `requirements.txt`).

---

### Step 5 — Smoke test

Run a single ticket in dry-run mode and verify `log.txt` is written and well-formed:

```bash
python code/main.py --ticket-id 0 --dry-run
```

Then validate:
```bash
python -c "
import json, pathlib
lines = pathlib.Path('log.txt').read_text(encoding='utf-8').splitlines()
for line in lines[-10:]:
    obj = json.loads(line)   # must not raise
    assert {'ts','level','logger','msg'} <= obj.keys(), f'Missing keys in: {obj}'
print(f'log.txt OK — {len(lines)} entries')
"
```

Expected output: `log.txt OK — N entries` where N > 0.
Expected log keys per line: `ts`, `level`, `logger`, `msg` (plus optional `exc`).

---

### Step 6 — Exit criteria checklist

From the roadmap:

- [ ] `--input` flag works (default and custom path)
- [ ] `--output` flag works (default and custom path)
- [ ] `--resume` skips already-written row indices
- [ ] `--ticket-id` processes exactly one ticket by 0-based index
- [ ] `--dry-run` prints JSON output to stdout, writes nothing to output.csv
- [ ] `--rebuild-index` forces `build_index(force=True)` even if manifest exists
- [ ] `log.txt` is created in repo root on first run
- [ ] `log.txt` contains only valid JSON lines
- [ ] No PII values appear in any `log.txt` line
- [ ] Terminal output is clean: only `WARNING`+ messages shown, no INFO flood

---

## Files to create / modify

| File | Action | Notes |
|---|---|---|
| `code/agent/utils/logging_setup.py` | **Create** | `JsonLineFormatter`, `_redact()`, `configure_logging()` |
| `code/main.py` | **Edit** | Add `configure_logging(...)` call after `load_dotenv()` |
| `.gitignore` | **Check / Edit** | Ensure `log.txt` entry exists |

No other files need changes. All node loggers already use the standard `logging.getLogger(__name__)` pattern.

---

## Implementation order

1. Create `logging_setup.py` (Step 1)
2. Edit `main.py` to call `configure_logging` (Step 2)
3. Check `.gitignore` (Step 4)
4. Run smoke test (Step 5)
5. Tick off exit-criteria checklist (Step 6)
