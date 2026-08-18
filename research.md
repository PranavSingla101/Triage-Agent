# Research — How Companies Build, Scale, and Speed Up Support-Triage Agents

**Author:** Pranav Singla
**Date:** 2026-07-01
**Scope:** How leading companies (Klarna, Intercom, Zendesk, Salesforce, Decagon, Sierra, DoorDash, Uber, Airbnb, and the LLMOps ecosystem) solve the *same* problem this repo solves — classify a support ticket, retrieve grounded context, decide on escalation, and answer — and specifically how they (1) improve **latency** and (2) improve **agent quality/accuracy**. Each section ties findings back to the architecture in this repo ([code/ARCHITECTURE.md](code/ARCHITECTURE.md)).

> This is a research/reference document — it does not change code. Sources are listed at the end and linked inline.

---

## 0. Executive summary

The industry has converged on a strikingly similar blueprint to the one in this repo:

1. **Intent/triage classification** on the way in (Zendesk "Intelligent Triage": intent + sentiment + entity). This repo's `classify` node is the direct analogue.
2. **Retrieval-Augmented Generation (RAG)** grounded strictly in an approved knowledge base — the universal defense against hallucination. This repo's hybrid BM25 + vector + RRF pipeline is exactly this pattern.
3. **Guardrails + an "LLM-as-judge" grounding check** before the answer is returned (DoorDash's *LLM Guardrail* + *LLM Judge*). This repo's embedding-cosine grounding score is a cheaper, deterministic version of the same idea.
4. **Confidence-threshold escalation to a human** with full context handoff. This repo's `decide`/`validate` escalation gates mirror the industry ~0.85 confidence-floor convention.
5. **A data flywheel** — mine resolved conversations to close KB gaps and continuously re-evaluate (DoorDash UGC mining, Decagon's five-component "data flywheel").

The two levers everyone pulls:
- **Latency:** prompt caching (up to ~85% latency cut on long prompts), semantic caching (30%+ of requests repeat), model routing/cascades (small-model-first), streaming, and parallelizing retrieval + tool calls.
- **Quality:** stricter grounding, better retrieval, guardrail re-checks, calibrated confidence, human-in-the-loop, and relentless evaluation.

**The cautionary tale:** Klarna automated two-thirds of chats and claimed ~$40M/yr, then **publicly walked it back in 2025** and began re-hiring humans because customers hit "generic answers" on nuanced cases. The lesson that recurs everywhere: *automate the deflectable long tail, measure honestly, and escalate early on hard cases* — precisely the escalation-first philosophy this repo already encodes.

---

## 1. What the market blueprint looks like

### 1.1 Intent-first triage (Zendesk, Salesforce)
Zendesk **Intelligent Triage** uses LLMs + pre-built models to tag every inbound ticket with an **intent** (why they're contacting), **sentiment** (how they feel), and **entities** (what about) — then routes/deflects/prioritizes off those tags. Zendesk cites intent accuracy in the **80–90%** range, dropping on long-tail and industry-specific reasons. Salesforce does the same via **Einstein Case Classification / Case Routing** and layers **Agentforce** agents on top for those already in the Salesforce data estate.

→ *This repo:* the `classify` node (gpt-5-nano structured output → `product_area`, `request_type`, `language`, `confidence`) is the same first stage. The known weakness — long-tail/industry misses — is exactly what Zendesk reports, which validates the design and points at *taxonomy fit* as the thing to tune.

### 1.2 RAG grounded in approved content (everyone)
Intercom **Fin** runs a "sophisticated RAG architecture" on a **mix of OpenAI and Anthropic models**, grounding answers in the customer's documentation. Reported resolution rates: Intercom's own 2025 transparency report cites ~**51% average**, third-party analyses cite ~**67%**, and enterprise contracts carry a **$1M performance guarantee tied to a 65% resolution floor**. DoorDash built a **RAG-based Dasher support** system over its KB with explicit quality controls.

→ *This repo:* hybrid BM25 + vector + RRF + rerank is a *more* sophisticated retrieval stack than most vendors expose. The "approved-content grounding" principle (answer only from vetted KB) is the industry's #1 anti-hallucination lever and is already the core design here.

### 1.3 Agent "operating procedures" and workflow engines (Decagon, Sierra)
- **Decagon** frames its system as an **"AI Agent Engine"** of five interconnected components forming a **data flywheel**, driven by **Agent Operating Procedures (AOPs)** — natural-language instructions plus code-level config — wired to backend actions (issue refund, look up order).
- **Sierra** (Bret Taylor) calls itself an **"Agent OS"** handling workflow config, **policy enforcement**, and business actions through integrations.

→ *This repo:* the `decide` node (hard escalation rules + tool selection, `verify_identity` always before destructive actions) and `tools/api_tools.py` (schema-validated against `internal_tools.json`) are a hand-rolled, auditable version of what Decagon/Sierra productize. The explicit, deterministic rule table is arguably *safer and more debuggable* than an LLM-planned action loop for a triage use case.

### 1.4 Guardrails + LLM-judge before responding (DoorDash)
DoorDash's public engineering writeups describe two components around the generator:
- **LLM Guardrail** — real-time validation that isolates unsupported claims and sends them back for correction *before the user sees them*.
- **LLM Judge** — quality monitoring on outputs.
Reported results: **~90% reduction in hallucinations** and **~99% reduction in compliance issues**.

→ *This repo:* the `generate` node's **per-claim embedding-cosine grounding score** (claim supported iff max cosine ≥ 0.70) is a *cheaper, deterministic* stand-in for an LLM-judge round-trip — no second model call, fully reproducible. The trade-off (semantic-similarity ≠ entailment) is real; §4.2 discusses the upgrade path.

### 1.5 Agentic RAG for hard/internal cases (Uber Genie)
Uber's internal on-call copilot **Genie** uses **agentic RAG**: LLM sub-agents for query optimization, source identification, and context refinement — a **27% relative lift in acceptable answers** and **60% relative reduction in incorrect advice** vs. naive RAG.

→ *This repo:* the `rewrite` node (Gemini query optimization) is a lightweight, single-shot version of Genie's "query optimization" agent. Genie shows the ceiling if you're willing to spend more latency on retrieval quality (iterative retrieve→refine loops).

---

## 2. How they improve **latency**

Latency is where most of the practical engineering happens. The techniques, roughly in order of ROI:

### 2.1 Prompt caching (highest, near-free win)
Re-sending a stable prefix (system prompt + KB context + tool schemas) hits a provider-side cache:
- **Anthropic** (`cache_control: ephemeral`): up to **~90% cost** and **~85% latency** reduction on long prompts.
- **OpenAI**: automatic prompt caching, ~**50% cost** reduction, on by default.
- Cached input tokens are ~**10× cheaper** than fresh input tokens on both.

**Design rule:** keep the *stable* content (system prompt, tool definitions, few-shot exemplars) at the **front** of the prompt and the *variable* content (this ticket) at the end, so the cacheable prefix is maximized.

→ *This repo:* `GENERATE_SYSTEM`/`CLASSIFY_SYSTEM` are large and constant — prime cache candidates. Ordering the prompt as `[stable system + tool schema] → [retrieved chunks] → [this ticket]` would let both the OpenAI classify and generate calls benefit immediately.

### 2.2 Semantic caching (reuse answers by intent, not exact text)
30%+ of support requests repeat across a user base. A **semantic cache** embeds the incoming query, and on a near-duplicate hit (cosine over a threshold) returns the cached answer with **no LLM call** — shaving hundreds of ms to full round-trips. Teams report **50–70% latency reductions** combining this with routing and load balancing; research (Continuum Memory Systems) shows **~41% fewer LLM calls** by reusing cached sub-answers *inside* multi-step agent workflows.

→ *This repo:* you already compute a query embedding in `retrieve`. A semantic cache keyed on that embedding (per product area) would let common FAQs (e.g. "how do I reset my password") skip classify+rewrite+generate entirely. Cache *the deflection templates first* — out-of-scope and escalation responses are already deterministic and perfectly cacheable.

### 2.3 Model routing / cascades (small model first)
Route easy tickets to a small/fast/cheap model and only escalate *model size* for hard ones (RouteLLM-style cascades). "A lightweight model does this in milliseconds for a fraction of a full inference call." Application-layer routing is called the **highest-ROI lever** because it reduces tokens entering the system.

→ *This repo:* already halfway there — Gemini Flash for rewrite, gpt-5-nano for classify/generate, local BGE for embeddings. The next step is a *quality* cascade: nano handles the confident/simple path; a larger model is invoked *only* when `classification_confidence` or `retrieval_score` is borderline. This spends big-model latency only where it changes the outcome.

### 2.4 Streaming (perceived latency)
Streaming tokens as they generate collapses **time-to-first-token** as the number users *feel*. Standard in every consumer-facing vendor (Fin, Klarna).

→ *This repo:* the batch `main.py` path doesn't need streaming, but `chat.py` (interactive REPL) would feel dramatically faster streaming the `generate` output instead of the current spinner-then-dump.

### 2.5 Parallelize retrieval and independent calls
BM25 and vector search are independent; multiple product scopes are independent; embedding + BM25 can overlap. Fan them out concurrently instead of sequentially.

→ *This repo:* `retrieve` runs BM25 then vector per product in sequence; when `product_area == "None"` it scans all three products serially. Parallelizing those is a direct wall-clock win. Bigger picture: `main.py` processes tickets in a **strictly sequential loop** — a bounded concurrency pool over independent tickets is the single largest batch-latency lever available here (noted in [update-triage-agent.md](update-triage-agent.md) §5.6).

### 2.6 Other levers the labs use
Context compression, quantization, speculative decoding, and adaptive load-balancing across API keys/providers (to dodge rate-limit collisions). These are mostly provider/infra-layer; the app-layer wins above (caching, routing, streaming, parallelism) dominate for a system like this one.

**Latency scorecard for this repo (cheapest → biggest):**
| Lever | Effort | Where |
|---|---|---|
| Prompt-order for cache hits | S | `prompts.py`, classify/generate calls |
| Cache deflection templates | S | `generate` (out-of-scope/escalation) |
| Parallelize BM25+vector / multi-product | M | `retrieve` / `retrieval.py` |
| Semantic cache on query embedding | M | new layer around `retrieve`/`generate` |
| Model cascade on borderline confidence | M | `classify`/`generate` |
| Streaming in the REPL | M | `chat.py` |
| Batch concurrency over tickets | M | `main.py` |

---

## 3. How they improve **agent quality**

### 3.1 Grounding is the anti-hallucination foundation
Every serious vendor's #1 rule: **answer only from vetted KB content.** "Approved-content grounding means no generative hallucination risk from ungrounded responses." Hallucinations trace to predictable causes — *weak grounding, unreliable retrieval, unconstrained tool use, missing validation.* DoorDash's guardrail that re-checks and *corrects* unsupported claims before the user sees them cut hallucinations ~90%.

→ *This repo:* grounding is enforced two ways — retrieval-gated escalation (score < 0.45 ⇒ escalate) and per-claim cosine grounding. The missing third piece is the **correction loop**: today a low grounding score just lowers confidence; DoorDash-style, you could *re-prompt the generator to drop or fix* unsupported claims before returning.

### 3.2 Retrieval quality is where accuracy is won or lost
Uber's Genie got its 27%/60% gains from **better retrieval** (query optimization, source identification, context refinement), not a better generator. Hybrid sparse+dense retrieval, reranking, and query rewriting are the standard toolkit.

→ *This repo:* already runs hybrid BM25+vector, RRF fusion, and a heuristic reranker. The documented gaps (heuristic rerank weights untuned; monolingual BM25) are the exact places Genie invested. Upgrades: a cross-encoder reranker; multilingual BM25 tokenization; and evaluating retrieval *in isolation* (recall@k on labeled query→doc pairs) so retrieval regressions are caught before they reach the generator.

### 3.3 Calibrated confidence + early escalation
Industry convention: **escalate below a confidence threshold (~0.85 is a common starting floor)**; confidence-threshold escalation alone "cuts customer-facing errors 70–85%." Best-in-class handoffs **transfer full conversation context** and use **dynamic triggers**, not just a static threshold.

→ *This repo:* the weighted confidence formula (0.4·retrieval + 0.3·classification + 0.3·grounding) plus retroactive escalation (< 0.50) is a principled version of this. The self-assessment already flags the failure mode the industry warns about: a ticket that scored 0.577 (just above threshold) with a broken response wasn't escalated. Fixes the field uses: escalate on *any* generate failure regardless of score; add dynamic triggers (sentiment, legal/breach keywords — already partly present); and **calibrate** the threshold against labeled outcomes rather than picking 0.50 by inspection.

### 3.4 Guardrails as first-class execution logic
"Guardrails belong *in* the agent loop, not as an afterthought" — pre-LLM (input validation, injection/PII screening) and post-LLM (grounding/compliance checks). This is defense-in-depth.

→ *This repo:* the `safety` node (unicode normalization, injection pattern families, base64 rescanning, PII via regex+Luhn+spaCy) is a genuinely strong **pre-LLM** guardrail — more thorough than most vendors expose. The self-assessed weaknesses (multilingual injection, subject-field injection, PII false-positive ~40%) are the known frontier; the fix is *evaluation-driven* (§3.6) — add adversarial fixtures and tune against measured FP/FN rates.

### 3.5 The data flywheel (continuous improvement)
Decagon's five components form a **data flywheel**; DoorDash **mines user-generated content** with clustering+LLMs to auto-surface the highest-ROI KB gaps and draft articles "in minutes instead of weeks." The agent improves because the *knowledge base and eval set* improve, not because the prompt got cleverer.

→ *This repo:* today the KB is static under `data/`. A flywheel would: log every escalation reason, cluster the "no_kb_coverage" escalations, and turn recurring gaps into new KB articles — directly raising future retrieval scores and deflection rate.

### 3.6 Relentless evaluation
Fin publishes an **AI Agent Evaluation Framework**; the consensus practice is **automated accuracy tests weekly/monthly + manual spot-checks + escalation-pattern review**. "Answer grounding evaluation assesses whether every response can be traced to a verified source."

→ *This repo:* the self-assessment in [ARCHITECTURE.md](code/ARCHITECTURE.md) (dimension ratings, three hardest tickets, predicted adversarial categories) is *exactly the right instinct* but done manually, once. Productionizing it as a golden-ticket regression harness (see [update-triage-agent.md](update-triage-agent.md) §5.4) is the highest-leverage quality investment — it's what lets every other change above be verified instead of guessed.

---

## 4. Case studies distilled

| Company | What they built | Headline result | Transferable lesson |
|---|---|---|---|
| **Klarna** (OpenAI) | AI assistant, 35+ languages, 23 markets | 2.3M chats/mo = ⅔ of volume, work of ~700–853 agents, resolution 11 min → <2 min, ~$40–60M/yr; **then partially reversed in 2025** | Deflect the long tail, **measure honestly, escalate hard cases early** — over-automation backfires |
| **Intercom Fin** | RAG on OpenAI+Anthropic | ~51–67% resolution; $1M guarantee @ 65% floor | Grounded RAG + published resolution benchmark; multi-provider model mix |
| **Zendesk** | Intelligent Triage | Intent 80–90% acc. | Intent + sentiment + entity tagging drives routing; long-tail is the hard part |
| **Salesforce** | Einstein + Agentforce | — | Meet the data where it lives (CRM); layer agents on classification |
| **Decagon** | AOP "Agent Engine" + data flywheel | — | Natural-language procedures + code config; flywheel for continuous improvement |
| **Sierra** | "Agent OS" | — | Policy enforcement + business actions as first-class infra |
| **DoorDash** | RAG + LLM Guardrail + LLM Judge | ~90% fewer hallucinations, ~99% fewer compliance issues; UGC-mined KB | Guardrail + judge around the generator; mine conversations to close KB gaps |
| **Uber Genie** | Agentic RAG (internal) | +27% acceptable, −60% incorrect | Invest in *retrieval* (query opt / source ID / refinement), not just generation |
| **Airbnb** | ML IVR + LLM ranking | — | LLM-based ranking on top of retrieval/routing |

---

## 5. Gap analysis — this repo vs. the field

| Capability | Industry standard | This repo today | Recommendation |
|---|---|---|---|
| Intent classification | ✅ (Zendesk 80–90%) | ✅ `classify` node | Track accuracy on a labeled set; tune taxonomy fit |
| Grounded RAG | ✅ universal | ✅ hybrid BM25+vector+RRF+rerank (above avg) | Cross-encoder rerank; multilingual BM25 |
| Guardrails (pre-LLM) | ✅ | ✅✅ strong safety node | Add adversarial eval set; cut PII FP rate |
| Grounding check (post-LLM) | ✅ LLM-judge (DoorDash) | ⚠️ embedding cosine only | Add a **correction loop** on low grounding |
| Confidence escalation | ✅ ~0.85 floor | ✅ weighted formula + retroactive | **Calibrate** threshold; escalate on generate failure |
| Human handoff w/ context | ✅ | ✅ escalation templates + routing | Pass full transcript + reason to the human queue |
| Prompt caching | ✅ (85% latency cut) | ❌ | Reorder prompts; enable provider caching |
| Semantic caching | ✅ (30%+ repeats) | ❌ | Cache templates + FAQ answers by query embedding |
| Model routing/cascade | ✅ highest-ROI | ⚠️ partial (multi-provider) | Cascade to bigger model only on borderline cases |
| Streaming | ✅ | ❌ | Stream in `chat.py` |
| Batch/retrieval parallelism | ✅ | ❌ sequential | Parallelize BM25/vector + ticket-level concurrency |
| Data flywheel | ✅ (DoorDash/Decagon) | ❌ static KB | Cluster `no_kb_coverage` escalations → new articles |
| Continuous eval | ✅ weekly/monthly | ⚠️ manual, one-off | Golden-ticket regression harness in CI |

**Bottom line:** this repo is *architecturally ahead* of most vendors on retrieval sophistication and pre-LLM safety, and *behind* on the operational layers — caching/latency, cascades, a correction loop, a data flywheel, and automated evaluation. Those are exactly the items already queued in [update-triage-agent.md](update-triage-agent.md).

---

## Sources

**Klarna**
- [Klarna — AI assistant handles two-thirds of chats in first month](https://www.klarna.com/international/press/klarna-ai-assistant-handles-two-thirds-of-customer-service-chats-in-its-first-month/)
- [OpenAI — Klarna's AI assistant does the work of 700 agents](https://openai.com/index/klarna/)
- [Twig — What Klarna's AI Did in 30 Days, and What Broke](https://www.twig.so/blog/how-klarna-is-revolutionizing-customer-support-with-ai)
- [AltairaLabs — The Klarna Effect](https://www.altairalabs.ai/blog/the-klarna-effect/)

**Intercom Fin**
- [Intercom — Fin AI Agent explained](https://www.intercom.com/help/en/articles/7120684-fin-ai-agent-explained)
- [CallSphere — Fin's 67% resolution rate](https://callsphere.ai/blog/vw1b-intercom-fin-ai-67-percent-resolution)
- [Fin — AI Agent Evaluation Framework for Customer Service](https://fin.ai/learn/how-to-evaluate-ai-agents-customer-service)

**Zendesk / Salesforce**
- [Zendesk — About intelligent triage](https://support.zendesk.com/hc/en-us/articles/4964463770650-About-intelligent-triage)
- [Zendesk — Automatically classifying tickets with intelligent triage](https://support.zendesk.com/hc/en-us/articles/4550640560538-Automatically-classifying-tickets-with-intelligent-triage)

**Decagon / Sierra**
- [ZenML — Decagon: Building a Production AI Agent System](https://www.zenml.io/llmops-database/building-a-production-ai-agent-system-for-customer-support)
- [Decagon — AI customer service challenges and solutions](https://decagon.ai/blog/ai-chatbot-challenges)
- [eesel — Decagon vs Sierra (2026)](https://www.eesel.ai/blog/decagon-vs-sierra)

**DoorDash / Uber / Airbnb**
- [DoorDash — Path to high-quality LLM-based Dasher support automation](https://careersatdoordash.com/blog/large-language-modules-based-dasher-support-automation/)
- [DoorDash — Scalable LLM approach to enhancing chatbot knowledge with UGC](https://careersatdoordash.com/blog/doordash-llm-chatbot-knowledge-with-ugc/)
- [ZenML — DoorDash: RAG-Based Dasher Support with Guardrails & Monitoring](https://www.zenml.io/llmops-database/rag-based-dasher-support-automation-with-llm-guardrails-and-quality-monitoring)
- [ZenML — Uber: Enhanced Agentic RAG for On-Call Engineering Support](https://www.zenml.io/llmops-database/enhanced-agentic-rag-for-on-call-engineering-support)

**Latency & quality techniques**
- [Portkey — Semantic Cache for LLMs](https://portkey.ai/blog/reducing-llm-costs-and-latency-semantic-cache/)
- [Maxim — How to Reduce LLM Cost and Latency (2026)](https://www.getmaxim.ai/articles/reduce-llm-cost-and-latency-a-comprehensive-guide-for-2026/)
- [PromptHub — Prompt Caching with OpenAI, Anthropic, and Google](https://www.prompthub.us/blog/prompt-caching-with-openai-anthropic-and-google-models)
- [Introl — Prompt Caching Infrastructure (2025)](https://introl.com/blog/prompt-caching-infrastructure-llm-cost-latency-reduction-guide-2025)
- [Morph — LLM Inference Optimization (2026)](https://www.morphllm.com/llm-inference-optimization)
- [Arthur — AI Agent Guardrails: Pre-LLM & Post-LLM Best Practices](https://www.arthur.ai/blog/best-practices-for-building-agents-guardrails)
- [IrisAgent — How to Reduce AI Hallucinations in Customer Support](https://irisagent.com/blog/how-to-reduce-ai-hallucinations-in-customer-support/)
