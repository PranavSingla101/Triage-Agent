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
CLASSIFY_MODEL = "gpt-5-nano"
GENERATE_MODEL = "gpt-5-nano"
REWRITE_MODEL = "gemini-2.5-flash"
EMBED_MODEL = "BAAI/bge-small-en-v1.5"

# gpt-5-mini only accepts the default temperature (1); do not pass 0.0 to API calls.
LLM_TEMPERATURE = 1
MAX_RETRIES = 3

# ── Semantic injection layer (safety.py second pass) ─────────────────────────
# Runs only when the regex layer finds nothing, so cost is one small-model call
# per clean ticket. Set SEMANTIC_INJECTION_ENABLED=0 in the env to disable.
SEMANTIC_INJECTION_ENABLED = os.environ.get("SEMANTIC_INJECTION_ENABLED", "1") not in ("0", "false", "False")
SEMANTIC_INJECTION_MODEL = "gpt-5-nano"
SEMANTIC_INJECTION_MAX_CHARS = 4000
# Below this model confidence a positive verdict is logged but ignored — keeps
# false positives from blocking legitimate tickets.
SEMANTIC_INJECTION_MIN_CONFIDENCE = 0.6

# ── Retrieval settings ────────────────────────────────────────────────────────
CHUNK_MAX_TOKENS = 400   # bge-small hard limit is 512; header adds ~35-50 tokens
CHUNK_OVERLAP_TOKENS = 64
EMBED_BATCH_SIZE = 128
BM25_TOP_K = 20
VECTOR_TOP_K = 20
RRF_K = 60
RERANK_TOP_K = 5

# Below this cosine similarity → escalate (no KB coverage)
RETRIEVAL_ESCALATION_THRESHOLD = 0.45

# ── Confidence score weights ──────────────────────────────────────────────────
CONF_WEIGHT_RETRIEVAL = 0.40
CONF_WEIGHT_CLASSIFICATION = 0.30
CONF_WEIGHT_GROUNDING = 0.30

# Retroactive escalation if confidence falls below this
CONF_ESCALATION_THRESHOLD = 0.50

# ── Output column order (must match validate_output.py EXPECTED_HEADERS) ─────
OUTPUT_COLUMNS = [
    "issue", "subject", "company",
    "response", "product_area", "status", "request_type",
    "justification", "confidence_score", "source_documents",
    "risk_level", "pii_detected", "language", "actions_taken",
]
