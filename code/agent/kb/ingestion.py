from __future__ import annotations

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
        _embed_model = SentenceTransformer(EMBED_MODEL, device="cpu")
    return _embed_model


def embed_texts(texts: list[str], show_progress: bool = False) -> list[list[float]]:
    vectors = get_embed_model().encode(
        texts,
        batch_size=EMBED_BATCH_SIZE,
        normalize_embeddings=True,
        show_progress_bar=show_progress,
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
    print(f"  BM25 [{product}]: {len(texts)} chunks -> {cache_path.name}")


# ── Orchestrator ──────────────────────────────────────────────────────────────
def build_index(force: bool = False) -> None:
    manifest = {} if force else load_manifest()
    all_chunks: dict[str, list[dict]] = {"Claude": [], "DevPlatform": [], "Visa": []}
    changed_products: set[str] = set()

    if force:
        client = get_chroma_client()
        for name in COLLECTION_MAP.values():
            try:
                client.delete_collection(name)
            except Exception:
                pass
        _collections.clear()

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
            embeddings = embed_texts([c["text"] for c in flat], show_progress=True)
            for i in range(0, len(flat), EMBED_BATCH_SIZE):
                upsert_chunks(flat[i:i + EMBED_BATCH_SIZE], embeddings[i:i + EMBED_BATCH_SIZE])
            for key, h, _ in pending:
                manifest[key] = h

    for product in changed_products:
        build_bm25_index(product, all_chunks[product])

    save_manifest(manifest)
    print(f"Index build complete. {sum(len(v) for v in all_chunks.values())} total chunks.")
