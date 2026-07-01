import sys
import os
from pathlib import Path

# Allow `from agent.xxx import ...` regardless of cwd
sys.path.insert(0, str(Path(__file__).resolve().parent))

import typer
import pandas as pd

app = typer.Typer(add_completion=False)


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
    ticket_id: int = typer.Option(None, "--ticket-id", help="Process single row by 0-based index"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print output rows without writing"),
    rebuild_index: bool = typer.Option(False, "--rebuild-index", help="Force re-index corpus"),
):
    """Multi-domain support triage agent."""
    from dotenv import load_dotenv
    load_dotenv()

    from agent.utils.logging_setup import configure_logging
    configure_logging(log_file=Path(__file__).resolve().parent.parent / "log.txt")

    for key in ("OPENAI_API_KEY", "GOOGLE_API_KEY"):
        if not os.environ.get(key):
            typer.echo(f"ERROR: {key} not set. Add it to .env", err=True)
            raise typer.Exit(1)

    from agent.kb.ingestion import build_index
    from agent.utils.config import INDEX_MANIFEST, BM25_CACHE_DIR, OUTPUT_COLUMNS
    from agent.graph import graph
    from agent.state import TicketState
    import csv
    import json
    from tqdm import tqdm

    index_exists = INDEX_MANIFEST.exists() and BM25_CACHE_DIR.exists()
    if rebuild_index or not index_exists:
        typer.echo("Building KB index...")
        build_index(force=rebuild_index)
    else:
        typer.echo("KB index found — skipping rebuild (use --rebuild-index to force).")

    if not input_csv.exists():
        typer.echo(f"ERROR: input CSV not found: {input_csv}", err=True)
        raise typer.Exit(1)

    df = pd.read_csv(input_csv)

    processed_indices: set = set()
    if resume and output_csv.exists():
        existing = pd.read_csv(output_csv)
        processed_indices = set(existing.index.tolist())

    if not output_csv.exists() or output_csv.stat().st_size == 0:
        with open(output_csv, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS)
            writer.writeheader()

    if ticket_id is not None:
        rows = df.iloc[[ticket_id]].iterrows()
        total = 1
    else:
        rows = df.iterrows()
        total = len(df)

    for idx, row in tqdm(rows, total=total, desc="Processing tickets"):
        if idx in processed_indices:
            continue

        initial_state: TicketState = {
            "raw_issue":  str(row.get("Issue", "[]")),
            "subject":    str(row.get("Subject", "")),
            "company":    str(row.get("Company", "")),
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
            "chunk_embeddings": [],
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
            "issue":              result.get("raw_issue") or str(row.get("Issue", "[]")),
            "subject":            result.get("subject")   or str(row.get("Subject", "")),
            "company":            result.get("company")   or str(row.get("Company", "")),
            "response":           result.get("response", ""),
            "product_area":       result.get("product_area", ""),
            "status":             result.get("status") or "escalated",
            "request_type":       result.get("request_type") or "invalid",
            "justification":      result.get("justification", ""),
            "confidence_score":   round(result.get("confidence_score", 0.0), 4),
            "source_documents":   "|".join(result.get("source_documents", [])),
            "risk_level":         result.get("risk_level") or "low",
            "pii_detected":       str(result.get("pii_detected", False)).lower(),
            "language":           result.get("language") or "en",
            "actions_taken":      json.dumps(result.get("actions_taken", [])),
        }

        if dry_run:
            typer.echo(json.dumps(output_row, indent=2))
        else:
            with open(output_csv, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS)
                writer.writerow(output_row)


if __name__ == "__main__":
    app()
