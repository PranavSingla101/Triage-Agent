# Phase 2 — KB Ingestion Pipeline

**Goal:** All corpus documents chunked, embedded, stored in ChromaDB, BM25 index built.  
**File:** `code/agent/kb/ingestion.py`  
**Exit criteria:** ChromaDB has 3 populated collections; BM25 pickles exist in `data/.bm25_cache/`; manifest written to `data/.index_manifest.json`.

---

## Corpus Facts (know before coding)

| Product | Doc count | Location | Frontmatter |
|---|---|---|---|
| Claude | 327 `.md` | `data/claude/{category}/{subcategory}/{id}-{slug}.md` | Yes — YAML with `title`, `breadcrumbs`, `last_updated_iso`, `article_id` |
| DevPlatform | 444 `.md` | `data/devplatform/{category}/{slug}.md` (mix of flat + nested) | Mixed — some have YAML frontmatter, some are plain Markdown |
| Visa | 19 `.md` | `data/visa/{slug}.md` (mostly flat) | No frontmatter — plain Markdown |

**Total: ~790 documents.**

YAML frontmatter format (Claude / some DevPlatform):
```yaml
---
title: "How can I learn more about Claude API pricing?"
source_url: "..."
last_updated_iso: "2026-03-16T21:17:41Z"
breadcrumbs:
  - "Claude API and Console"
  - "Pricing and Billing"
---
```

DevPlatform no-frontmatter format:
```markdown
# DevPlatform Account Recovery — Complete Guide

## I Can't Log In
...
```

This means the parser must handle both cases gracefully.

---

## Step 2.1 — Add `pyyaml` dependency

`pyyaml` is needed to parse frontmatter. Add it to `requirements.txt` and install:

```text
# Frontmatter parsing
pyyaml==6.0.2
```

```bash
.venv\Scripts\pip.exe install pyyaml==6.0.2
```

---

## Step 2.2 — Implement `parse_document(path)` helper

**What it does:** reads one `.md` file and returns structured metadata + clean body text.

```python
import re
import yaml
from pathlib import Path
from dataclasses import dataclass


@dataclass
class ParsedDoc:
    product: str          # "Claude" | "DevPlatform" | "Visa"
    topic: str            # derived from breadcrumbs or directory path
    article: str          # title or filename stem
    source_path: str      # relative to repo root, e.g. "data/claude/..."
    last_updated: str     # ISO timestamp or ""
    body: str             # raw markdown body, frontmatter stripped
```

### Parsing logic

```python
FRONTMATTER_RE = re.compile(r'^---\s*\n(.*?)\n---\s*\n', re.DOTALL)

def parse_document(path: Path, repo_root: Path) -> ParsedDoc:
    product = _infer_product(path)
    raw = path.read_text(encoding="utf-8")
    
    meta = {}
    body = raw
    m = FRONTMATTER_RE.match(raw)
    if m:
        try:
            meta = yaml.safe_load(m.group(1)) or {}
        except yaml.YAMLError:
            meta = {}
        body = raw[m.end():]      # strip frontmatter from body
    
    # Derive topic from breadcrumbs (preferred) or directory path
    breadcrumbs = meta.get("breadcrumbs", [])
    if breadcrumbs:
        topic = " > ".join(breadcrumbs)
    else:
        # Use parent directory name, cleaned up
        topic = path.parent.name.replace("-", " ").replace("_", " ").title()
    
    article = meta.get("title") or path.stem.replace("-", " ").replace("_", " ")
    last_updated = meta.get("last_updated_iso", "")
    source_path = str(path.relative_to(repo_root)).replace("\\", "/")
    
    return ParsedDoc(
        product=product,
        topic=topic,
        article=article,
        source_path=source_path,
        last_updated=last_updated,
        body=body,
    )


def _infer_product(path: Path) -> str:
    parts = path.parts
    for p in parts:
        if p == "claude":
            return "Claude"
        if p == "devplatform":
            return "DevPlatform"
        if p == "visa":
            return "Visa"
    return "Unknown"
```

---

## Step 2.3 — Implement `chunk_document(doc)` → list of chunks

**What it does:** splits the body into semantically coherent chunks, each with a metadata header prepended.

### Chunking strategy

