# HealthCore — AI Engineering Company Project

![AI Engineering](https://img.shields.io/badge/track-AI%20Engineering-green)
[![LangGraph](https://img.shields.io/badge/LangGraph-1.2.22-purple)](https://langchain-ai.github.io/langgraph/)
[![Python](https://img.shields.io/badge/Python-3.14-yellow)](https://python.org)

> _Instrucciones en español en [README.es.md](./README.es.md)._

**HealthCore** is a multi-site ambulatory care network operating 12 clinics across the US and UK. This repository implements the digital systems, tools, and AI agents built by its internal **HealthCore Digital** unit to modernize operations, improve patient experience, and enable data-driven decisions.

📄 The full company briefing is in [`CONTEXT.md`](./CONTEXT.md).

---

## 📦 Deliverables

| # | Deliverable | Stack | Status |
|---|-------------|-------|--------|
| 1 | **Corporate Website** — Bilingual (EN/ES) landing page with Schema.org markup and patient inquiry form | HTML, Tailwind CSS, vanilla JS | ✅ Complete |
| 2 | **Talent Pipeline Tracker** — Candidate management with filters, detail view, status updates, and notes | Next.js 19, React 19, TypeScript | ✅ Complete |
| 3 | **Suppliers Directory** — Centralized supplier registry with rate tracking, status changes, and soft-delete audit trail | FastAPI, Pydantic v2, TinyDB | ✅ Complete |
| 4 | **Authentication & User Management** — JWT login, registration, full password recovery flow, USER/ADMIN roles | FastAPI, python-jose, bcrypt, Resend | ✅ Complete |
| 5 | **Incidents Management System** — Standalone API for patient incidents with CSV legacy analysis and frontend | FastAPI (port 8010), TinyDB, Next.js | ✅ Complete |
| 6 | **Medical Supply Inventory** — 6 REST endpoints, stock calculated as net of deliveries minus consumption, 4 frontend pages | FastAPI, SQLModel, Supabase PostgreSQL | ✅ Complete |
| 7 | **Async Task Queue** — Redis + Celery with exponential backoff, Dead Letter Queue in TinyDB, Flower monitoring | Redis 7, Celery, Docker Compose | ✅ Complete |
| 8 | **Telemetry Pipeline & Dashboard** — 5 pandas metrics, standalone auth server, 5-panel backoffice dashboard | FastAPI, pandas, Supabase, Next.js | ✅ Complete |
| 9 | **Monthly Reporting** — ETL pipeline (Prefect 3), KPI API (port 8001), supply performance dashboard per clinic | Prefect, FastAPI, Supabase PostgreSQL | ✅ Complete |
| 10 | **Sales Forecast Model** — XGBoost regression with strict temporal 8/2 split, 12 causal features, walk-forward validation, statistical performance diagnostics | XGBoost, scikit-learn, pandas, matplotlib | ✅ Complete |
| 11 | **RAG Knowledge Base** — Retrieval-Augmented Generation over HealthCore policy documents (insurance, appointments, referrals, checklists) | Qdrant, pplx-embed-v1, DeepSeek-v4, FastAPI | ✅ Complete |
| 12 | **LangGraph Support Agent** — Decision graph wrapping RAG pipeline with explicit state, checkpointing, tracing, and HTTP endpoint | LangGraph 1.2.22, MemorySaver, httpx | ✅ Complete |
| 13 | **LangGraph Agent — External Tools** — Added real-time incident and inventory query tools. Auto-routing between RAG, tools, or both via regex classification (no LLM). 5s timeout, honest fallback. 32 verification tests. | LangGraph, httpx, regex | ✅ Complete |
| 14 | **MCP Server — OAuth-Protected Tools** — Model Context Protocol server exposing Incidents (5 tools) and Inventory (5 tools) as MCP tools, protected with OAuth 2.1 Resource Server via mcpauth. Inventory write operations explicitly rejected (RETO 2). LangGraph agent integrated via langchain-mcp-adapters. All requirements validated through comprehensive testing. | FastMCP, mcpauth, langchain-mcp-adapters, Streamable HTTP | ✅ Complete |
| 15 | **LangGraph Agent — Persistent Memory + Guardrails** — Agent with automatic memory lifecycle management. TinyDB-backed memory (separate from RAG), dual PHI validation (8 HIPAA+UK GDPR patterns), explicit user approval required (never assumed), lexical intent classifier (no LLM), single pending proposal, full audit trail (8 event types), automatic consolidation (threshold 50 facts, TTL 90 days). **Plus**: 3-layer deterministic guardrails (regex, no LLM): system prompt security (5 rules), input classification (6 categories, ~100 patterns), output validation (PHI/instruction leak/format). RAG content isolation markers. Graph integration with 2 guardrail nodes + observability. 286 total tests. All requirements validated. | TinyDB, LangGraph, regex, Python 3.14 | ✅ Complete |
| 16 | **RFP Pipeline** — Complete multi-stage pipeline for ingesting RFPs, generating draft proposals per department, and managing human approval workflows. PDF ingestion (MarkItDown), readability metrics, two-stage classifier (regex + DeepSeek-v4 LLM), multi-agent orchestration (orchestrator→3 parallel workers→synthesizer), per-department draft generation with LLM evaluator cycles (readability, relevance, compliance), conflict detection (PHI, BAA/DPA, Capacity), deterministic arbitration, interrupt-based human approval with checkpointed SQLite persistence scoped per ticket, and final document synthesis. 9-node LangGraph pipeline. 21 end-to-end tests with real LLM. | FastAPI, Celery, LangGraph, SQLModel/PostgreSQL, DeepSeek-v4 | ✅ Complete |
| 17 | **Real-Time Communication** — Unified notification & chat system: SSE (Server-Sent Events) for unidirectional RFP ticket alerts and KPI threshold broadcasts with auto-reconnect, exponential backoff, Last-Event-ID replay, and circular buffer recovery; WebSocket for bidirectional compliance assistant chat with token-by-token streaming, generation abort, session recovery, and multi-client pub/sub fan-out. Single codebase, two complementary protocols. 166 real-time tests (20 SSE + 146 WebSocket). | FastAPI, LangGraph 1.2, asyncio, Next.js | ✅ Complete |
| 18 | **OWASP Top 10 Security Hardening** — Comprehensive OWASP Top 10 compliance across 3 lanes (backend, frontend, agentic system). 12 security controls implemented: CORS whitelist, agent auth, JWT with no fallback, Redis containment, `.env` permissions, SSH hardening, iptables firewall, rate limiting, dedicated user, project root permissions, OpenAPI docs gating. Server hardening: `PermitRootLogin no`, firewall (SSH:2222 only), rate limiting, persistent rules. 477 verification tests. | FastAPI, iptables, Docker, OWASP methodology | ✅ Complete |
| 19 | **NIST AI RMF Security Controls** — Implementation of the NIST AI RMF framework across 6 NIST functions (Govern, Identify, Protect, Detect, Respond, Recover) with 5 security controls: (1) RFP filename validation with extension allowlist and path traversal detection, (2) thread-safe rate limiting with default-deny and configuration validation, (3) MCP approval with TinyDB persistence, (4) MCP approval with SSE real-time notifications, (5) MCP approval with automatic TTL expiration. **Defense-in-depth architecture**: 5 layers — firewall iptables → JWT + CORS → AuthGuard → guardrails + rate limiting → MCP human approval. 189 security validation tests. | TinyDB, FastAPI, SSE, pytest | ✅ Complete |

---

## 🏗️ Architecture Overview

```text
uis/                        # User interfaces
├── website/                #   Public website (Next.js) + RAG Q&A page
├── backoffice/             #   Admin panel (Next.js): suppliers, inventory, incidents, telemetry, reporting, RFP dashboard, compliance chat
│   └── lib/                #     SSE client (sseClient.ts), WebSocket client (wsClient.ts)
└── talent-pipeline-tracker/#   Candidate tracker (Next.js)

services/                   # Backend services
├── api/                    #   Main FastAPI (port 8000) — auth, suppliers, inventory, agent endpoint
│   ├── routes/chat_ws.py   #     WebSocket chat endpoint /ws/chat
│   ├── sse/                #     SSE manager (pub/sub, circular buffer, keep-alive)
│   ├── guardrail_middleware.py  #  HTTP guardrails: input/output validation, RFP filename validation
│   └── rate_limit_middleware.py #  Rate limiting: fail-closed, default-deny, thread-safe TinyDB
├── incidents-api/          #   Incidents FastAPI (port 8010) — standalone
├── reporting/              #   Reporting FastAPI (port 8001) — monthly KPIs
├── telemetry/              #   Telemetry analysis + standalone auth server
├── agent/                  #   LangGraph agent — graph, tools, memory, guardrails
│   └── chat/               #     Chat session manager, pub/sub hub, models
├── celery_app.py           #   Celery app — async task definitions
├── nightly/                #   Nightly export job — background process
└── job_runner.py           #   State machine for job orchestration

mcps/                       # MCP Server (port 9100) — FastMCP + OAuth 2.1
                            #   10 tools (incidents + inventory) protected via mcpauth
├── approval.py             #   MCP human approval: TinyDB persistence, SSE notifications, TTL expiration

agentic_workflows_part3/    # Part 3: LangGraph pipeline — human approval, conflict detection,
                            #   arbitration, checkpointing, final document synthesis

real-time-communication.md  # Real-time systems design doc — SSE notifications + WebSocket chat
                            #   architecture, wire protocol, recovery strategies, invariants

data/                       # Data layer
├── raw/                    #   Raw data (CSV)
├── process/                #   Processed data, TinyDB databases
├── pipelines/              #   RAG pipeline, RFP intake pipeline, ETL pipeline
│   └── rfp_intake/         #   RFP LangGraph pipeline: converter, classifier, workers,
│                           #     orchestrator, Part 2 cycle, 9-node graph
├── checkpoints/            #   Checkpoint SQLite databases per ticket (Part 3)
├── eval/                   #   Test queries, evaluation reports
└── migrations/             #   Database migration SQL

agents/                     # Agent templates and tool documentation
docs/                       # Architecture, RAG design, telemetry plan, serialization analysis
scripts/                    # CLI tools: sales forecast, model evaluation, nightly export,
                            #   seed data, E2E test, smoke test, RFP ticket reprocess
tests/                      # Test suites: pipelines, nightly, agent, RAG, evaluation, RFP
```

**Backend architecture:** Most APIs use TinyDB for auth and operational data. Inventory and reporting use Supabase PostgreSQL. A standalone auth server avoids SQLModel/Python 3.14 incompatibility. The MCP Server (`mcps/`) exposes incident and inventory tools via Model Context Protocol with OAuth 2.1 protection. The **RFP Pipeline** (`data/pipelines/rfp_intake/`) uses LangGraph with 9 nodes across 3 integrated stages (ingestion, draft generation, human approval + synthesis), with checkpointing in SQLite (`data/checkpoints/`) and official state persisted to PostgreSQL. The **Part 3 module** (`agentic_workflows_part3/`) handles conflict detection, arbitration, interrupt-based approval, and final document synthesis.

**Docker:** Services communicate via Docker Compose under `healthcore-net`. See [`docker-compose.yml`](./docker-compose.yml).

---

## 🔧 Quick Start

```bash
# Prerequisites: Python 3.14, Node 22, uv 0.13+, Docker (optional)
uv sync                      # Install Python dependencies
cd uis/backoffice && npm install  # Install frontend dependencies
cd uis/website && npm install
```

### Run APIs

```bash
# Main API (port 8000) — auth, suppliers, inventory
uv run uvicorn services.api.main:app --reload --port 8000

# Incidents API (port 8010)
uv run uvicorn services.incidents-api.main:app --reload --port 8010

# Reporting API (port 8001)
uv run uvicorn services.reporting.main:app --reload --port 8001

# Telemetry standalone server (port 8000)
uv run python services/telemetry/server_standalone.py

# RAG standalone server (port 8000 — avoids SQLModel)
uv run python services/api/routes/rag_standalone.py

# MCP Server (port 9100) — OAuth-protected tools with dev token
uv run uvicorn mcps.server:app --host 0.0.0.0 --port 9100
# MCP Server will start with authentication ENABLED by default.
# Use the dev token: hc_dev_token_no_usar_en_produccion
# To connect via MCP Playground or CLI: add Authorization header with this token.
```

### Run Frontends

```bash
cd uis/backoffice && npm run dev      # Backoffice (port 3001)
cd uis/website && npm run dev          # Website (port 3000)
cd uis/talent-pipeline-tracker && npm run dev  # Tracker (default port 3000)
```

### Run Tests

```bash
# All pipeline tests (agent, RAG, sales forecast, temporal CV)
uv run python -m pytest tests/pipelines/ -v

# Agent-specific (32 tests)
uv run python -m pytest tests/pipelines/test_agent_graph.py -v

# RAG-specific (26 tests)
uv run python -m pytest tests/pipelines/test_rag.py -v

# Sales forecast (19 tests)
uv run python -m pytest tests/pipelines/test_sales_forecast_split.py -v

# MCP Server auth (10 tests)
uv run pytest tests/test_mcp_server_auth.py -v

# Fase 2 NIST security tests — guardrails, rate limiting, MCP approval (76 tests)
uv run python -m pytest tests/security/test_phase2_guards.py -v --tb=short

# Combined security suite — phase2 + prompt injection (189 tests)
uv run python -m pytest tests/security/test_phase2_guards.py tests/security/test_prompt_injection.py -v --tb=short

# Full security suite — OWASP + Fase 2 + prompt injection
uv run python -m pytest tests/security/ -v --tb=short

# Real-Time tests — SSE notifications (20) + WebSocket chat (146)
uv run python -m pytest tests/pipelines/test_sse_events.py tests/pipelines/test_chat_websocket.py -v

# Nightly job (30 tests)
.venv-nightly/bin/python -m pytest tests/nightly -q
```

### Run Docker Stack

```bash
docker compose up --build    # Builds and starts all services
```

---

## 🧠 LangGraph Agent — Key Details

The support agent is implemented as a LangGraph `StateGraph` with **13 nodes** and **8 conditional routers**. It reuses existing RAG functions (`retrieve`, `generate_answer`) without rewriting them.

**Main Flow:** `receive_question` → `load_memory_context` → (process_proposal / `classify_query`) → (tool and/or RAG) → `synthesize_tool_answer` / `generate_answer` → `auto_evaluate_memory` → END

- **Classification:** Regex-based (no LLM needed). Decides between RAG, incident tool, inventory tool, or a combination.
- **Tools:** Read-only (GET). Query real incident and inventory services. 5s timeout. All errors produce honest fallback responses.
- **Persistent Memory (Part 1):** The agent can remember operational facts across conversations (staff preferences, incident patterns, operational settings) with explicit user control. Uses TinyDB (separate from RAG), dual PHI validation, lexical intent classifier (no LLM), and auto-consolidates/expires old facts. 113 agent+memory tests in test_agent_graph.py.
- **Harness & Guardrails (Part 2):** Three-layer deterministic (regex, no LLM) safety system documented in [`agent-memory-harness-guard.md`](./agent-memory-harness-guard.md):
  - **Harness** — Secure system prompt generation (`build_system_prompt`) with identity, domain, 5 hard behavior rules, and RAG content isolation (`wrap_rag_context` via `--- BEGIN/END REFERENCE DOCUMENTS ---` markers).
  - **Content Guardrail** — Input scope classification (`classify_input_scope`) into 6 categories (domain, small_talk, personal_task, jailbreak, phi_in_query, gradual_extraction) using ~100 regex patterns. No LLM involved.
  - **Output Guardrail** — Response validation (`validate_output`) checking for PHI leaks, instruction leaks, forbidden terms, and format compliance. 62 deterministic tests (with parametrisation).
- **Tracing:** Each run produces a JSON trace persisted to `services/agent/traces/{run_id}.json`.
- **Endpoint:** `POST /agent/query` (thin FastAPI layer — no business logic).
- **Docs:** [`agente-soporte-langgraph.md`](./agente-soporte-langgraph.md) (Spanish), [`agent-memory-harness-guard.md`](./agent-memory-harness-guard.md).

---

## 🔧 MCP Server — OAuth-Protected Tools — Key Details

Model Context Protocol server exposing internal tools as MCP resources, protected with **OAuth 2.1 Resource Server** via **mcpauth**. Designed for the LangGraph agent to consume via `langchain-mcp-adapters`.

- **10 tools:** Incidents (5 — CRUD + summary) and Inventory (5 — 2 read + 3 explicit write rejection).
- **OAuth enforcement:** `SelectiveBearerASGI` wrapper — public routes (`/.well-known/`, `/health`) bypass auth; `/mcp` requires Bearer JWT.
- **Authentication enabled by default:** Dev mode uses token `hc_dev_token_no_usar_en_produccion` with all scopes. Production uses JWKS endpoint (`MCP_JWKS_URI`).
- **Scopes:** Minimum privilege — `incidents.read`, `incidents.write`, `inventory.read`, `inventory.write`. Each tool enforces its required scope.
- **Logging:** All tool invocations logged with client subject (`client=<sub>`), tool name, success/error status, and error details.
- **Write rejection (RETO 2):** `create_product`, `update_product`, `delete_product` exist and are discoverable but return `{"error": "read_only", "success": false, "code": "INVENTORY_READ_ONLY"}`.
- **LangGraph integration:** Agent migrated from direct HTTP to MCP Client via `langchain-mcp-adapters` (`load_mcp_tools()`). Nodes are `async def` with `await tool.ainvoke()`.
- **Transport:** Streamable HTTP (`stateless_http=True`). DNS rebinding protection disabled for tunnel compatibility.
- **Docs:** [`mcp-server.md`](./mcp-server.md), [`mcps/README.md`](./mcps/README.md).

---

## 📊 Sales Forecast Model — Key Details

XGBoost regression trained on 84 months (2016–2023), tested on 24 unseen months (2024–2025). No data leakage. Walk-forward validation.

- **Metrics (test):** RMSE $154.9K (5.5% of mean revenue), MAPE 3.5%, Gini 0.82, K²/R² 0.81
- **Variability band:** ±$265K (87.5% empirical coverage)
- **Performance diagnostics:** CV gap analysis with documented model behavior characterization.
- **Docs:** [`predic-ventas-model-regresion.md`](./predic-ventas-model-regresion.md) (Spanish).

---

## 📚 RAG Knowledge Base — Key Details

Retrieval-Augmented Generation over 4 HealthCore policy documents. Embedded with `pplx-embed-v1` (1024-dim) into Qdrant. Generates answers with `deepseek-v4-flash`.

- **12 chunks** (3 per document), 450 chars max, 140 chars min
- **Recall@3:** 100% (validated against 8 representative queries)
- **Frontend:** Q&A chat page on the public website (`uis/website/app/rag/`)
- **Docs:** [`docs/rag/rag-design.md`](./docs/rag/rag-design.md) (EN) / [`rag-design.es.md`](./docs/rag/rag-design.es.md) (ES)

---

## 🗃️ RFP Pipeline — Key Details

Complete multi-stage pipeline for processing RFPs (Requests for Proposals) from PDF upload to approved final document. Built as a **9-node LangGraph pipeline** with three integrated stages covering ingestion, draft generation, and human approval workflows.

**Flow:** `PDF upload → MarkItDown conversion → Two-stage classifier (regex + LLM) → Orchestrator → 3 parallel workers (Revenue, Clinical, Compliance) → Synthesizer → Draft generation per department with LLM evaluator cycle → Conflict detection → Arbitration → Human approval with checkpoints → Final document synthesis`

**Key characteristics:**
- **Async architecture:** `POST /rfp/upload` → `202 Accepted` with ticket UUID. Celery background task runs the pipeline. Frontend polls `GET /rfp/tickets/{ticket_id}`.
- **9-node LangGraph** integrating ingestion, draft generation, per-department generator-evaluator cycle (3 parallel async evaluators: readability, relevance, compliance), conflict detection, interrupt-based human approval with SQLite checkpoints, and final synthesis.
- **Status lifecycle:** 11 states from `nuevo` → `terminado` (see [`agentic-workflows.md`](./agentic-workflows.md) for details).
- **Tests:** **21 end-to-end tests** with real LLM (DeepSeek v4 Flash via 4Geeks AI) covering all stages, DB persistence, and edge cases.
- **Docs:** [`agentic-workflows.md`](./agentic-workflows.md) (full design), [`data/pipelines/rfp_intake/`](./data/pipelines/rfp_intake/), [`agentic_workflows_part3/`](./agentic_workflows_part3/)

---

## 📁 Key Documentation

| File | Content |
|------|---------|
| [`CONTEXT.md`](./CONTEXT.md) | Full company briefing (HealthCore, departments, problems) |
| [`agente-soporte-langgraph.md`](./agente-soporte-langgraph.md) | LangGraph agent architecture (Part 1 + Part 2) |
| [`predic-ventas-model-regresion.md`](./predic-ventas-model-regresion.md) | Sales forecast model — design, metrics, performance diagnostics |
| [`docs/rag/rag-design.md`](./docs/rag/rag-design.md) | RAG knowledge base design |
| [`background-processes.md`](./background-processes.md) | Background job architecture |
| [`message-queues-asyns-task.md`](./message-queues-asyns-task.md) | Asynchronous Task Queue — Redis + Celery |
| [`docs/ARCHITECTURE_PROPOSAL.md`](./docs/ARCHITECTURE_PROPOSAL.md) | Overall architecture proposal |
| [`mcp-server.md`](./mcp-server.md) | MCP Server — OAuth-protected tools, architecture, setup |
| [`agent-memory-harness-guard.md`](./agent-memory-harness-guard.md) | LangGraph Agent Persistent Memory + Harness & Guardrails — architecture, system prompt hardening, 3-layer deterministic safety, flow diagrams |
| [`agentic-workflows.md`](./agentic-workflows.md) | RFP Pipeline (Hito 9, Parts 1+2+3) — complete design from PDF ingestion through draft generation, human approval, and final document synthesis |
| [`real-time-communication.md`](./real-time-communication.md) | Real-Time Communication System — SSE notifications (RFP tickets, KPI alerts) + WebSocket chat (Compliance Assistant): architecture, wire protocol, pub/sub, recovery strategies, design invariants |
| [`nist-security-practices.md`](./nist-security-practices.md) | NIST AI RMF compliance framework — 6 NIST functions, 27 implemented controls, 189 security tests, 10-item improvement roadmap, 4 appendices |
| [`secure-ai-applications.md`](./secure-ai-applications.md) | OWASP Top 10 security analysis — 3 lanes (backend, frontend, agentic), 26 security controls, 12 server hardening steps |
| [`memory-bank/`](./memory-bank/) | Development progress, active context, system patterns, tech decisions |

---

## 🧪 Test Coverage

- **Pipeline tests** (`tests/pipelines/`) cover agent, RAG, and sales forecast — all runnable with `uv run python -m pytest`
- Agent tests include: graph compilation, conditional routing, traceability, grounded RAG behavior, tool routing, tool fallback, mixed synthesis, memory lifecycle (PHI validation, store CRUD, intent classification, pipeline orchestration, graph integration), and harness integration
- **Guardrail tests** (`tests/pipelines/test_guardrails.py`): 62 deterministic tests covering **Harness** (system prompt structure, RAG isolation, jailbreak defenses), **Content Guardrail** (all 6 scope categories), and **Output Guardrail** (PHI, instruction leaks, format). Pure Python — no LLM, no network, no database.
- **NIST security validation** (`tests/security/test_phase2_guards.py`): **76 tests** across 12 classes covering HTTP guardrail middleware, rate limiting (fail-closed, default-deny, config validation), MCP approval lifecycle (persistence, SSE notifications, expiration), PHI leakage detection, endpoint integration, and supplier inventory.
- **Prompt injection validation** (`tests/security/test_prompt_injection.py`): **113 tests** covering jailbreak, PHI, gradual extraction, safe filename validation, and RFP route import integrity.
- **Combined security suite**: 76 + 113 = **189 security tests** complementing the OWASP suite (277+ tests).
- **Total agent suite**: 125 graph tests + 62 guardrail tests = **187 tests**.
  - All security and agent tests are integrated into the CI gating process.
  - Memory system: 11 requirements validated end-to-end.
  - Guardrails: 3 deterministic modules, 62 tests, 6 input scope categories, ~100 regex patterns — all LLM-free.
  - Each deliverable includes verifiable requirements with automated validation.


---

## Project-specific notes

- This repository currently includes a bilingual static website (`index.html`, `index.es.html`, `application.html`, `application.es.html`) and form validation logic in `validation.js`.
- A Next.js app for Talent Pipeline Tracker exists in `uis/talent-pipeline-tracker`.
- TypeScript validation commands currently available:
  - `npm run typecheck`
  - `cd uis/talent-pipeline-tracker && npm run typecheck`

---

**Developer Wendy Sanchez**
