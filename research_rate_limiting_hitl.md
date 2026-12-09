# Research Report: Rate Limiting & HITL Approval in HealthCore

> **Date:** 2026-12-07
> **Scope:** Rate limiting, MCP HITL approval, WebSocket security, RAG/RFP pipeline, logging audit
> **Methodology:** Code review of all relevant source files

---

## 1. Rate Limiting (Rubric D)

### 1.1 Implementation Files

| File | Role |
|---|---|
| `services/api/rate_limit_middleware.py` | **New middleware (Phase 2C)** — per-endpoint rate limiting for RAG, Knowledge, Chat, RFP |
| `services/api/rate_limiter.py` | **Legacy rate limiter** — password-reset only (`/forgot-password`) |
| `services/api/database.py` (line 60) | `get_rate_limits_table()` — returns TinyDB table named `"password_reset_rate_limits"` |
| `services/api/rate_limit_middleware.py` (line 122) | **Also uses `database.get_rate_limits_table()`** — same TinyDB table for endpoint rate limiting |

### 1.2 Endpoints Covered

| Endpoint | Endpoint Group | Default Limit | Window | File:Line |
|---|---|---|---|---|
| `POST /rag/query` | `rag_query` | 30 requests | 60s | `rag.py:99` |
| `POST /knowledge/query` | `knowledge_query` | 30 requests | 60s | `knowledge.py:79` |
| WebSocket `/ws/chat` (events) | `chat_ws` | 20 messages | 60s | `chat_ws.py:296` |
| `POST /rfp/upload` | `rfp_upload` | 10 requests | 300s (5 min) | `rfp.py:118` |

### 1.3 Architecture

- **Key derivation:** SHA-256(user_id + "::" + endpoint_group) → truncated to 16 hex chars (`_user_key()`, line 56)
- **Storage:** TinyDB table `"password_reset_rate_limits"` (shared with legacy password-reset rate limiter!)
- **Window:** Sliding window based on timestamp comparison (`_now() - window_seconds`)
- **Cleanup:** `_clean_stale_entries()` removes expired entries per key before counting
- **Fail-closed:** If `database.get_rate_limits_table()` throws or any internal error occurs, returns `False` (deny) — lines 115-120, 131-137

### 1.4 What's Missing / Gaps

| # | Finding | Severity |
|---|---|---|
| **GAP-1** | **`interrupt_requested` in WebSocket bypasses rate limiting.** Only `user_message` event goes through `check_endpoint_rate_limit()`. The `interrupt_requested` event (which can inject `new_input` to redirect generation) is NOT rate-limited. | **Medium** |
| **GAP-2** | **RFP `/approve` endpoint has no rate limiting.** The `POST /rfp/tickets/{ticket_id}/approve` endpoint allows unlimited approval attempts. | **Low** (authenticated) |
| **GAP-3** | **RFP SSE `/events` endpoint has no rate limiting.** SSE stream could be abused for connection exhaustion. | **Low** (JWT required) |
| **GAP-4** | **RAG `/setup` and `/health` endpoints not rate-limited.** These could be used for DoS on Qdrant. | **Low** |
| **GAP-5** | **TinyDB atomicity concern.** `table.count(lambda)` + `table.insert()` is NOT atomic. Under concurrent requests (FastAPI async), two requests could both pass the count check and insert, resulting in effective limit of `2*max_requests` for a brief window. TinyDB has no row-level locking or transactions. The `_clean_stale_entries()` also iterates all documents and does bulk remove — not atomic. | **Medium** |
| **GAP-6** | **Legacy and new rate limiters share the same TinyDB table.** `rate_limiter.py` and `rate_limit_middleware.py` both call `database.get_rate_limits_table()` which returns table named `"password_reset_rate_limits"`. The legacy limiter stores `{"email_hash": ..., "timestamp": ...}` while the middleware stores `{"key": ..., "endpoint_group": ..., "timestamp": ...}`. These coexist in the same table but with different schemas — the legacy `_clean_stale_entries` filters by `email_hash` and the middleware's filters by `key`, so they don't interfere. However, if the table structure is ever migrated this coupling could cause issues. | **Low** (informational) |
| **GAP-7** | **No Redis/PostgreSQL rate limiting.** TinyDB is file-based, single-process, and not designed for concurrent production workloads. | **Info** |