1. **Section split first:** split body on `##` or `###` headers. Each section becomes a candidate chunk.
2. **Sliding window on long sections:** if a section exceeds `CHUNK_MAX_TOKENS` (512), apply a sliding window with `CHUNK_OVERLAP_TOKENS` (64) overlap.
3. **Prepend context header** to every chunk so the LLM sees provenance even without seeing the full doc.

### Token counting

Use a simple word-based approximation (`len(text.split()) * 1.3`) rather than a full tokenizer — it's fast, consistent, and sufficient for this chunking purpose.

### Implementation

```python
import re
from agent.utils.config import CHUNK_MAX_TOKENS, CHUNK_OVERLAP_TOKENS


SECTION_RE = re.compile(r'^(#{2,3})\s+(.+)$', re.MULTILINE)


def chunk_document(doc: ParsedDoc) -> list[dict]:
    """Returns list of {text, metadata} dicts."""
    sections = _split_into_sections(doc.body)
    chunks = []
    chunk_idx = 0

    for section_title, section_body in sections:
        full_section = f"## {section_title}\n\n{section_body}".strip() if section_title else section_body.strip()
        if not full_section:
            continue
        
        windows = _sliding_window(full_section)
        for window_text in windows:
            header = (
                f"[Product: {doc.product} | Topic: {doc.topic} | Article: {doc.article}]"
            )
            chunk_text = f"{header}\n\n{window_text}"
            chunks.append({
                "text": chunk_text,
                "metadata": {
                    "product": doc.product,
                    "topic": doc.topic,
                    "article": doc.article,
                    "source_path": doc.source_path,
                    "last_updated": doc.last_updated,
                    "chunk_id": f"{doc.source_path}::{chunk_idx}",
                    "section_title": section_title or "",
                },
            })
            chunk_idx += 1
    
    # If no sections were found, treat entire body as one chunk
    if not chunks and doc.body.strip():
        header = f"[Product: {doc.product} | Topic: {doc.topic} | Article: {doc.article}]"
        chunks.append({
            "text": f"{header}\n\n{doc.body.strip()}",
            "metadata": {
                "product": doc.product,
                "topic": doc.topic,
                "article": doc.article,
                "source_path": doc.source_path,
                "last_updated": doc.last_updated,
                "chunk_id": f"{doc.source_path}::0",
                "section_title": "",
            },
        })
    
    return chunks


def _split_into_sections(body: str) -> list[tuple[str, str]]:
    """Split body on ## / ### headers. Returns [(title, body_text), ...]."""
    matches = list(SECTION_RE.finditer(body))
    if not matches:
        return [("", body)]
    
    sections = []
    # Text before first section header
    pre = body[:matches[0].start()].strip()
    if pre:
        sections.append(("", pre))
    
    for i, m in enumerate(matches):
        title = m.group(2).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        section_body = body[start:end].strip()
        sections.append((title, section_body))
    
    return sections


def _count_tokens(text: str) -> int:
    """Approximate token count."""
    return int(len(text.split()) * 1.3)


def _sliding_window(text: str) -> list[str]:
    """Split text into overlapping windows if it exceeds CHUNK_MAX_TOKENS."""
    if _count_tokens(text) <= CHUNK_MAX_TOKENS:
        return [text]
    
    words = text.split()
    approx_max_words = int(CHUNK_MAX_TOKENS / 1.3)
    approx_overlap_words = int(CHUNK_OVERLAP_TOKENS / 1.3)
    
    windows = []
    start = 0
    while start < len(words):
        end = min(start + approx_max_words, len(words))
        windows.append(" ".join(words[start:end]))
        if end == len(words):
            break
        start += approx_max_words - approx_overlap_words
    
    return windows
```

---

## Step 2.4 — Implement SHA-256 manifest (incremental updates)

**What it does:** tracks a hash per file. On re-run, only changed/new files are re-embedded. Unchanged files are skipped entirely.

```python
import hashlib
import json
from pathlib import Path
from agent.utils.config import INDEX_MANIFEST


def load_manifest() -> dict[str, str]:
    """Returns {source_path: sha256_hex}."""
    if INDEX_MANIFEST.exists():
        return json.loads(INDEX_MANIFEST.read_text(encoding="utf-8"))
    return {}


def save_manifest(manifest: dict[str, str]) -> None:
    INDEX_MANIFEST.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()
```

### Usage in `build_index()`

