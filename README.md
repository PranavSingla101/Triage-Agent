# Support Triage Agent

A multi-domain support-ticket triage agent (Claude / DevPlatform / Visa) built on
a hybrid RAG pipeline with LangGraph. It classifies tickets, retrieves grounded
context, decides on escalation, and produces structured, validated output.

## Layout

```
.
├── code/                 # the agent (entry points: main.py, chat.py)
│   ├── agent/            # graph, nodes, kb, tools, utils
│   ├── main.py           # batch: process a tickets CSV
│   ├── chat.py           # interactive terminal chat
│   ├── ARCHITECTURE.md   # design documentation
│   └── README.md         # full setup + run instructions
├── data/                 # knowledge-base corpus (source docs; indexes are generated)
└── support_tickets/      # input CSV(s); output.csv is generated
```

## Quickstart

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r code/requirements.txt
cp .env.example .env        # add your OPENAI_API_KEY and GOOGLE_API_KEY

cd code
python main.py --rebuild-index --input ../support_tickets/support_tickets.csv \
                                --output ../support_tickets/output.csv
```

The first run builds the retrieval index under `data/` (BM25 cache + Chroma
vector store); subsequent runs reuse it. See [code/README.md](code/README.md)
for all flags and [code/ARCHITECTURE.md](code/ARCHITECTURE.md) for the design.