### 1.5 Existing Tests

| Test File | What It Covers |
|---|---|
| `tests/security/test_phase2_guards.py` | `TestCheckEndpointRateLimit` class (lines 170-225): known endpoint allows, unknown allowed, rate blocks after threshold, independent users/endpoints, fail-closed on DB error |
| `services/api/tests/test_auth_forgot_password.py` | Legacy rate limiter tests for password-reset endpoint |
| NO test for concurrent rate limit race conditions | — |

---

## 2. HITL Approval — MCP (Rubric F)

### 2.1 Implementation Files

| File | Role |
|---|---|
| `mcps/approval.py` | **Core approval module** — stores pending/approved/rejected records in-memory dict |
| `mcps/tools.py` | **MCP tools** — `create_incident`, `update_incident_status` require approval; inventory tools are read-only |

### 2.2 Approval Flow

```
1. Agent calls create_incident() or update_incident_status()
2. tools.py calls require_write_approval(operation, params, requested_by)
3. approval.py checks MCP_SKIP_APPROVAL env var (at call time):
   - IF true → returns {"approved": True, "id": "skip-flag", ...}
   - IF false/not set → creates pending record, returns {"approved": False, "id": "<uuid>", ...}
4. tools.py checks result["approved"]:
   - IF False → returns {"success": False, "error": "approval_required", "approval_id": ...}
   - IF True → proceeds to HTTP call, then calls record_approval_outcome()
5. External operator approves via record_approval_outcome(id, "approved", "reviewer")
```

### 2.3 Tools Requiring Approval

| Tool | File:Line | Read-only? |
|---|---|---|
| `create_incident` | `mcps/tools.py:101-153` | Write — **requires approval** |
| `update_incident_status` | `mcps/tools.py:229-280` | Write — **requires approval** |
| `get_incident` | `mcps/tools.py:157-176` | Read — no approval |
| `list_incidents` | `mcps/tools.py:179-220` | Read — no approval |
| `get_summary` | `mcps/tools.py:283-289` | Read — no approval |
| `get_product` | `mcps/tools.py:336-345` | Read — no approval |
| `list_products` | `mcps/tools.py:348-370` | Read — no approval |
| `create_product` | `mcps/tools.py:379-396` | **Explicitly read-only** (returns `read_only` error) |
| `update_product` | `mcps/tools.py:399-419` | **Explicitly read-only** (returns `read_only` error) |

### 2.4 Approval Properties Assessment

| Rubric Requirement | Status | Evidence |
|---|---|---|
| **Explicit** | ✅ YES | Each write tool explicitly calls `require_write_approval()` before execution |
| **Before execution** | ✅ YES | Approval check happens at the top of each write function, before any HTTP call |
| **Bound to action+params** | ✅ YES | `require_write_approval()` receives operation name AND parameters dict (line 143: `params = {"title":..., "description":..., ...}`) |
| **Server-verified** | ✅ PARTIALLY | The approval record is created server-side in `_approval_store` dict. However, the approval is in-memory only — a server restart loses all pending approvals. The `record_approval_outcome()` function does validate that the record exists and is "pending" before changing status. |
| **Not reusable** | ✅ PARTIALLY | `record_approval_outcome()` rejects status changes on non-pending records (line 132: `if record["status"] != "pending"`). However, there's no concept of "consumed" — once approved, the tool checks `result["approved"]` and proceeds. The approval record stays "approved" and could in theory be reused if the tool is called again with the same approval_id (but the tool always generates a NEW approval_id per call). |
| **Audited** | ✅ YES | All approval events are logged via `logger.info()` with operation name, approval_id, requested_by, and sanitized params (line 106-108). Outcome recording also logged (line 148-150). |