```python
manifest = load_manifest()
for path in all_md_files:
    key = str(path.relative_to(repo_root)).replace("\\", "/")
    current_hash = file_sha256(path)
    if manifest.get(key) == current_hash:
        continue   # unchanged — skip embedding
    # ... process file ...
    manifest[key] = current_hash

save_manifest(manifest)
```

---

## Step 2.5 — Implement ChromaDB upsert

**What it does:** initialises 3 persistent ChromaDB collections (one per product) and upserts chunks.

```python
import chromadb
from agent.utils.config import CHROMA_DIR


_client: chromadb.PersistentClient | None = None
_collections: dict[str, chromadb.Collection] = {}

COLLECTION_MAP = {
    "Claude": "claude_kb",
    "DevPlatform": "devplatform_kb",
    "Visa": "visa_kb",
}


def get_client() -> chromadb.PersistentClient:
    global _client
    if _client is None:
        CHROMA_DIR.mkdir(parents=True, exist_ok=True)
        _client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    return _client


def get_collection(product: str) -> chromadb.Collection:
    name = COLLECTION_MAP[product]
    if name not in _collections:
        _collections[name] = get_client().get_or_create_collection(
            name=name,
            metadata={"hnsw:space": "cosine"},
        )
    return _collections[name]


def upsert_chunks(chunks: list[dict], embeddings: list[list[float]]) -> None:
    """Upsert a batch of chunks (all same product) into the correct collection."""
    if not chunks:
        return
    product = chunks[0]["metadata"]["product"]
    collection = get_collection(product)
    
    ids = [c["metadata"]["chunk_id"] for c in chunks]
    texts = [c["text"] for c in chunks]
    metadatas = [c["metadata"] for c in chunks]
    
    collection.upsert(
        ids=ids,
        documents=texts,
        embeddings=embeddings,
        metadatas=metadatas,
    )
```

**Why `hnsw:space: cosine`?** Cosine similarity is used throughout the pipeline (retrieval score, reranking). Setting it at collection creation ensures ChromaDB's HNSW index uses the same metric.

---

## Step 2.6 — Implement embedding with `sentence-transformers`

**Model:** `Qwen/Qwen3-Embedding-0.6B`  
**Strategy:** load once at startup, embed in batches of 64, use `normalize_embeddings=True` so dot-product == cosine similarity.

```python
from sentence_transformers import SentenceTransformer
from agent.utils.config import EMBED_MODEL, EMBED_BATCH_SIZE

_embed_model: SentenceTransformer | None = None


def get_embed_model() -> SentenceTransformer:
    global _embed_model
    if _embed_model is None:
        _embed_model = SentenceTransformer(EMBED_MODEL)
    return _embed_model


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a list of texts. Returns list of float vectors."""
    model = get_embed_model()
    vectors = model.encode(
        texts,
        batch_size=EMBED_BATCH_SIZE,
        normalize_embeddings=True,
        show_progress_bar=False,
    )
    return vectors.tolist()
```

**Note on `normalize_embeddings=True`:** this makes the vectors unit-norm, so cosine similarity = dot product. ChromaDB's HNSW with `cosine` space requires this.

---

## Step 2.7 — Implement BM25 index building

**What it does:** for each product, collect all chunk texts into a list, build a `BM25Okapi` index, and pickle it to disk.

```python
import pickle
from rank_bm25 import BM25Okapi
from agent.utils.config import BM25_CACHE_DIR


def build_bm25_index(product: str, chunks: list[dict]) -> None:
    """Build and persist BM25 index for one product."""
    BM25_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    
    texts = [c["text"] for c in chunks]
    tokenized = [text.lower().split() for text in texts]
    
    bm25 = BM25Okapi(tokenized)
    
    cache_path = BM25_CACHE_DIR / f"bm25_{product.lower()}.pkl"
    with open(cache_path, "wb") as f:
        pickle.dump({
            "bm25": bm25,
            "texts": texts,
            "metadatas": [c["metadata"] for c in chunks],
        }, f)
    
    print(f"  BM25 [{product}]: {len(texts)} chunks → {cache_path.name}")
```

**Why pickle the full text + metadata alongside the BM25 object?** At query time, after BM25 scores docs by rank, we need to return the actual chunk texts and source paths — not just scores. Storing them together avoids a secondary lookup.

---

## Step 2.8 — Implement `build_index()` orchestrator

This is the top-level function called from `main.py` at startup. It ties together all steps above.