### 2.5 Gaps Found

| # | Finding | Severity |
|---|---|---|
| **GAP-8** | **Approval store is in-memory only.** A server restart wipes all pending approval records. Production would need TinyDB/Redis/PostgreSQL for persistence. | **Medium** |
| **GAP-9** | **No real notification mechanism.** The code has a comment (line 64-67) saying "In production, this would: 1. Create pending record. 2. Notify operator via webhook/email/UI. 3. Block until operator approves/rejects." Currently only step 1 is implemented. | **Medium** |
| **GAP-10** | **`MCP_SKIP_APPROVAL` bypass is env-var based.** While it's checked at call-time (not import-time), any process that can set env vars (or a compromised test environment) can bypass all approvals silently. | **Low** (dev/test only) |
| **GAP-11** | **No timeout/expiry on pending approvals.** A pending approval stays pending indefinitely. No TTL or garbage collection. | **Low** |
| **GAP-12** | **Approver identity is NOT verified in approval endpoint.** The `record_approval_outcome()` accepts `reviewed_by: str = "system"` — any caller can set this to any value. There's no authentication of who is approving. | **Medium** |

---

## 3. WebSocket Security (Rubric I)

### 3.1 Implementation Files

| File | Role |
|---|---|
| `services/api/routes/chat_ws.py` | WebSocket endpoint at `/ws/chat` |
| `services/agent/chat/manager.py` | Chat session manager with `_run_agent_stream()` |
| `services/agent/chat/models.py` | Event payload models |
| `services/agent/chat/pubsub.py` | Pub/sub hub per session |
| `services/agent/chat/streaming_rag.py` | Streaming RAG with output guardrails |

### 3.2 Authentication

- JWT token in query string: `?token=<JWT>&session_id=<chat_xxx>` (line 168-169)
- `_verify_token()` (line 74-132): decodes JWT, verifies signature + expiry, checks user exists in DB and is active
- Falls back to **reject connection** (WS 1008) on any validation failure — no degraded mode
- **Session ownership verified:** `get_or_create_session()` checks that the session's `user_id` matches the JWT's `sub` (manager.py:85-88)

### 3.3 Event Processing & Guardrails

| Event | Input Guardrail? | Output Guardrail? | Rate Limited? |
|---|---|---|---|
| `user_message` | ✅ `classify_input_scope(text)` at line 319 | ✅ `validate_output()` in `_run_agent_stream()` (manager.py:506-515) | ✅ `check_endpoint_rate_limit(user_id, "chat_ws")` at line 296 |
| `interrupt_requested` (with new_input) | **❌ NONE** — `new_input` does NOT go through `classify_input_scope()` (lines 331-348) | ✅ Output still validated before transmit (new generation goes through `_run_agent_stream`) | **❌ NOT rate-limited** |

### 3.4 Critical Finding: `interrupt_requested` Security Gap

**Location:** `services/api/routes/chat_ws.py`, lines 331-348

The `interrupt_requested` event:
1. **Does NOT call `classify_input_scope()`** on `new_input` — a jailbreak prompt sent via interrupt bypasses input guardrails
2. **Does NOT call `check_endpoint_rate_limit()`** — an attacker can send unlimited interrupt requests
3. **Sends directly to `manager.handle_interrupt()`** which cancels current generation and starts a new turn with the unvalidated input

The only saving grace is that:
- The output guardrail (`validate_output()`) still runs in `_run_agent_stream()` before transmitting to frontend (manager.py:506)
- So a blocked response won't leak PHI or system prompts, but the LLM **was still called with malicious input** (waste of tokens / API cost)

**Existing test awareness:** `tests/security/test_prompt_injection.py` line 445 (`test_websocket_interrupt_requested_missing_guardrails`) explicitly documents this as a GAP and uses `pytest.skip()`.

**Test file:** `tests/security/test_prompt_injection.py`, class `TestWebSocketInjection` (lines 428-480)

### 3.5 Additional WebSocket Findings

| # | Finding | Severity |
|---|---|---|
| **GAP-13** | `receive_text()` has a size limit of 100,000 chars (line 276) — adequate but no per-event-type size limit beyond the 50,000 char check for `text` in `user_message`. | **Info** |
| **GAP-14** | Session state is entirely in-memory — no persistence. Server restart loses all active sessions and generation state. | **Low** (design choice) |
| **GAP-15** | No CSRF/Origin check on WebSocket upgrade (the WebSocket spec doesn't support custom headers from browser JS, but the token-in-URL approach is standard). | **Info** |

---

## 4. RAG/RFP Pipeline Security (Rubric I)

### 4.1 RFP Upload — Content Extraction

**File:** `services/api/routes/rfp.py`

| Step | Guardrails Applied | Line |
|---|---|---|
| File extension check | `.pdf` only | 131-135 |
| File size check | Max 50 MB | 137-143 |
| **Filename guardrail** | `apply_input_guardrails(file.filename)` — only checks filename, NOT content | 126 |
| **PDF content** | **NO guardrails on extracted PDF content.** File content is saved to disk and passed to Celery task `process_rfp_pipeline.delay()`. The pipeline then extracts text via `data/pipelines/rfp_intake/` (converter.py, extract.py) — but there is NO input guardrail on the extracted text content. | **MISSING** |
| **Rate limiting** | `check_endpoint_rate_limit(user_id, "rfp_upload")` — 10 uploads per 5 min | 118-124 |

### 4.2 RFP Approval — Approver Identity

**File:** `services/api/routes/rfp.py`, lines 457-600

The `approve_ticket_department` endpoint:
- Requires JWT authentication via `_user = Depends(get_current_user)` (line 491)
- **BUT:** The `ApproveRequest` body contains `approver_name: str` and `approver_email: str` fields (lines 462-463) that are user-supplied
- **There is NO check** that `approver_name` or `approver_email` matches the authenticated user's identity
- The `approver_name` from the request body is stored directly in DB (line 578: `department.approver = body.approver_name`)
- An authenticated user could impersonate any approver name/email

**GAP-16:** Approver identity is **not authenticated** — the endpoint trusts user-supplied `approver_name` and `approver_email` fields without verifying they match the JWT token's identity. **Severity: High**

### 4.3 RAG Query — Content Guardrails

| Endpoint | Input Guardrail | Output Guardrail | Rate Limiting |
|---|---|---|---|
| `POST /rag/query` | ✅ `apply_input_guardrails(req.question)` (rag.py:95) | ✅ `apply_output_guardrails(answer)` (rag.py:116) | ✅ `check_endpoint_rate_limit(user_id, "rag_query")` (rag.py:99) |
| `POST /knowledge/query` | ✅ `apply_input_guardrails(req.question)` (knowledge.py:75) | ✅ `apply_output_guardrails(answer)` (knowledge.py:91) | ✅ `check_endpoint_rate_limit(user_id, "knowledge_query")` (knowledge.py:79) |

### 4.4 RAG Pipeline — Agent Graph

**File:** `services/agent/graph.py`

The agent graph also has its own guardrail nodes:
- `node_input_guardrail()` (line 324) — calls `classify_input_scope()` directly, adds `guardrail_blocked` and `guardrail_response` to state
- `node_output_guardrail()` (line 525) — calls `validate_output()`, replaces answer with safe fallback if invalid
- Both operate at the agent level, in addition to HTTP middleware

---

## 5. Logging Audit (Rubric E)

### 5.1 Agent Logging — `persist_trace()`

**File:** `services/agent/graph.py`, lines 212-244

The `persist_trace()` function creates a trace JSON file for each agent execution:

```
Fields stored:
  - run_id                    ✅ — unique execution ID
  - user_id                   ✅ — for access control
  - execution_status          ✅ — "ok", "error", or "blocked"
  - routing_log (sanitized)   ✅ — generic routing decisions, truncated to 120 chars
  - events                    ✅ — node name, status, timestamp, safe metadata (allowlisted keys)
  - num_chunks_retrieved      ✅
  - final_answer_length       ✅
  - timestamp                 ✅
```

**Allowlisted metadata keys** that may be stored:
`num_chunks`, `answer_length`, `question_length`, `classification`, `blocked`, `confidence`, `reason`, `issues`, `harness_active`, `llm_proposal`, `num_results`, `decision`

**NOT stored** (safe by design):
- ❌ Raw question text
- ❌ Raw answer text
- ❌ Raw error messages
- ❌ Raw PHI or chunk content

### 5.2 Guardrail Logging

| Location | What's Logged | PHI Risk |
|---|---|---|
| `guardrail_middleware.py:35-42` | `classification`, `reason`, first 100 chars of text | **Low** (truncated, but 100 chars could contain PHI if user typed it) |
| `guardrail_middleware.py:60-68` | `issues` (issue types only) | **Safe** |
| `content_guard.py` (multiple) | `classification`, `blocked`, `reason` | **Safe** |
| `output_guard.py:180` | "empty output rejected" | **Safe** |
| `output_guard.py:210` | Issue count and issue types | **Safe** |
| `approval.py:106-108` | `operation`, `id`, `requested_by`, sanitized params | **Safe** (`_sanitize_params` masks password/token/secret/api_key/jwt) |
| `rate_limit_middleware.py:99-104` | Truncated key (8 chars), endpoint_group, count/max | **Safe** (hash truncated) |

### 5.3 Memory Pipeline Audit Log

**File:** `services/agent/memory/store.py`

The audit log table (`audit_log` in TinyDB) stores:

| Field | Content |
|---|---|
| `event_type` | `proposed`, `approved`, `rejected`, `discarded`, `consolidated`, `expired`, `phi_rejected` |
| `run_id` | Unique execution ID |
| `proposal_summary` | **First 60 chars only** (safe by design) |
| `classification` | How user intent was classified |
| `detail` | Additional detail — **NUNCA incluye PHI, texto completo ni matches** (line 52 comment) |

### 5.4 PHI in Logs — Assessment

| Pattern | Position | Verdict |
|---|---|---|
| `guardrail_middleware.py:37` logs `text=%.100s` | First 100 chars of blocked input | **⚠️ Could contain PHI** if user typed patient data. However, this only fires when the input was already BLOCKED as PHI/jailbreak, and the truncation at 100 chars limits exposure. Still — technically PHI could appear in logs. |
| `rate_limit_middleware.py` logs truncated hash | Safe — SHA-256 truncated to 16 hex chars, preimage attack infeasible | ✅ |
| `graph.py persist_trace()` | Allowlisted metadata only, never raw question/answer | ✅ |
| `memory/store.py` audit log | Summary truncated to 60 chars, explicit PHI exclusion | ✅ |
| `rfp.py` log lines | `ticket_id`, `pdf_path`, `len(content)` — no PHI | ✅ |
| `mcp/tools.py` log lines | Tool name, success/failure — no PHI | ✅ |

### 5.5 Logging Gaps

| # | Finding | Severity |
|---|---|---|
| **GAP-17** | `guardrail_middleware.py:37` logs first 100 chars of blocked input — this COULD contain PHI if a user typed PHI that got blocked by the guardrail. While this is an edge case (input is already being rejected), it's a PHI-in-logs risk. | **Medium** |
| **GAP-18** | No centralized audit log for approval actions in MCP — approval logging relies entirely on Python's `logger.info()`. If log levels change or logs are rotated, audit trail is lost. No separate audit table for MCP operations. | **Medium** |
| **GAP-19** | Agent graph trace files (`services/agent/traces/*.json`) are written to local disk with no encryption, no retention policy, and no access control beyond filesystem permissions. The `docs/security/traces-containment-strategy.md` addresses this but actual implementation of encryption/retention/access control is not done. | **Medium** |

---

## Summary of All Findings

### Critical/High Severity

| # | Finding | File(s) | Recommendation |
|---|---|---|---|
| **GAP-16** | RFP `/approve` trusts user-supplied `approver_name`/`approver_email` without verifying against JWT identity | `routes/rfp.py:462-463, 578` | Verify that `approver_name` matches the authenticated user's name from the JWT |
| **GAP-1** | WebSocket `interrupt_requested` bypasses input guardrails AND rate limiting | `routes/chat_ws.py:331-348` | Add `classify_input_scope(new_input)` and `check_endpoint_rate_limit()` to interrupt path |

### Medium Severity

| # | Finding | File(s) | Recommendation |
|---|---|---|---|
| **GAP-5** | TinyDB lack of atomicity for rate limit counters (race condition under concurrency) | `rate_limit_middleware.py:122-135` | Use Redis INCR with TTL, or PostgreSQL atomic UPDATE |
| **GAP-8** | MCP approval store is in-memory only; no persistence | `mcps/approval.py:41` | Add TinyDB/Redis persistence for approval records |
| **GAP-9** | No real notification mechanism for pending approvals | `mcps/approval.py:64-67` | Implement webhook/email/UI notification |
| **GAP-12** | No authentication on who can approve MCP operations | `mcps/approval.py:138-140` | Add JWT-based identity verification in approval endpoint |
| **GAP-17** | Guardrail middleware logs first 100 chars of blocked input — potential PHI leak | `guardrail_middleware.py:37` | Mask or truncate more aggressively, or log only classification+reason |
| **GAP-18** | MCP approval audit relies solely on Python logger; no dedicated audit table | `mcps/approval.py` | Add dedicated audit store for approval events |
| **GAP-19** | Agent trace files on disk with no encryption/access control | `services/agent/traces/` | Implement encryption, retention policy, and access control per `traces-containment-strategy.md` |

### Low Severity / Informational

| # | Finding | File(s) |
|---|---|---|
| **GAP-2** | RFP `/approve` endpoint not rate-limited | `routes/rfp.py:488` |
| **GAP-3** | RFP SSE `/events` not rate-limited | `routes/rfp.py:654` |
| **GAP-4** | RAG `/setup` and `/health` not rate-limited | `routes/rag.py:131, 150` |
| **GAP-6** | Legacy and new rate limiters share same TinyDB table | `database.py:60`, `rate_limiter.py`, `rate_limit_middleware.py` |
| **GAP-7** | No Redis/PostgreSQL rate limiting for production | `rate_limit_middleware.py` |
| **GAP-10** | `MCP_SKIP_APPROVAL` bypass via env var | `mcps/approval.py:56` |
| **GAP-11** | No timeout/expiry for pending approvals | `mcps/approval.py` |
| **GAP-13** | Adequate but granular per-event-type size limits could be tighter | `chat_ws.py:276` |
| **GAP-14** | Chat sessions entirely in-memory | `manager.py` |
| **GAP-15** | No WebSocket Origin/CSRF check | `chat_ws.py` |

---

## Test Coverage Summary

| Test File | Tests | What's Covered | What's Missing |
|---|---|---|---|
| `tests/security/test_phase2_guards.py` | 50 tests | Input guardrails, output guardrails, rate limiting, MCP approval, fail-closed, PHI detection, endpoint integration verification | No concurrent rate limit tests, no interrupt bypass tests, no approver authentication tests |
| `tests/security/test_prompt_injection.py` | ~100 tests | Direct jailbreak variants, RAG injection, MCP injection, conversation injection, gradual extraction, WebSocket injection, system prompt extraction | Documents the `interrupt_requested` GAP but has no regression test to prevent it from being "fixed" |
| `tests/pipelines/test_chat_websocket.py` | ~30 tests | Wire format, pub/sub, session manager, JWT auth, interrupt behavior | No tests for output guardrail integration in WebSocket path, no concurrent session tests |
| `services/api/tests/test_auth_forgot_password.py` | 2 rate limit tests | Legacy password-reset rate limiter only | — |