```python
from pathlib import Path
from tqdm import tqdm
from agent.utils.config import CORPUS_DIRS, REPO_ROOT


def build_index(force: bool = False) -> None:
    """
    Index all corpus documents into ChromaDB and BM25.
    
    Skips unchanged files (SHA-256 manifest). If force=True, re-indexes everything.
    """
    manifest = {} if force else load_manifest()
    
    # Accumulate all chunks per product for BM25 (need full set, not just new ones)
    # ChromaDB is upsert-safe; BM25 must be rebuilt from scratch on any change.
    all_chunks_by_product: dict[str, list[dict]] = {
        "Claude": [], "DevPlatform": [], "Visa": []
    }
    changed_products: set[str] = set()
    
    print("Scanning corpus...")
    for product, corpus_dir in CORPUS_DIRS.items():
        if not corpus_dir.exists():
            print(f"  WARNING: {corpus_dir} not found, skipping")
            continue
        
        md_files = sorted(corpus_dir.rglob("*.md"))
        print(f"  {product}: {len(md_files)} files")
        
        new_chunks_this_product: list[dict] = []
        
        for path in tqdm(md_files, desc=f"  [{product}]", unit="doc", leave=False):
            key = str(path.relative_to(REPO_ROOT)).replace("\\", "/")
            current_hash = file_sha256(path)
            
            doc = parse_document(path, REPO_ROOT)
            chunks = chunk_document(doc)
            all_chunks_by_product[product].extend(chunks)
            
            if not force and manifest.get(key) == current_hash:
                continue   # unchanged — skip embedding but still include in BM25
            
            new_chunks_this_product.append((key, current_hash, chunks))
            changed_products.add(product)
        
        # Embed and upsert only new/changed chunks
        if new_chunks_this_product:
            flat_chunks = [c for _, _, cs in new_chunks_this_product for c in cs]
            print(f"  Embedding {len(flat_chunks)} new/changed chunks for {product}...")
            
            for i in range(0, len(flat_chunks), EMBED_BATCH_SIZE):
                batch = flat_chunks[i : i + EMBED_BATCH_SIZE]
                texts = [c["text"] for c in batch]
                embeddings = embed_texts(texts)
                upsert_chunks(batch, embeddings)
            
            # Update manifest for processed files
            for key, hash_, _ in new_chunks_this_product:
                manifest[key] = hash_
    
    # Rebuild BM25 index for any product that had changes
    for product in changed_products:
        print(f"  Rebuilding BM25 for {product}...")
        build_bm25_index(product, all_chunks_by_product[product])
    
    save_manifest(manifest)
    print("Index build complete.")
```

### Why rebuild BM25 from scratch on any change?

BM25 is an in-memory structure that requires the full corpus to compute IDF scores correctly. Unlike ChromaDB (which supports upsert), BM25 cannot add one document without rescoring the entire index. Rebuilding from scratch is the correct approach. Since BM25 building is fast (~1s for 10K chunks), this is not a bottleneck.

---

## Step 2.9 — Wire `build_index()` into `main.py` startup

Add to the `run()` command in `code/main.py`:

```python
from agent.kb.ingestion import build_index
from agent.utils.config import INDEX_MANIFEST, BM25_CACHE_DIR

# At startup, before processing tickets:
index_exists = INDEX_MANIFEST.exists() and BM25_CACHE_DIR.exists()
if rebuild_index or not index_exists:
    typer.echo("Building KB index...")
    build_index(force=rebuild_index)
else:
    typer.echo("KB index found — skipping rebuild (use --rebuild-index to force).")
```

---

## Step 2.10 — Test & Verify

### Test A: smoke test on small subset

```python
# Run from repo root with venv active
python -c "
import sys; sys.path.insert(0, 'code')
from agent.kb.ingestion import build_index
from agent.utils.config import CHROMA_DIR, BM25_CACHE_DIR, INDEX_MANIFEST
build_index()
print('Manifest:', INDEX_MANIFEST.exists())
print('BM25 cache:', list(BM25_CACHE_DIR.glob('*.pkl')))

import chromadb
client = chromadb.PersistentClient(path=str(CHROMA_DIR))
for name in ['claude_kb', 'devplatform_kb', 'visa_kb']:
    col = client.get_collection(name)
    print(f'{name}: {col.count()} chunks')
"
```

Expected output:
```
Manifest: True
BM25 cache: [bm25_claude.pkl, bm25_devplatform.pkl, bm25_visa.pkl]
claude_kb: ~800–2000 chunks
devplatform_kb: ~1000–3000 chunks
visa_kb: ~50–150 chunks
```

### Test B: idempotency check

```python
# Run build_index() twice — second run must say "0 new chunks"
python -c "
import sys; sys.path.insert(0, 'code')
from agent.kb.ingestion import build_index
build_index()   # first run
print('--- second run ---')
build_index()   # must skip all files
"
```

Expected: second run produces no embedding calls (tqdm bars show 0 new chunks).

### Test C: spot-check retrieval from ChromaDB

```python
python -c "
import sys; sys.path.insert(0, 'code')
from agent.kb.ingestion import embed_texts, get_collection

query = 'Claude billing subscription payment'
vec = embed_texts([query])[0]
results = get_collection('Claude').query(
    query_embeddings=[vec], n_results=3,
    include=['documents', 'metadatas', 'distances']
)
for doc, meta, dist in zip(results['documents'][0], results['metadatas'][0], results['distances'][0]):
    print(f'Score={1-dist:.3f} | {meta[\"source_path\"]}')
    print(doc[:200])
    print()
"
```

Expected: top results come from `data/claude/.../pricing-and-billing/` docs.

### Test D: timing

```bash
time python -c "
import sys; sys.path.insert(0, 'code')
from agent.kb.ingestion import build_index
build_index(force=True)
"
```

Target: < 3 minutes on CPU. If over, increase `EMBED_BATCH_SIZE` or reduce chunk count.

---

## Step 2.11 — Verify Exit Criteria

```bash
python -c "
import sys; sys.path.insert(0, 'code')
from pathlib import Path
from agent.utils.config import CHROMA_DIR, BM25_CACHE_DIR, INDEX_MANIFEST
import chromadb, json

assert INDEX_MANIFEST.exists(), 'Manifest missing'
manifest = json.loads(INDEX_MANIFEST.read_text())
print(f'Manifest: {len(manifest)} files tracked')

pickles = list(BM25_CACHE_DIR.glob('*.pkl'))
assert len(pickles) == 3, f'Expected 3 BM25 pickles, got {len(pickles)}'
print(f'BM25 pickles: {[p.name for p in pickles]}')

client = chromadb.PersistentClient(path=str(CHROMA_DIR))
for name in ['claude_kb', 'devplatform_kb', 'visa_kb']:
    col = client.get_collection(name)
    count = col.count()
    assert count > 0, f'{name} is empty'
    print(f'{name}: {count} chunks OK')

print('All exit criteria met. Ready for Phase 3.')
"
```

---

## Complete file: `code/agent/kb/ingestion.py`

Final shape of the file — all steps assembled:

```python
import hashlib
import json
import pickle
import re
from dataclasses import dataclass
from pathlib import Path

import chromadb
import yaml
from rank_bm25 import BM25Okapi
from sentence_transformers import SentenceTransformer
from tqdm import tqdm

from agent.utils.config import (
    BM25_CACHE_DIR, CHROMA_DIR, CORPUS_DIRS,
    EMBED_BATCH_SIZE, EMBED_MODEL,
    CHUNK_MAX_TOKENS, CHUNK_OVERLAP_TOKENS,
    INDEX_MANIFEST, REPO_ROOT,
)

# ── Constants ─────────────────────────────────────────────────────────────────
COLLECTION_MAP = {
    "Claude": "claude_kb",
    "DevPlatform": "devplatform_kb",
    "Visa": "visa_kb",
}
SECTION_RE = re.compile(r'^#{2,3}\s+(.+)$', re.MULTILINE)
FRONTMATTER_RE = re.compile(r'^---\s*\n(.*?)\n---\s*\n', re.DOTALL)

# ── Singletons ────────────────────────────────────────────────────────────────
_embed_model: SentenceTransformer | None = None
_chroma_client: chromadb.PersistentClient | None = None
_collections: dict[str, chromadb.Collection] = {}


# ── Data structure ────────────────────────────────────────────────────────────
@dataclass
class ParsedDoc:
    product: str
    topic: str
    article: str
    source_path: str
    last_updated: str
    body: str


# ── Embedding ─────────────────────────────────────────────────────────────────
def get_embed_model() -> SentenceTransformer:
    global _embed_model
    if _embed_model is None:
        _embed_model = SentenceTransformer(EMBED_MODEL)
    return _embed_model


def embed_texts(texts: list[str]) -> list[list[float]]:
    vectors = get_embed_model().encode(
        texts,
        batch_size=EMBED_BATCH_SIZE,
        normalize_embeddings=True,
        show_progress_bar=False,
    )
    return vectors.tolist()


# ── ChromaDB ──────────────────────────────────────────────────────────────────
def get_chroma_client() -> chromadb.PersistentClient:
    global _chroma_client
    if _chroma_client is None:
        CHROMA_DIR.mkdir(parents=True, exist_ok=True)
        _chroma_client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    return _chroma_client


def get_collection(product: str) -> chromadb.Collection:
    name = COLLECTION_MAP[product]
    if name not in _collections:
        _collections[name] = get_chroma_client().get_or_create_collection(
            name=name,
            metadata={"hnsw:space": "cosine"},
        )
    return _collections[name]


def upsert_chunks(chunks: list[dict], embeddings: list[list[float]]) -> None:
    if not chunks:
        return
    product = chunks[0]["metadata"]["product"]
    collection = get_collection(product)
    collection.upsert(
        ids=[c["metadata"]["chunk_id"] for c in chunks],
        documents=[c["text"] for c in chunks],
        embeddings=embeddings,
        metadatas=[c["metadata"] for c in chunks],
    )


# ── Document parsing ──────────────────────────────────────────────────────────
def _infer_product(path: Path) -> str:
    for part in path.parts:
        if part == "claude":
            return "Claude"
        if part == "devplatform":
            return "DevPlatform"
        if part == "visa":
            return "Visa"
    return "Unknown"


def parse_document(path: Path, repo_root: Path) -> ParsedDoc:
    product = _infer_product(path)
    raw = path.read_text(encoding="utf-8", errors="replace")
    meta: dict = {}
    body = raw

    m = FRONTMATTER_RE.match(raw)
    if m:
        try:
            meta = yaml.safe_load(m.group(1)) or {}
        except yaml.YAMLError:
            meta = {}
        body = raw[m.end():]

    breadcrumbs = meta.get("breadcrumbs", [])
    topic = " > ".join(breadcrumbs) if breadcrumbs else (
        path.parent.name.replace("-", " ").replace("_", " ").title()
    )
    article = meta.get("title") or path.stem.replace("-", " ").replace("_", " ")
    last_updated = meta.get("last_updated_iso", "")
    source_path = str(path.relative_to(repo_root)).replace("\\", "/")

    return ParsedDoc(
        product=product, topic=topic, article=article,
        source_path=source_path, last_updated=last_updated, body=body,
    )


# ── Chunking ──────────────────────────────────────────────────────────────────
def _count_tokens(text: str) -> int:
    return int(len(text.split()) * 1.3)


def _sliding_window(text: str) -> list[str]:
    if _count_tokens(text) <= CHUNK_MAX_TOKENS:
        return [text]
    words = text.split()
    max_w = int(CHUNK_MAX_TOKENS / 1.3)
    overlap_w = int(CHUNK_OVERLAP_TOKENS / 1.3)
    windows, start = [], 0
    while start < len(words):
        end = min(start + max_w, len(words))
        windows.append(" ".join(words[start:end]))
        if end == len(words):
            break
        start += max_w - overlap_w
    return windows


def _split_into_sections(body: str) -> list[tuple[str, str]]:
    matches = list(SECTION_RE.finditer(body))
    if not matches:
        return [("", body)]
    sections = []
    pre = body[:matches[0].start()].strip()
    if pre:
        sections.append(("", pre))
    for i, m in enumerate(matches):
        title = m.group(1).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        sections.append((title, body[start:end].strip()))
    return sections


def chunk_document(doc: ParsedDoc) -> list[dict]:
    sections = _split_into_sections(doc.body)
    chunks = []
    idx = 0
    header = f"[Product: {doc.product} | Topic: {doc.topic} | Article: {doc.article}]"

    for section_title, section_body in sections:
        full = f"## {section_title}\n\n{section_body}".strip() if section_title else section_body.strip()
        if not full:
            continue
        for window in _sliding_window(full):
            chunks.append({
                "text": f"{header}\n\n{window}",
                "metadata": {
                    "product": doc.product,
                    "topic": doc.topic,
                    "article": doc.article,
                    "source_path": doc.source_path,
                    "last_updated": doc.last_updated,
                    "chunk_id": f"{doc.source_path}::{idx}",
                    "section_title": section_title,
                },
            })
            idx += 1

    if not chunks and doc.body.strip():
        chunks.append({
            "text": f"{header}\n\n{doc.body.strip()}",
            "metadata": {
                "product": doc.product, "topic": doc.topic, "article": doc.article,
                "source_path": doc.source_path, "last_updated": doc.last_updated,
                "chunk_id": f"{doc.source_path}::0", "section_title": "",
            },
        })
    return chunks


# ── Manifest ──────────────────────────────────────────────────────────────────
def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_manifest() -> dict[str, str]:
    if INDEX_MANIFEST.exists():
        return json.loads(INDEX_MANIFEST.read_text(encoding="utf-8"))
    return {}


def save_manifest(manifest: dict[str, str]) -> None:
    INDEX_MANIFEST.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


# ── BM25 ──────────────────────────────────────────────────────────────────────
def build_bm25_index(product: str, chunks: list[dict]) -> None:
    BM25_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    texts = [c["text"] for c in chunks]
    bm25 = BM25Okapi([t.lower().split() for t in texts])
    cache_path = BM25_CACHE_DIR / f"bm25_{product.lower()}.pkl"
    with open(cache_path, "wb") as f:
        pickle.dump({
            "bm25": bm25,
            "texts": texts,
            "metadatas": [c["metadata"] for c in chunks],
        }, f)
    print(f"  BM25 [{product}]: {len(texts)} chunks → {cache_path.name}")


# ── Orchestrator ──────────────────────────────────────────────────────────────
def build_index(force: bool = False) -> None:
    manifest = {} if force else load_manifest()
    all_chunks: dict[str, list[dict]] = {"Claude": [], "DevPlatform": [], "Visa": []}
    changed_products: set[str] = set()

    print("Scanning corpus...")
    for product, corpus_dir in CORPUS_DIRS.items():
        if not corpus_dir.exists():
            print(f"  WARNING: {corpus_dir} not found, skipping")
            continue

        md_files = sorted(corpus_dir.rglob("*.md"))
        print(f"  {product}: {len(md_files)} files found")
        pending: list[tuple[str, str, list[dict]]] = []

        for path in tqdm(md_files, desc=f"  Parsing [{product}]", unit="doc", leave=False):
            key = str(path.relative_to(REPO_ROOT)).replace("\\", "/")
            current_hash = file_sha256(path)
            doc = parse_document(path, REPO_ROOT)
            chunks = chunk_document(doc)
            all_chunks[product].extend(chunks)

            if not force and manifest.get(key) == current_hash:
                continue
            pending.append((key, current_hash, chunks))
            changed_products.add(product)

        if pending:
            flat = [c for _, _, cs in pending for c in cs]
            print(f"  Embedding {len(flat)} chunks for {product}...")
            for i in range(0, len(flat), EMBED_BATCH_SIZE):
                batch = flat[i:i + EMBED_BATCH_SIZE]
                upsert_chunks(batch, embed_texts([c["text"] for c in batch]))
            for key, h, _ in pending:
                manifest[key] = h

    for product in changed_products:
        build_bm25_index(product, all_chunks[product])

    save_manifest(manifest)
    print(f"Index build complete. {sum(len(v) for v in all_chunks.values())} total chunks.")
```

---

## Checklist

- [ ] 2.1 `pyyaml` added to `requirements.txt` and installed
- [ ] 2.2 `parse_document()` handles both YAML-frontmatter and plain Markdown files
- [ ] 2.3 `chunk_document()` produces chunks with `[Product | Topic | Article]` header prepended
- [ ] 2.4 SHA-256 manifest implemented — second `build_index()` call skips all files
- [ ] 2.5 ChromaDB `get_or_create_collection` with `hnsw:space: cosine` for all 3 products
- [ ] 2.6 `embed_texts()` uses `normalize_embeddings=True`
- [ ] 2.7 BM25 pickles written to `data/.bm25_cache/bm25_{product}.pkl`
- [ ] 2.8 `build_index()` orchestrator implemented
- [ ] 2.9 `build_index()` wired into `main.py` startup
- [ ] 2.10 Test A (smoke), B (idempotency), C (spot-check), D (timing) all pass
- [ ] 2.11 Exit-criteria verification script passes
