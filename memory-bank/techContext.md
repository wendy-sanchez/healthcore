# Tech Context

## Stack técnologico

### Raíz del repositorio
- TypeScript 5.x
- Configuración estricta en tsconfig.json (strict, noImplicitAny, noUnusedLocals, noUnusedParameters).
- Script de validación: npm run typecheck.

### Notificaciones SSE en Tiempo Real (2026-11-27 → Dic 2026)
- **Backend**: SSE raw sobre FastAPI `StreamingResponse(text/event-stream)` — sin dependencias externas (no `sse-starlette`). Formato `event:`/`data:`/`id:` con `\n\n` delimitador.
- **SSEManager**: `services/api/sse/manager.py` — Singleton con `asyncio.Queue` por suscriptor, buffer circular `deque(maxlen=50)`, `asyncio.Lock` para lista de suscriptores, keep-alive cada 30s con `asyncio.wait_for`. `subscribe()` acepta `request` opcional para `await request.is_disconnected()`.
- **Endpoint SSE**: `GET /rfp/events` — `StreamingResponse(async _sse_event_stream())`, JWT via `Depends(get_current_user)`, soporta `Last-Event-ID` header para replay.
- **KPI Alert endpoint**: `POST /rfp/kpi-alert` — acepta `KpiAlertPayload` (location_id, kpi_type, kpi_value, threshold, etc.) y publica vía SSEManager.
- **Frontend SSE Client**: `uis/backoffice/lib/sseClient.ts` — `fetch()` + `ReadableStream<Uint8Array>` (no `EventSource` por headers JWT). `TextDecoder` para UTF-8. Backoff exponencial (1s→2s→...→30s). `Set<eventId>` para dedup. Callbacks: `onEvent`, `onReconnected`, `onStatusChange`.
- **Dashboard SSE**: `uis/backoffice/app/rfp/page.tsx` — `useEffect()` con `SSEClient`, reemplaza polling `setInterval`. Banners de notificación con indicador de conexión (verde/rojo).
- **Tests**: `tests/pipelines/test_sse_events.py` — 20 tests (SSEManager 7, wire format 3, endpoint 4, singleton 2, contrato SSE 4). Se ejecutan con `uv run python -m pytest tests/pipelines/test_sse_events.py`.

#### Correcciones SSE (Dic 2026)

| # | Cambio | Descripción |
|---|--------|-------------|
| 1 | **Status en inglés** | El campo `status` del evento `rfp_ticket_created` cambió de `"analizando"` (español) a `"analyzing"` (inglés) para alinearse con CONTEXT.md §2. Los estados válidos son: `analyzing`, `intake_complete`, `drafting`, `under_evaluation`, `waiting_for_approval`, `done`, `discarded`. |
| 2 | **rfp_id desde documento** | `rfp_id` ya no se genera como `rfp_tkt_{uuid}` a partir del `ticket_id`. Ahora se extrae del campo `rfp_id` en la salida del clasificador (`classification["rfp_id"]`), que proviene del documento RFP real. |
| 3 | **Publicación extraída** | El bloque inline de publicación SSE en `run_rfp_pipeline()` se extrajo a una función independiente `_publish_rfp_created_event()` en `graph.py`, que acepta `ticket_id`, `rfp_id`, `client_name`, `client_country`, `program_type` como parámetros. Esto permite testeo unitario directo con `AsyncMock` sin ejecutar el pipeline completo. |
| 4 | **Tests de contrato** | 4 nuevos tests verifican: (a) status en inglés, (b) rfp_id real del documento, (c) todos los campos requeridos presentes, (d) integración de `_publish_rfp_created_event()`.

### RFP Classifier — rfp_id normalization (Dic 2026)

El clasificador (`data/pipelines/rfp_intake/classifier.py`) incluye una nueva función `_normalize_rfp_id()` que se ejecuta después de la clasificación:

- Si la clave `rfp_id` no existe en el resultado del LLM → se añade con `None`.
- Si el valor no es `str` (ej. número `12345`) → se fuerza a `None`.
- Si el valor es `str` → se valida contra el patrón `^[A-Za-z0-9]+[-_][A-Za-z0-9]+$`.
  - El prefijo `rfp_` (ej. `rfp_0193`) es válido según el BRIEFING.
  - Valores que no cumplan el patrón → se normalizan a `None`.
- La función **no rechaza** el prefijo `rfp_` del documento. El BRIEFING muestra ejemplos como `rfp_0193` que deben ser aceptados.

**Tests**: 4 nuevos tests en `TestRfpClassifier`:
- `test_rfp_id_accepts_rfp_prefix_from_document` — Acepta `rfp_0193`
- `test_rfp_id_none_when_missing` — LLM sin `rfp_id` → `None`
- `test_rfp_id_none_for_non_string_type` — `rfp_id: 12345` (número) → `None`
- `test_rfp_id_does_not_accept_bare_rfp_prefix` — Valida formato correcto

### WebSocket Chat en Tiempo Real — Compliance Assistant (2026-12-01)
- **Backend WebSocket**: FastAPI `@router.websocket("/ws/chat")` en `services/api/routes/chat_ws.py`. JWT via query param `?token=` validado con `jose.decode` + `JWT_SECRET_KEY`/`JWT_ALGORITHM`. Validación extendida: `User.id` comparado como `int`, degradación controlada si DB no disponible.
- **Streaming en dos fases**:
  - **Fase 1** (`streaming_rag.py`): `retrieve()` + `stream_generate_answer()` (OpenAI `stream=True`, timeout 30s, contexto RAG + `memory_facts` de `get_all_facts()`). Emite tokens uno por uno vía pub/sub.
  - **Fase 2** (`agent_graph.ainvoke()`): Ejecuta auto-evaluación, propuestas, guardrails. Pre-carga `answer` y `retrieved_chunks` en el estado. `node_generate_answer()` salta si `existing_answer` presente — no regenera, no sobreescribe el historial.
- **Thread ID**: Se usa `session_id` como `thread_id` de LangGraph para permitir rehidratación del checkpoint al reconectar.
- **ChatSessionManager**: Singleton en `services/agent/chat/manager.py` — orquesta sesiones in-memory con `asyncio.Task` para generación y `asyncio.Event` para cancelación. Métodos: `handle_user_message()`, `handle_interrupt()` (con redirección), `stop_generation_only()` (sin spurious messages), `close_session()`. Helper compartido `_cancel_generation()` para ambas rutas de interrupción.
- **ChatSessionPubSub**: `services/agent/chat/pubsub.py` — `asyncio.Queue` por suscriptor, `asyncio.Lock` para broadcast O(n). Propiedad `subscriber_count` usada para decidir cleanup.
- **Protocolo**: JSON con eventos nombrados (`token_chunk`, `generation_completed`, `generation_interrupted`, `session_snapshot`, `user_message`, `interrupt_requested`, `error`).
- **Auth**: `_verify_token()` — valida firma, expiración, usuario en DB. `raw_sub` convertido a `int` para query. Sin fallback hardcodeado.
- **Cleanup automático**: Al desconectar, si `hub.subscriber_count == 0` → `close_session()` (previene memory leak).
- **Stop sin mensaje espurio**: `stop_generation_only()` reemplaza el anterior hack de `"[continuar]"`.
- **Frontend**: `uis/backoffice/lib/wsClient.ts` — `WSClient` con backoff exponencial 1s→2s→...→30s. `useWsChat` React hook. Página en `uis/backoffice/app/compliance/page.tsx`.
- **Tests**: `tests/pipelines/test_chat_websocket.py` — 51 tests (35 originales + 16 Round 3). Suite completa: 146 tests, 0 fallos.
- **Archivos de streaming**: `services/agent/chat/streaming_rag.py` (creado), `services/agent/chat/manager.py` (modificado), `services/api/routes/chat_ws.py` (modificado), `services/agent/graph.py` (modificado).
- **6 bugs corregidos**: type mismatch auth (🔴), answer overwrite (🔴), spurious message en stop (🟡), memory leak (🟡), `memory_facts` vacío (🟢), LLM timeout ausente (🟢).
- **Límite conocido**: Sesiones in-memory (se pierden al reiniciar el servidor).

#### Round 3 — Streaming RAG, BucketBlocker y Cancelación (Diciembre 2026)

**5 correcciones en `streaming_rag.py`** para robustez ante cancelación y cierre controlado del bucket. **146 tests pasan** (35 WS + 26 RAG + 16 SSE + 16 RFP + 16 nuevos + 41 Part 3).

**Arquitectura de cancelación**:
- Dos niveles: `asyncio.Event` (público) → watcher task (`_watch_cancel`) → `threading.Event` para el hilo.
- Watcher también cierra `response` del proveedor para desbloquear al hilo si está bloqueado en lectura.
- `CancelledError` handler ahora cierra response (`_close_response`) antes de limpiar executor y bucket.

**_BucketBlocker** (`_BucketBlocker`):
- Cola `queue.Queue` thread-safe con señalización vía `loop.call_soon_threadsafe` + `asyncio.Event`.
- Patrón `double-check` en `async_get()`: limpia notifier al inicio → get_nowait() → si vacío, reconfirma → solo entonces `wait()`.
- `put()` y `put_sentinel()`: verifican `_closed` al inicio y en bucles con timeout (0.1s) haciendo polling de `_closed_event` en lugar de bloqueo infinito. Si el bucket está cerrado, retornan silenciosamente.
- `close()`: setea `_closed` y `_closed_event`, despierta al consumidor, vacía elementos pendientes.

**_run_sync_stream** (se ejecuta en `run_in_executor`):
- Verifica `cancel_signal.is_set()` antes de `create()`, inmediatamente después de `create()`, y en cada iteración del stream.
- Si se cancela tras `create()`, el response se cierra en `finally` sin iterarlo.
- El `finally` cierra response ANTES de `put_sentinel()`.
- `_close_response()`: idempotente, segura para múltiples llamadas.

**Tests nuevos** (16 en 5 clases):
- `TestBucketBlockerPostClose` (4): put/put_sentinel post-close, producer unblocked on close full queue.
- `TestCancelDuringCreate` (3): cancel before/during create, no hanging threads.
- `TestCancelledErrorClosesResponse` (3): CancelledError closes response, concurrent close safe, no response no failure.
- `TestNoOrphanResources` (2): no hanging threads, no leaked asyncio tasks.
- `TestDeterministicBucketBlocker` (4): put/put_sentinel with _closed, double close, close notifies consumer.

### OWASP Top 10 Security Audit & Server Hardening — Revisión Extendida (2026-12-01)
- **Stack**: iptables, OpenSSH, FastAPI, python-jose, Docker, OWASP methodology.
- **Python 3.14**, gestionado con `uv` (pyproject.toml raíz, `.venv` raíz).
- **Herramientas de seguridad**: `python-jose` (JWT decode/encode), `passlib` + `bcrypt` (password hashing), `iptables` (firewall), `openssh-server` (SSH hardening).
- **Dependencias de tests**: `pytest>=9.2.0` (existente), sin nuevas dependencias requeridas — los tests de seguridad usan `subprocess`, `os.stat`, `glob`, y `socket`.
- **Comando de tests de seguridad**: `uv run python -m pytest tests/security/ -v` (24 tests, 1 skip condicional).
- **Comando de suite completa**: `uv run python -m pytest . -v --tb=short 2>&1 | tail -20` (492 tests).
- **Documento de auditoría**: `secure-ai-applications.md` en raíz (800+ líneas) — reporte OWASP Top 10 completo con correcciones 4.1-4.20.
- **Documento de hardening**: `docs/security/server-hardening.md` (150+ líneas) — guía de endurecimiento reproducible.
- **Tests de seguridad** (7 archivos + conftest en `tests/security/`):
  - `conftest.py` — sys.path para importar app FastAPI desde raíz
  - `test_agent_auth.py` — 8 tests con TestClient, seed de usuarios en TinyDB, verifica `require_role` (401 sin token, 403 user, admin pasa auth)
  - `test_cors.py` — 4 tests con TestClient (random origin rechazado, localhost:3000 permitido, healthcore.app permitido, OPTIONS preflight rechazado)
  - `test_env_permissions.py` — 4 tests (permisos .env 600, project root 750)
  - `test_jwt_no_fallback.py` — 3 tests (sin secret hardcodeado, lee de env, require_role existe)
  - `test_redis_config.py` — 3 tests (requirepass configurado, REDIS_PASSWORD propagado, ports: !reset [])
  - `test_redis_not_exposed.py` — 3 tests (sin listening global, sin docker-proxy, firewall condicional con skip)
- **Firewall iptables**: INPUT chain con política DROP por defecto. SSH (2222) permitido desde internet con rate limiting (6 conexiones/60s). Docker (172.17.0.0/16, 172.18.0.0/16) y localhost permitidos a puertos 8000/8010. Reglas persistentes en `/etc/iptables.rules`.
- **SSH hardening**: `PermitRootLogin no` en `/etc/ssh/sshd_config`. Puerto 2222 (no 22). Usuario dedicado `healthcore-ops` (uid=999).
- **Arquitectura de seguridad**: 4 capas deterministas — (1) firewall iptables (red), (2) JWT + `require_role`/`get_current_user` con whitelist CORS (aplicación), (3) AuthGuard con role-based routes (frontend), (4) guardrails de contenido en agente (aplicación).
- **`require_role(*roles)`**: Factory de dependencia FastAPI en `services/api/security.py`. Encadena `get_current_user` + verifica `current_user.role not in roles`. Usado en `services/agent/routes.py`. Lanza 403 FORBIDDEN si el rol no está en la lista.
- **`get_current_user`**: Dependencia estándar para endpoints que solo requieren JWT válido. Usada en RFP (6 endpoints), Knowledge (1), RAG (3), Tasks (1).
- **Incidents API auth**: Módulo ligero `services/incidents-api/auth.py` con `get_current_user_id()` — valida JWT (firma, expiración, `sub`) sin cargar usuario de DB. Usado en 9 endpoints de incidents.
- **Frontend role guards**: `AuthGuard.tsx` (backoffice) — `ADMIN_ROUTES = ["/incidents-manager"]`, `STAFF_ROUTES = ["/rfp", "/telemetry", "/compliance", "/incidents", "/reporting", "/suppliers", "/knowledge", "/inventory"]`. Redirección a `/?error=role_required_*`.
- **Redis authentication**: `docker-compose.yml` — `--requirepass "$$REDIS_PASSWORD"` condicional en comando de Redis. `REDIS_PASSWORD` propagado a backend, incidents-backend, celery-worker, flower. `services/celery_app.py` — auto-inyección de `:password@` en `REDIS_URL`.

### Fase 2 — Seguridad NIST: Guardrails HTTP, Rate Limiting, MCP Approval (2026-12-07)
- **Stack**: FastAPI, TinyDB 4.9.0, threading, asyncio SSE, pytest 9.2.0.
- **Nuevos módulos de seguridad**:
  - `services/api/guardrail_middleware.py` — Middleware unificado de guardrails para endpoints HTTP. Contiene `apply_input_guardrails()`, `apply_output_guardrails()`, `build_guardrail_error_response()`, y `validate_upload_filename()`. Reutiliza `_is_jailbreak()`, `_has_phi()`, `_is_gradual_extraction()` de `content_guard.py` con normalización underscores→espacios.
  - `services/api/rate_limit_middleware.py` — Rate limiting basado en TinyDB con configuración por endpoint (`_RATE_LIMIT_CONFIG`). Thread-safe via `threading.Lock()`. Default-deny para endpoints no configurados. Fail-closed si DB no disponible. Validación de config: `_validate_config_value()` rechaza cero/negativos. Empty user ID → denegado. Cleanup automático de entradas expiradas.
  - `mcps/approval.py` — Sistema de aprobación humana para MCP write tools. Triple funcionalidad: (1) Persistencia TinyDB (`mcp_approvals` table con upsert), (2) Notificaciones SSE (5 eventos: requested/granted/rejected/expired/executed via SSEManager), (3) Expiración (TTL configurable via `APPROVAL_EXPIRATION_SECONDS`, default 3600s). Thread-safe con `threading.Lock()`. Skip flag via `MCP_SKIP_APPROVAL` env var evaluada en tiempo de llamada.
- **PYTHONPATH para tests**: Los módulos que importan `database` desde `services/api/` requieren `PYTHONPATH=services/api:$PYTHONPATH` para ejecutarse.
- **Base de datos TinyDB**: `services/api/database.py` — `get_db()` retorna instancia de TinyDB. Tabla única para suppliers. Para rate limiting y MCP approvals se usan tablas separadas dentro del mismo archivo `db.json`.
- **Comandos de tests de seguridad Fase 2**:
  - `PYTHONPATH=services/api:$PYTHONPATH uv run python -m pytest tests/security/test_phase2_guards.py -v` (76 tests)
  - `PYTHONPATH=services/api:$PYTHONPATH uv run python -m pytest tests/security/ -v` (189 tests phase2 + prompt injection)
  - `PYTHONPATH=services/api:$PYTHONPATH uv run python -m pytest tests/security/test_phase2_guards.py::TestClassName -v` (tests por clase)
- **Documentos de seguridad**: `nist-security-practices.md` (~1126 líneas) — Informe NIST AI RMF completo con 12 secciones, apéndices A-D, 5 gaps documentados en §6.2.1, 3 bugs corregidos, 189 tests de seguridad + 810/818 totales documentados.
- **Arquitectura de seguridad ampliada** (5 capas): (1) firewall iptables (red), (2) JWT + `require_role`/`get_current_user` + CORS whitelist (aplicación), (3) AuthGuard role-based routes (frontend), (4) guardrails de contenido + validación filename + rate limiting (middleware), (5) MCP human approval con persistencia/notificaciones/expiración (operaciones de escritura).
- **Guardrail middleware**: `apply_input_guardrails()` clasifica en 7 categorías (JAILBREAK → PHI → PERSONAL_TASK → GRADUAL_EXTRACTION → SMALL_TALK → DOMAIN → OUT_OF_DOMAIN). `validate_upload_filename()` para nombres de archivo con extension allowlist y normalización de underscores para pattern matching. `apply_output_guardrails()` valida formato, leaked instructions y sensitive data. `build_guardrail_error_response()` genera respuesta de error estandarizada.
- **CORS**: Ambos servicios (API principal puerto 8000 e Incidents API puerto 8010) usan lista blanca explícita: `localhost:3000`, `localhost:3001`, `localhost:8000`, `healthcore.app`. Sin `allow_origins=["*"]`.
- **23 vulnerabilidades corregidas**: CORS, JWT, .env, Redis, SSH, firewall, frontend, agent endpoints, RFP, Knowledge, RAG, Incidents API, Tasks, Flower, frontend roles.
- **Variables de entorno clave**: `JWT_SECRET_KEY` (requerida, sin default), `ENABLE_DOCS` (opcional, controla /docs y /redoc), `REDIS_PASSWORD` (opcional, activa auth en Redis).

### Notificaciones SSE en Tiempo Real (2026-11-27)
- **Backend**: SSE raw sobre FastAPI `StreamingResponse(text/event-stream)` — sin dependencias externas (no `sse-starlette`). Formato `event:`/`data:`/`id:` con `\n\n` delimitador.
- **SSEManager**: `services/api/sse/manager.py` — Singleton con `asyncio.Queue` por suscriptor, buffer circular `deque(maxlen=50)`, `asyncio.Lock` para lista de suscriptores, keep-alive cada 30s con `asyncio.wait_for`. `subscribe()` acepta `request` opcional para `await request.is_disconnected()`.
- **Endpoint SSE**: `GET /rfp/events` — `StreamingResponse(async _sse_event_stream())`, JWT via `Depends(get_current_user)`, soporta `Last-Event-ID` header para replay.
- **KPI Alert endpoint**: `POST /rfp/kpi-alert` — acepta `KpiAlertPayload` (location_id, kpi_type, kpi_value, threshold, etc.) y publica vía SSEManager.
- **Frontend SSE Client**: `uis/backoffice/lib/sseClient.ts` — `fetch()` + `ReadableStream<Uint8Array>` (no `EventSource` por headers JWT). `TextDecoder` para UTF-8. Backoff exponencial (1s→2s→...→30s). `Set<eventId>` para dedup. Callbacks: `onEvent`, `onReconnected`, `onStatusChange`.
- **Dashboard SSE**: `uis/backoffice/app/rfp/page.tsx` — `useEffect()` con `SSEClient`, reemplaza polling `setInterval`. Banners de notificación con indicador de conexión (verde/rojo).
- **Tests**: `tests/pipelines/test_sse_events.py` — 20 tests (SSEManager 7, wire format 3, endpoint 4, singleton 2, contrato SSE 4). Se ejecutan con `uv run python -m pytest tests/pipelines/test_sse_events.py`.

#### Correcciones SSE (Dic 2026)

| # | Cambio | Descripción |
|---|--------|-------------|
| 1 | **Status en inglés** | El campo `status` del evento `rfp_ticket_created` cambió de `"analizando"` (español) a `"analyzing"` (inglés) para alinearse con CONTEXT.md §2. Los estados válidos son: `analyzing`, `intake_complete`, `drafting`, `under_evaluation`, `waiting_for_approval`, `done`, `discarded`. |
| 2 | **rfp_id desde documento** | `rfp_id` ya no se genera como `rfp_tkt_{uuid}` a partir del `ticket_id`. Ahora se extrae del campo `rfp_id` en la salida del clasificador (`classification["rfp_id"]`), que proviene del documento RFP real. |
| 3 | **Publicación extraída** | El bloque inline de publicación SSE en `run_rfp_pipeline()` se extrajo a una función independiente `_publish_rfp_created_event()` en `graph.py`, que acepta `ticket_id`, `rfp_id`, `client_name`, `client_country`, `program_type` como parámetros. Esto permite testeo unitario directo con `AsyncMock` sin ejecutar el pipeline completo. |
| 4 | **Tests de contrato** | 4 nuevos tests verifican: (a) status en inglés, (b) rfp_id real del documento, (c) todos los campos requeridos presentes, (d) integración de `_publish_rfp_created_event()`. |

### RFP Classifier — rfp_id normalization (Dic 2026)

El clasificador (`data/pipelines/rfp_intake/classifier.py`) incluye una nueva función `_normalize_rfp_id()` que se ejecuta después de la clasificación:

- Si la clave `rfp_id` no existe en el resultado del LLM → se añade con `None`.
- Si el valor no es `str` (ej. número `12345`) → se fuerza a `None`.
- Si el valor es `str` → se valida contra el patrón `^[A-Za-z0-9]+[-_][A-Za-z0-9]+$`.
  - El prefijo `rfp_` (ej. `rfp_0193`) es válido según el BRIEFING.
  - Valores que no cumplan el patrón → se normalizan a `None`.
- La función **no rechaza** el prefijo `rfp_` del documento. El BRIEFING muestra ejemplos como `rfp_0193` que deben ser aceptados.

**Tests**: 4 nuevos tests en `TestRfpClassifier`:
- `test_rfp_id_accepts_rfp_prefix_from_document` — Acepta `rfp_0193`
- `test_rfp_id_none_when_missing` — LLM sin `rfp_id` → `None`
- `test_rfp_id_none_for_non_string_type` — `rfp_id: 12345` (número) → `None`
- `test_rfp_id_does_not_accept_bare_rfp_prefix` — Valida formato correcto

### Sitio estático (hito web)
- HTML semántico (index/application en EN y ES).
- Tailwind CSS via CDN para estilos utilitarios.
- JavaScript vanilla en validation.js para validación del formulario.
- Datos estructurados Schema.org (MedicalOrganization + MedicalClinic) en landing.

### UI Talent Pipeline Tracker (uis/talent-pipeline-tracker)
- Next.js (App Router), React 19, TypeScript.
- Tailwind CSS 4 para estilos.
- ESLint configurado.
- Cliente fetch nativo para integración con API externa (NEXT_PUBLIC_API_URL).
- Autenticación JWT con localStorage.

### API HealthCore — Principal (services/api)
- Python 3.12, gestionado con uv (pyproject.toml en services/api, .venv local).
- **FastAPI + Uvicorn** para servir la API.
- **Pydantic v2** para modelado y validación de datos.
- **TinyDB** como almacenamiento en JSON para usuarios, proveedores y autenticación.
- **SQLModel 0.0.42** (SQLAlchemy 2.0.54) como ORM para inventario en Supabase PostgreSQL.
- **psycopg2-binary 2.9.13** como driver de PostgreSQL.
- **python-jose** para JWT (emisión y validación de tokens).
- **passlib + bcrypt** para hash de contraseñas.
- **Resend API** para envío de emails transaccionales.
- **requests** para llamadas HTTP externas (Resend).
- **dotenv** para configuración de variables de entorno.
- **pytest** para tests (9 archivos de test en services/api/tests/).
- **Cobertura**: `.coverage` en services/incidents-api.
- Scripts: `uv run seed` (carga inicial), `uv run uvicorn main:app --port 8000 --reload`.
- Ruta de TinyDB de proveedores: data/process/suppliers_db.json, sobreescribible con HEALTHCARE_DB_PATH.
- Ruta de TinyDB de usuarios/auth: services/api/db.json (creado automáticamente).
- Variables de entorno requeridas: JWT_SECRET_KEY, y opcionalmente RESEND_API_KEY, SUPABASE_URL, SUPABASE_KEY, HEALTHCORE_DB_PATH, RATE_LIMIT_MAX_REQUESTS, ACCESS_TOKEN_EXPIRE_MINUTES, etc.

### Agente de Soporte LangGraph — Part 2: External Tools (services/agent)
- **Python 3.14**, gestionado con `uv` (pyproject.toml raíz, `.venv` raíz).
- **Dependencias**: `langgraph>=1.2.22`, `langgraph-checkpoint>=4.3.2`, `httpx>=0.28.1`.
- **Comando de tests**: `uv run python -m pytest tests/pipelines/test_agent_graph.py -v` (32 tests).
- **Tests completos**: `uv run python -m pytest tests/pipelines/ -v` (120+ tests en total).
- **Estructura**:
  - `services/agent/graph.py` — núcleo del grafo (AgentState, 10 nodos, 7 routers condicionales, compilación, tracing)
  - `services/agent/tools/__init__.py` — helper `_get_service_url()`
  - `services/agent/tools/incidents.py` — tool de incidentes (2 funciones, timeout 5s, sin auth)
  - `services/agent/tools/inventory.py` — tool de inventario (2 funciones, timeout 5s, JWT Bearer)
  - `services/agent/routes.py` — FastAPI router (POST /agent/query, GET /agent/trace/{id}, GET /agent/traces)
  - `services/agent/traces/` — directorio de trazas persistidas en JSON
  - `tests/pipelines/test_agent_graph.py` — 32 evals en 9 clases
  - `agente-soporte-langgraph.md` — documentación completa con Parte 1 + Parte 2
- **Modelo de estado**: `AgentState` (TypedDict) con 10 campos: 7 originales + `routing_decision`, `tool_results`, `tool_errors`. Reducers acumulables via `Annotated[list, _accumulate_list]`.
- **Clasificación**: `node_classify_query` — routing por patrones regex (5 decisiones). Sin LLM.
- **Tools**: consultan servicios reales via httpx. Incidentes: puerto 8010, sin auth. Inventario: puerto 8000, JWT Bearer desde `AGENT_JWT_TOKEN`.
- **Checkpointer**: `MemorySaver` de `langgraph.checkpoint.memory`.
- **Funciones RAG reutilizadas**: `retrieve` y `generate_answer` importadas de `data.pipelines.rag` (same-functions, no rewrite).
- **Branch activo**: `feature/langgraph-external-tools`.
- **Integración**: El router se monta en `services/api/main.py` vía `app.include_router(agent_router)`.

### Evaluación técnica del modelo de pronóstico (raíz del repo)
- **Python 3.14**, gestionado con `uv` (pyproject.toml raíz, `.venv` raíz). Prohibido `pip install` / `pipenv`.
- **Dependencias**: `pandas>=3.1.0`, `scikit-learn>=1.9.1`, `xgboost>=3.4.1`, `matplotlib>=3.11.2`, `pytest>=9.2.0`.
- **Comando de tests**: `uv run python -m pytest tests/pipelines/ -v` (64 tests en 3 archivos).
- **Script de evaluación**: `uv run python scripts/run_model_evaluation.py`.
- **TimeSeriesSplit**: de scikit-learn, `n_splits=5`, `test_size=12` (12 meses de validación por fold). Ventana expansiva (no train_size fijo).
- **XGBoost params**: `max_depth=4`, `learning_rate=0.03`, `gamma=0.5`, `reg_alpha=0.5`, `reg_lambda=2.0`, `random_state=42`.
- **Features** (12): `rev_lag_1`, `rev_lag_2`, `rev_lag_12`, `rev_ma_3`, `rev_min_12`, `rev_max_12`, `rev_std_12`, `month_num`, `season`, `trend_index`, `visits_count`, `avg_revenue_per_visit_usd`.
- **Escalado**: `StandardScaler` sobre `["visits_count", "avg_revenue_per_visit_usd"]`, ajustado por fold en CV.
- **Warm-up**: 12 filas descartadas al inicio porque sus lags apuntan a meses previos al arranque de la serie.
- **Datos**: `data/raw/healthcore_sales.csv` (10 años, 120 filas mensuales, determinista con `random_state=42`).
- **Métricas reportadas**: RMSE (principal), MAE (complementaria), más MSE (% ingreso medio), MAPE, Gini predictivo, K² (R²).
- **Branch activo**: `feature/regression-model-eval`.

### API de Incidencias (services/incidents-api)
- FastAPI independiente, puerto 8010.
- TinyDB como almacenamiento.
- pytest con tests funcionales (conftest.py, helpers.py, test_incidents.py).
- Análisis de CSV: `incidents_analysis.py` en services/api/.

### UI Backoffice (uis/backoffice)
- **Next.js 16** (App Router), **React 19**, **Tailwind CSS 4**.
- **TypeScript** estricto.
- ESLint configurado (eslint.config.mjs).
- Route handlers en `app/api/**` que actúan de proxy hacia FastAPI (SUPPLIERS_API_URL, por defecto http://127.0.0.1:8000). Útiles para auth (login, me, forgot-password, change-password, reset-password), profiles (me), users y suppliers.
- Rewrites en `next.config.ts`:
  - `/api/inventory/*` → `http://127.0.0.1:8000/inventory/*` (inventario, puerto 8000)
  - `/api/incidents/*` → `http://127.0.0.1:8010/api/incidents/*` (incidencias, puerto 8010)
- **Auth**: React Context (AuthProvider) + AuthGuard + localStorage (clave `healthcore_token`).
- **Capas de cliente HTTP**:
  - `lib/inventoryApi.ts` — cliente centralizado de inventario (con ApiError, extractErrorMessage, helpers de stock)
  - `lib/suppliersApi.ts` + `lib/suppliersProxy.ts` + `lib/suppliersServer.ts` — tres capas para proveedores
  - `lib/auth.ts` — utilidades de token (getToken, setToken, removeToken)
  - `lib/authHttpClient.ts` — cliente HTTP genérico con Bearer token y manejo 401
  - `lib/AuthContext.tsx` — React Context de autenticación
  - `lib/authProxy.ts` — proxy server-side de auth para route handlers
- **Componentes**: AuthGuard, BackofficeHeader (con links de inventario), SuppliersDirectoryClient, y 5 componentes de incidencias (IncidentListPanel, IncidentRegisterForm, IncidentSummaryPanel, IncidentsAnalyzerClient, IncidentsManagerClient).
- **Páginas protegidas**: /suppliers, /inventory/* (4), /incidents/* (5), /incidents-manager, /account/profile, /account/change-password.
- **Páginas públicas**: /login, /register, /forgot-password, /reset-password.

### UI Website público (uis/website)
- Next.js (App Router), React, TypeScript.
- Tailwind CSS 4.
- ESLint configurado.
- Sin autenticación — sitio público corporativo de HealthCore.
- Carga inicial en Server Component; refetch client-side solo desde event handlers.

### Telemetría — Servidor Standalone (services/telemetry)
- **`server_standalone.py`**: FastAPI independiente (puerto 8000) que evita SQLModel 0.0.42 (incompatible con Python 3.14 — `TypeError: issubclass()` en `models.py` L315).
- **`analysis.py`**: Pipeline de análisis con **pandas** + `read_sql()` sobre **Supabase PostgreSQL**. 5 funciones métricas: `events_per_day()`, `error_rate_by_type()`, `latency_percentiles_by_route()`, `event_type_distribution()`, `auth_failure_rate_by_day()`. Orquestadas por `run_all()` → `GET /telemetry/report`.
- **`auth_standalone.py`**: Módulo de autenticación autónomo (passlib bcrypt + python-jose JWT + TinyDB). No depende de `services/api/models.py`.
- **`seed_auth_users.py`**: Script autónomo para crear usuarios en TinyDB (admin@healthcore.com, test@healthcore.com). Las contraseñas se obtienen de variables de entorno (`SEED_ADMIN_PASSWORD`, `SEED_TEST_PASSWORD`) o se generan criptográficamente con `secrets.token_urlsafe()`. Sin contraseñas hardcodeadas.
- **Dependencias**: FastAPI, uvicorn, pandas, python-jose, passlib, bcrypt, TinyDB, supabase (opcional).
- **Caché**: diccionario en memoria con `time.monotonic()` + TTL 60s para el reporte.
- **Auth endpoints**: `POST /auth/login` (JWT), `GET /auth/me` (perfil+rol).
- **Variables de entorno**: `JWT_SECRET_KEY` (desde `services/api/.env`).

### Telemetría — Dashboard (uis/backoffice)
- **Página**: `app/telemetry/page.tsx` — 5 paneles visuales protegidos por AuthGuard.
- **Proxy**: rewrite en `next.config.ts`: `/api/telemetry/report` → `http://localhost:8000/telemetry/report`.
- **Navegación**: enlace "Telemetry" en BackofficeHeader.

### Telemetría — Documentación y esquemas
- **`docs/telemetry/event-schemas.json`**: Catálogo de 41 eventos (5 obligatorios, 36 oportunidades).
- **`docs/telemetry/telemetry-plan.md`**: Plan de telemetría completo con fases 1-5, arquitectura, decisiones técnicas.

### Proceso de segundo plano — Script nocturno de telemetría (independiente de la API)
- **Entorno de tests**: `.venv-nightly/` (raíz, gitignoreado): sqlalchemy 2.1.6, pandas 3.1.0, pytest 9.1.1, python-dotenv. Python 3.14. **Driver Postgres añadido**: `psycopg` 3.3.6 (+`psycopg2-binary` 2.9.13) para conexión a Supabase (el esquema `postgresql://` de SQLAlchemy 2.x requiere psycopg v3).
- **`.env` (raíz)**: `DATABASE_URL` de Supabase (`postgresql://...pooler.supabase.com:6543`). Ni `job_runner.py` ni el CLI cargan `.env` automáticamente — leen con `os.getenv()`. Para pruebas manuales hay que `load_dotenv()` o exportar la var.
- **Supabase verificado (2026-10-22, solo lectura)**: Postgres 17.6 OK; `telemetry_events` = **31 filas** (2026-10-04 al 2026-10-11; pico 2026-10-10=12). `job_runs`/`schema_migrations` **aún NO existen** (el job los auto-crearía con `ensure_schema`). Para un futuro humo completo: `--target-date 2026-10-10`.
- **Supabase — humo completo ejecutado (2026-10-22)**: corrida real con `--skip-pipeline --target-date 2026-10-10` → OUTCOME `completed`, 12 filas exportadas a `data/raw/telemetry_2026-10-10.csv`, fila en `job_runs` en `completed` con `exported_rows=12`. Idempotencia: 2ª corrida → `noop_export`. Se verificó la rama **Postgres** por primera vez contra Postgres real (BIGSERIAL, `now()`, UNIQUE(job_name,target_date), CHECK status). **Hallazgo**: `_ensure_schema_postgres` NO inserta versiones en `schema_migrations` (count 0), a diferencia de `_ensure_schema_sqlite`. DDL Postgres hardcodeado, sin versionar por fila en esa rama.
- **`services/job_runner.py`** (CONTROL DE ESTADO): estados `pending → processing → completed | failed` + reintento `failed → pending`. El lock ES el estado `processing` (UPDATE atómico `WHERE status='pending'`). Helpers: `has_processing_lock`, `has_completed_for_date`, `mark_processing`, `reset_failed_to_pending`, `mark_completed`, `mark_failed`, `log_result`. Logger estable `healthcore.nightly`.
- **`services/nightly/nightly_service.py`**: orquestación `run_nightly()` (export CSV → subprocess pipeline → registro). `_DEFAULT_PIPELINE_CMD = "python -m data.pipelines.runner"` (pipeline real del Hito 6).
- **`scripts/nightly_export.py`**: CLI con flags `--skip-pipeline`, `--force`, `--target-date`, `--list`, `--dry-run`. Salida JSON; exit 0 (completed/noop_export/aborted) / 1 (failed).
- **Tabla `job_runs`**: UNIQUE(job_name, target_date), DDL en `data/migrations/0002_job_runs.sql`. Auto-migración `ensure_schema` (versionada en `schema_migrations`, _MIGRATIONS 1-3).
- **Dual dialecto SQL**: SQLite (dev/tests, `CURRENT_TIMESTAMP` / `INTEGER PRIMARY KEY AUTOINCREMENT`) y Postgres/Supabase (prod, `now()` / `BIGSERIAL`) vía `sqlalchemy.text()`.
- **Disparo**: crontab `0 2 * * *` UTC o contenedor scheduler dedicado (recomendado en prod). PROHIBIDO dentro de FastAPI (no APScheduler/@repeat_every/lifespan). `TARGET_DATE=YYYY-MM-DD` (env o `--target-date`) para override.
- **Demo de auditoría**: `scripts/_audit_hito7_demo.py` — reproducible, lanza 2 instancias CLI reales en carrera contra BD SQLite compartida.

## Decisiones de arquitectura tomadas
1. Mantener hito web y hito Next.js coexistiendo en el mismo repo para evaluación incremental.
2. Centralizar tipos de dominio del tracker en types/candidate.ts.
3. Encapsular llamadas API en un módulo único de servicios.
4. Implementar validación de formularios en librerías dedicadas (validation.js y lib/validation.ts).
5. Priorizar funciones puras para lógica de negocio en src/utils.
6. Validar en el borde con Pydantic: las reglas de negocio del CONTEXT (moneda por país, tarifa positiva, enums de estado y categoría) se rechazan con 422 antes de tocar TinyDB.
7. Baja lógica en el directorio de proveedores: DELETE no borra, marca `archived_at`. `status` conserva únicamente los valores del CONTEXT.
### Part 3 — Persistencia

Part 3 usa persistencia en dos capas:

1. **SQLite (checkpointer interno, ticket-scoped)**: Un solo archivo `data/checkpoints/{ticket_id}.db` por ticket. **Sin namespacing por departamento** — todo el `Part3PipelineState` se guarda/carga usando `ticket_id` como única clave. Contiene 3 tablas: `checkpoints` (estado completo), `approval_history` (decisiones humanas), `arbitrage_history` (decisiones de arbitraje). 
   - **Cambio importante**: Originalmente usaba namespacing `rfp-{ticket_id}:{department_id}` para split ticket/departamento, pero esto causaba un bug donde el pipeline guardaba en `ticket_id` y cargaba desde `{ticket_id}:{department_id}`. Corregido a checkpoint unificado ticket-scoped.
2. **PostgreSQL vía `Session(engine)` (persistencia oficial)**: `DepartmentSectionDB.approval_status/approver/approved_at` registran aprobaciones, `TicketDB.status/final_document_path/part3_completed_at` trackean el estado del ticket.

### Flujo de estados del ticket (completo)

```
upload → analizando → clasificado → generando_borrador → en_evaluacion → 
analisis_completo → needs_human_review → arbitrando → esperando_aprobacion →
parcialmente_aprobado → needs_revision → produciendo → terminado
```

### Pipeline de 9 nodos (graph.py)

1. Convert PDF → 2. Extract Metadata → 3. Classify → 4. Orchestrate → 5. Worker Loop → 6. Synthesize → 7. Part 2 (cycle) → 8. Final DB Commit → **9. Part 3 (conflict/arbitrage/approval/synthesis)**

### Nodo 9 en graph.py

El Nodo 9 se ejecuta solo cuando `final_status == "needs_human_review"`:
- Importa `create_part3_pipeline` de `agentic_workflows_part3.graph`
- Crea checkpoint scoped por ticket: `checkpoint_dir = Path('/workspaces/healthcore/data/checkpoints')` + `checkpoint_db_path = str(checkpoint_dir / f'{ticket_id}.db')`
- Ejecuta `run_part3_pipeline()` con el handoff de Part 2
- Transiciona estados: `needs_human_review` → `arbitrando` → `esperando_aprobacion` / `parcialmente_aprobado` → `produciendo` → `terminado`
- Persiste resultados en PostgreSQL (`TicketDB.status`, `final_document_path`, `part3_completed_at`)

### Endpoints FastAPI — Part 3

- `POST /api/rfp/tickets/{ticket_id}/approve` — Registra aprobación/rechazo de departamento (body: `ApproveRequest` con `@field_validator` para `requested_changes`)
- `GET /api/rfp/tickets/{ticket_id}/approvals` — Historial de aprobaciones (desde `DepartmentSectionDB`)
- `GET /api/rfp/tickets/{ticket_id}/pending-approvals` — Payload estructurado de interrupt para UI (`section_summary`, `evaluation_snapshot`, `actions`)

### Módulos de Parte 3

- `agentic_workflows_part3/models_part3.py` — 7 estados lifecycle, 4 enums, 6 modelos Pydantic + `add_trace()` helper. Incluye `executed_nodes: List[str]` y `approval_iteration: int` en `Part3PipelineState` para resume-safety y límite de iteración.
- `agentic_workflows_part3/checkpointer.py` — `Part3SQLiteCheckpointer` con 3 tablas (checkpoints, approval_history, arbitrage_history). Ticket-scoped (sin split por departamento).
- `agentic_workflows_part3/graph_nodes.py` — 5 nodos LangGraph + routing function, 3 fixed arbiters del CONTEXT. Cada nodo mutable tiene guarda de resume (`if "node" in state.executed_nodes: return`).
- `agentic_workflows_part3/graph.py` — `Part3Pipeline` class con `_build_graph()`, `run_part3_pipeline()` (con verificación de iteration limit), `handle_approval_response()` (carga checkpoint sin department_id).
- `agentic_workflows_part3/arbitration.py` — Reglas deterministas, fixed arbiters (nunca LLM consensus). `arbitrate_conflict()` recibe `iteration_count` y `max_iterations`.

### Patrones de Test HTTP (TestClient + Part 3 real)

`TestThreeApprovalsHTTPEndpoint` en `tests/pipelines/test_rfp_part3_integration.py` verifica el endpoint `POST /rfp/tickets/{ticket_id}/approve` sin mockear el pipeline. Usa tres técnicas clave:

1. **SQLite file-based en vez de `:memory:`**: `create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})`. TestClient ejecuta requests en un background thread, y SQLite `:memory:` es per-connection, así que se usa un archivo temporal compartido entre hilos.

2. **Monkeypatch de `datetime.utcnow()`**: El endpoint usa `datetime.utcnow()` (timezone-naive), pero SQLModel en SQLite file-based lanza `ValueError: Datetime values must have timezone information`. Se reemplaza `services.api.routes.rfp.datetime` con un wrapper donde `utcnow()` retorna `datetime.now(timezone.utc)`. No se puede usar `unittest.mock.patch` porque `datetime.utcnow` es un atributo de módulo C inmutable.

3. **Patch de `create_part3_pipeline`**: El endpoint hace `from agentic_workflows_part3.graph import create_part3_pipeline` inline. Se parchea con `unittest.mock.patch('agentic_workflows_part3.graph.create_part3_pipeline', side_effect=...)` para interceptar la creación del pipeline y redirigir el checkpoint a `tmp_path`.

**Setup del test**: 1) crea engine + seed ticket + 3 department sections, 2) ejecuta el pipeline real para crear checkpoint, 3) construye app FastAPI con `get_db` overridden, 4) cada `_approve_department()` aplica ambos parches, envía POST, y restaura.

## Patrones de Persistencia (PostgreSQL via SQLModel)

### Sesión con Context Manager
En la pipeline RFP Parte 2, cada helper de persistencia abre su propia conexión:

```python
from sqlmodel import Session, select

def _persist_example(engine, ticket_id, dept_id):
    with Session(engine) as session:
        stmt = select(DepartmentSectionDB).where(
            DepartmentSectionDB.ticket_id == ticket_id,
            DepartmentSectionDB.department_id == dept_id
        )
        dept_db = session.exec(stmt).first()
        if dept_db:
            dept_db.generation_status = "generando"
            session.add(dept_db)
            session.commit()
```

Cada helper hace `session.commit()` inmediato, asegurando que el cambio sea visible en DB sin depender de la transacción del llamante.

### Mock de Session en Tests (unittest.mock)
Para testear los helpers sin DB real, se usa el patrón de class context manager:

```python
from unittest.mock import MagicMock, patch
import pytest

@pytest.fixture
def mock_session():
    session = MagicMock(name="session")
    session.__enter__.return_value = session  # Context manager
    return session

@pytest.fixture
def session_factory(mock_session):
    session_instance = MagicMock(name="session_instance")
    session_instance.__enter__.return_value = mock_session
    mock_session_cls = MagicMock(return_value=session_instance)
    with patch("data.pipelines.rfp_intake.cycle.Session", mock_session_cls) as p:
        yield p
```

**Puntos clave**:
- `Session` se parchea como clase, su `return_value` es `session_instance`
- `session_instance.__enter__` retorna el mock principal (donde se llama `exec`, `add`, `commit`)
- `mock_session.exec(select(...)).first()` se configura con `return_value` para el objeto DB esperado
- Para múltiples queries, usar `side_effect` o resetear `side_effect = None` antes de asignar `return_value`

### Patrón de 4 Helpers (Parte 2)
Cada helper en `cycle.py` sigue la misma estructura:
1. `with Session(engine) as session:` (abrir conexión)
2. `session.exec(select(...)).first()` (obtener registro)
3. Modificar campos (ej: `dept_db.draft_content = draft`)
4. `session.add(dept_db)` (opcional si se modifica in-place)
5. `session.commit()` (persistir inmediatamente)

Los helpers son: `_persist_generation_started`, `_persist_draft_complete`, `_persist_evaluation_started`, `_persist_evaluation_complete`.

### Dónde se usa
- `data/pipelines/rfp_intake/cycle.py` — 4 helpers con Session(engine)
- `data/pipelines/rfp_intake/graph.py` — Session(engine) para operaciones CRUD en nodos
- `services/api/database.py` — `get_sql_engine()` que crea el engine compartido desde `DATABASE_URL`
8. No cargar datos en useEffect en el backoffice: la carga inicial es server-side y evita la regla react-hooks/set-state-in-effect.
9. **Arquitectura dual de BD**: TinyDB para usuarios/auth/proveedores, Supabase PostgreSQL para inventario. El modelo User NO existe en SQLModel.
10. **Dos APIs separadas**: API principal (puerto 8000) para proveedores, auth, inventario. API de incidencias (puerto 8010) independiente.
11. **Dos estrategias de proxy**: route handlers de Next.js para auth/suppliers (permiten lógica server-side como forwardHeaders), rewrites de next.config.ts para inventario/incidencias (más simples, sin lógica intermedia).
12. **Capa API dedicada para inventario**: inventoryApi.ts centraliza todas las llamadas. Ningún componente de inventario hace fetch directo. Esto contrasta con el patrón anterior donde algunos componentes podían tener fetch inline.
13. **Stock reactivo en frontend**: al seleccionar un producto en el formulario de salida, se dispara fetchProduct() para obtener el stock fresco de la API. No confía solo en el listado inicial.
14. **Dockerización para desarrollo**: contenedores separados por servicio, comunicación por nombre Docker, bind mounts para hot-reload.
15. **Configuración dual de tsconfig**: `tsconfig.json` principal para producción (excluye `__tests__`), `tsconfig.test.json` para Jest (con `types: ["jest", "node"]`).
16. **Init_supabase_schema graceful skip**: `database.py` verifica `if not DATABASE_URL:` antes de llamar a `get_sql_engine()`, permitiendo desarrollo local sin Supabase. La función retorna silenciosamente con un mensaje informativo en logs.
17. **Montaje `src/` dentro del proyecto (Turbopack compatibility)**: Para que Turbopack resuelva imports compartidos, `./src:/workspace/uis/backoffice/src` se monta dentro del directorio del proyecto backoffice. Los imports cambian de `../../../src/...` a `../src/...`. Esto evita el error de Turbopack de no resolver imports fuera del directorio del proyecto.
18. **Desactivación de optimización de imágenes en contenedor**: `next.config.ts` del website usa `images: { unoptimized: true }` para que el navegador cargue imágenes externas (Unsplash) directamente, evitando errores `EAI_AGAIN` por falta de resolución DNS en el contenedor.
19. **Serialización explícita en todos los endpoints backend**: 38/38 endpoints tienen `response_model` declarado. Schemas separados para entrada/salida, listado/detalle, y mensajes genéricos. Ningún endpoint expone contraseñas hasheadas, tokens internos, FK internas (`user_id`) ni campos pesados en listados (`notes`).
20. **Cliente HTTP único del backoffice (`lib/httpClient.ts`)**: Consolida la lógica de fetch + JWT + error handling que antes estaba duplicada en 3 archivos. Exporta `request<T>()`, `jsonRequest()`, `ApiError`, `extractErrorMessage()`, `ValidationIssue`.
21. **Componentes UI reutilizables (`components/ui/`)**: `LoadingSpinner`, `ErrorMessage`, `EmptyState` — abstraen los patrones de estado de carga/error/vacío que antes estaban implementados inline en cada componente.
22. **Optimización de imágenes LCP**: Prop `priority` en Next.js Image para la imagen hero del website, que genera `fetchpriority="high"` + `<link rel="preload">` + elimina `loading="lazy"`.
23. **Telemetría — única función pública `track()`**: Todo evento de telemetría frontend se emite exclusivamente mediante `track(eventType, properties)` del módulo `lib/telemetry.ts`. Componentes, hooks y servicios auxiliares (`TelemetryService.control.ts`) llaman a `track()` — nunca hacen fetch directo ni mantienen colas propias.
24. **Telemetría — canal de control unificado**: `TelemetryService.control.ts` se refactorizó para eliminar su fetch pipeline independiente. `recordTelemetryControl()` valida propiedades y llama a `track()`. Los eventos de diagnóstico (`telemetry_delivery_failed`, `api_retry_exhausted`, `telemetry_event_dropped`) se envían por el mismo canal `/api/telemetry/events` en frontend. El backend sí mantiene `control_queue` separada en `telemetry_delivery.py` para evitar recursión en servidor.
25. **Telemetría — proxy de conectividad**: `telemetryEndpoint.ts` transforma URLs loopback (`localhost`, `127.0.0.1`) en `/api/telemetry/events` para el navegador. El route handler de Next.js reenvía al backend via `TelemetryService.server.ts`. `TELEMETRY_ENDPOINT` tiene prioridad; fallback a `SUPPLIERS_API_URL` en Docker.
26. **Telemetría — stacked decorators en backend**: El router `telemetry.py` registra `/telemetry/events` y `/telemetry/control` mediante `@router.post` apilados en el mismo handler. Ambos retornan `TelemetryReceipt(received=N)`.
27. **Telemetría — backend dual detectado**: En Codespaces pueden existir múltiples procesos FastAPI. Es crítico matar procesos anteriores y reiniciar con `uvicorn main:app --port 8000 --reload` para activar código fresco. Verificar OpenAPI `/docs` confirma que ambas rutas de telemetría están registradas.
28. **Telemetría — servidor standalone para evitar SQLModel crash**: La API principal (`services/api/main.py`) no arranca en Python 3.14 porque SQLModel 0.0.42 causa `TypeError: issubclass() arg 1 must be a class`. La solución no es degradar Python sino crear `services/telemetry/server_standalone.py` que no importa `models.py`. Este servidor coexiste en el mismo puerto 8000 y sirve telemetría + auth.
29. **Telemetría — seed de usuarios autónomo**: `seed_auth_users.py` es un script independiente que escribe en TinyDB sin depender de `models.py` ni de `database.py`. Usa passlib directamente para hashear contraseñas. Esto evita el crash de SQLModel al importar modelos. Los usuarios se escriben en la tabla `users` de `data/process/suppliers_db.json`.
30. **Telemetría — dashboard sin route handler intermedio**: A diferencia de auth/suppliers que usan route handlers Next.js con lógica server-side, el dashboard de telemetría usa un rewrite directo en `next.config.ts`. Esto es más simple y evita bugs como el anterior `base.protocol` (propiedad URL inválida en JavaScript). El rewrite `/api/telemetry/report` → `http://localhost:8000/telemetry/report` resuelve la llamada en servidor sin código intermedio.
31. **Pronóstico de ventas — XGBoost sobre Random Forest**: Con 84 filas efectivas de entrenamiento y estacionalidad trimestral marcada, el boosting regularizado (`max_depth=4`, `learning_rate=0.03`, `gamma=0.5`, L1=0.5, L2=2.0) maneja mejor el sesgo que un bosque de árboles independientes, que necesita más volumen para promediar varianza. Random Forest sigue siendo el candidato natural si el histórico crece y la estacionalidad se diluye; la decisión está argumentada por escrito en `predic-ventas-model-regresion.md` en lugar de asumirse.
32. **Pronóstico de ventas — política anti-fuga de datos**: split estrictamente cronológico 8/2 (sin `shuffle`), features exclusivamente causales (lags y rodantes que miran solo al pasado), `StandardScaler` ajustado únicamente con el conjunto de entrenamiento, warm-up de 12 filas descartado en lugar de imputado, y validación walk-forward que reentrena cada año con datos anteriores a ese año. Cualquier atajo que use el conjunto de prueba para ajustar algo rompe la validez del informe.
33. **Pronóstico de ventas — banda calibrada fuera de muestra**: la incertidumbre no se toma de los residuos de entrenamiento (optimistas por definición en un modelo regularizado) sino del RMS de los RMSE de la validación walk-forward. Se reporta la cobertura empírica de la banda (±1,96σ → 21/24 = 87,5 %) para que el lector sepa cuánto fiarse.
34. **Pronóstico de ventas — tests anti-fuga validados por mutación**: la suite incluye un test que reconstruye `(x−μ_train)/σ_train` y lo compara contra la hipótesis con fuga. Se validó inyectando un `.fit(train + test)` real en `data.py` y comprobando que el test fallaba; sin esa mutación, un test verde no es evidencia.
35. **Pronóstico de ventas — nombres veraces en features y métricas**: `rev_min_12`/`rev_max_12` sustituyen a nombres heredados que describían mal la operación, y el PSI se reporta en dos variantes (nivel y crecimiento ajustado) porque en una serie con crecimiento estructural el PSI de nivel mide la tendencia, no una rotura del modelo.

36. **Pronóstico de ventas — corrección de fuga en rolling features (2026-11-02)**: `rev_ma_3`, `rev_min_12`, `rev_max_12`, `rev_std_12` aplican `shift(1)` antes de `rolling()` para excluir `revenue_usd[t]`. Sin esta corrección constituían fuga de datos.
37. **Pronóstico de ventas — descomposición aditiva**: `decompose_time_series()` en `visualize.py` separa la serie en tendencia (media rodante 12m), estacional (perfil mensual) y residual. Las fuerzas se miden como varianza relativa.
38. **Pronóstico de ventas — comparador antes/después**: `compare_before_after.py` entrena el modelo con y sin la fuga para generar evidencia visual del impacto. La imagen se referencia en la documentación §11.6.
39. **Pronóstico de ventas — tests de causalidad anti-fuga rodantes**: 5 nuevos tests en `TestCausalidadAntiFugaRodantes` que verifican que cada rolling feature NO contenga el target del mes `t`. El test existente `test_min_y_max_coinciden_con_pandas` se actualizó a `test_min_y_max_coinciden_con_pandas_y_shift` para verificar contra `shift(1)+rolling()`.

## Cola de Tareas Asíncronas — Redis + Celery (2026-10-24)

### Arquitectura
```
FastAPI (Productor) → Redis (Broker) → Celery Worker (Consumidor) → TinyDB (DLQ)
                           ↓
                     Flower (Monitor en :5555)
```

### Componentes

| Componente | Rol | Tecnología |
|---|---|---|
| **FastAPI** | **Productor** | Recibe HTTP, crea mensaje ligero, lo deposita en Redis. Responde 202 Accepted con `task_id`. |
| **Redis** | **Broker + Result Backend** | Redis 7-alpine con AOF y política `noeviction`. Mensajes persistentes incluso si el worker se cae. |
| **Celery Worker** | **Consumidor** | Proceso independiente (contenedor Docker separado). `concurrency=4`, `max-tasks-per-child=100`, flag `-E` para eventos. |
| **Flower** | **Monitor** | `mher/flower:2.0` — interfaz web en `http://localhost:5555` para inspeccionar colas, workers y tareas. |
| **TinyDB (DLQ)** | **Dead Letter Queue** | Persistencia JSON en `data/process/task_dlq.json`. Almacena tareas que fallaron tras 3 intentos. |

### Módulo Celery (`services/celery_app.py`)
- **Instancia**: `Celery("healthcore", broker=REDIS_URL, backend=REDIS_URL)` — Redis es broker y result backend.
- **Colas**: `healthcore.default` (por defecto) y `healthcore.dlq` (cola DLQ explícita).
- **Tarea principal**: `analyze_incidents_csv` — recibe `csv_content` (string) y `filename`, llama a `analyze_csv_text()`, devuelve reporte con `source_file`, `report`, `csv_export`, `analyzed_at`, `duration_seconds`.
- **Tarea base**: `HealthCoreTask(Task)` — abstracta con `max_retries=3`, `default_retry_delay=10`, `on_failure` que persiste en TinyDB.
- **Reintentos**: `autoretry_for=(Exception,)`, `max_retries=3`, `retry_backoff=True` (10s, 20s, 40s), `retry_backoff_max=300`, `retry_jitter=True`.
- **Señales**: `task_success`, `task_failure` (traceback 500 chars), `task_retry` (intento actual), `task_revoked`, `on_after_configure` — logging completo del ciclo de vida.
- **Configuración**: `task_serializer=json`, `task_acks_late=True`, `task_reject_on_worker_lost=True`, `task_track_started=True`, `task_soft_time_limit=300`, `task_time_limit=330`, `result_expires=604800`.
- **DLQ**: TinyDB en `data/process/task_dlq.json` con `task_id`, `task_name`, `attempt`, `error`, `exc_type`, `args`, `kwargs`, `timestamp`.

### Endpoints
- `POST /api/incidents/analyze` → 202 Accepted, encola en Celery, header `Location: /tasks/{task_id}`.
- `GET /tasks/{task_id}` → estado (`pending | started | success | failure`), resultado, error, entrada DLQ si falló.

| status | Significado |
|---|---|
| `pending` | Tarea en cola, ningún worker la ha tomado aún |
| `started` | Un worker está procesándola |
| `success` | Tarea completada, `result` disponible |
| `failure` | Tarea falló tras agotar reintentos; en DLQ |

### Servicios Docker
- `redis`: `redis:7-alpine` con `--appendonly yes --maxmemory-policy noeviction`, puerto 6379, vol `redis-data:/data`.
- `flower`: `mher/flower:2.0` con `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`, `FLOWER_UNAUTHENTICATED_API=1`, puerto 5555.
- `celery-worker`: mismo build que backend, `concurrency=4`, `command: celery -A services.celery_app worker --loglevel=info --concurrency=4 --max-tasks-per-child=100 --without-gossip --without-mingle --without-heartbeat -E`.

### Desarrollo local
```bash
# Worker
cd services/api && PYTHONPATH=".." celery -A services.celery_app worker --loglevel=info --concurrency=2 -E

# Flower
cd services/api && PYTHONPATH=".." celery -A services.celery_app flower --loglevel=info

# Docker Compose (todo incluido)
docker compose up redis flower celery-worker -d
```

### Pruebas de flujo asíncrono
```bash
# Encolar tarea
curl -X POST http://localhost:8000/api/incidents/analyze -F "file=@scripts/incidents-healthcore.csv"
# → {"task_id": "abc-123", "status": "PENDING", ...}

# Consultar estado
curl http://localhost:8000/tasks/abc-123
# → {"status": "success", "result": {...}}
```

### Reglas del patrón Productor-Consumidor
1. **Los mensajes son ligeros**: nunca se pone un blob completo en el mensaje. Solo metadatos y referencias.
2. **Productor y consumidor son procesos distintos**: la API nunca ejecuta la tarea pesada; solo la encola.
3. **El broker es persistente**: Redis con AOF y `noeviction` garantiza que los mensajes no se pierden.

### ¿Por qué Celery?
- Madurez, flexibilidad (múltiples brokers), reintentos nativos (`autoretry_for`, `max_retries`, `retry_backoff`), monitoreo con Flower, integración sin fricción con FastAPI.

### ¿Por qué Redis como broker?
- Velocidad (operaciones sub-milisegundo), persistencia opcional con AOF, política `noeviction` para no perder mensajes.

### ¿Por qué noeviction?
Redis por defecto elimina claves al alcanzar `maxmemory`. Para un broker, perder tareas es inaceptable. `noeviction` lanza errores en escritura, forzando a dimensionar correctamente la memoria.

### ¿Por qué TinyDB para la DLQ?
- Persistencia duradera (sobrevive a reinicios de Redis), auditabilidad (JSON exportable/backupable), simplicidad para el volumen esperado de fallos.

### Nota técnica
La API principal (`services/api/main.py`) no arranca en Python 3.14 por incompatibilidad SQLModel 0.0.48 + Python 3.14 (`TypeError: issubclass()` con annotationlib ForwardRef). Sin embargo, la infraestructura Redis/Celery/DLQ funciona perfectamente independientemente de la API. El worker se comunica directamente con Redis por nombre Docker (`redis://redis:6379/0`).

## Docker y orquestación

### docker-compose.yml (raíz)
- **Red**: `healthcore-net` (bridge explícito).
- **Servicios**: `uis` (Node.js), `backend` (Python), `incidents-backend` (Python), `redis` (Redis 7-alpine), `flower` (mher/flower:2.0), `celery-worker` (Python).
- **Contexto de build**: siempre `.` (raíz), con `.dockerignore` para filtrar.
- **Montajes**: bind mounts de código fuente + volúmenes anónimos para `node_modules`.
- **Variables de entorno**: via `env_file: .env`.

## Async Patterns (RFP Pipeline Part 2)

El pipeline de generación y evaluación de borradores usa `asyncio` para paralelismo real:

- **Evaluadores en paralelo**: `asyncio.gather(readability, relevance, compliance)` en `evaluate_section()` — los 3 corren concurrentemente.
- **Departamentos concurrentes**: `asyncio.gather(dept_tasks)` en `run_part2_pipeline()` — revenue, clinical, compliance sin orden secuencial.
- **LLM calls no bloqueantes**: `await asyncio.to_thread(client.chat.completions.create, ...)` para evitar bloquear el event loop.
- **Configuración de tests**: `pytest-asyncio>=1.5.0` con `asyncio_default_fixture_loop_scope = "function"` en pyproject.toml. `pytestmark = pytest.mark.asyncio` a nivel de módulo.
- **Comando de tests**: `uv run python -m pytest tests/pipelines/test_rfp_classifier.py tests/pipelines/test_rfp_workers.py tests/pipelines/test_rfp_generators.py tests/pipelines/test_rfp_evaluators.py -v --tb=short`
- **Resultado**: 43/43 tests pasan.
- **Comunicación**: por nombre de servicio Docker (`http://backend:8000`, `http://incidents-backend:8010`, `redis://redis:6379/0`).

## RAG Knowledge Base — Stack y configuración

### Stack principal
- **Python 3.14**, gestionado con `uv 0.13.5` (pyproject.toml raíz). Prohibido `pip install` / `pipenv`.
- **Dependencias clave**: `qdrant-client>=1.20.0` (NO `search()`, usa `query_points()`), `openai>=3.49.0` (cliente compatible con OpenAI para embeddings y chat), `fastapi>=0.162.4`, `pydantic>=2.14.3`, `pytest>=9.2.0`.
- **Comando de tests**: `uv run pytest tests/pipelines/test_rag.py -q` (26 tests, todos pasando).

### Qdrant (Vector Database)
- **Servidor**: `qdrant/qdrant:v1.20.0` en Docker, puerto 6333.
- **Colección**: `healthcore_knowledge` con `VectorParams(size=1024, distance=Distance.COSINE)`.
- **Payload indexado**: `source_document` (keyword), `language` (keyword).
- **Payload schema**: `company`, `source_document`, `section`, `language`, `chunk_index`, `text`.
- **Cliente Python**: `QdrantClient(host="localhost", port=6333)`.
- **Método de búsqueda**: `client.query_points(collection_name, query=vector, limit=k, score_threshold=min_score)` → `QueryResponse.points`. **NO** existe `search()` en v1.20.0.
- **Puntos**: 9 chunks actualmente indexados.

### Modelos de IA (vía 4Geeks AI / OpenRouter)
- **Embedding**: `madrid-spain/openrouter/perplexity/pplx-embed-v1-0.6b` — 1024 dimensiones, usado en `data/process/rag.py::embed()`.
- **Generación**: `madrid-spain/openrouter/deepseek/deepseek-v4-flash` — modelo de razonamiento, usado en `data/pipelines/rag.py::_generate()`.
- **API**: OpenAI-compatible (`LLM_HOST` + `API_KEY`). Embeddings: `client.embeddings.create(model=..., input=[text])`. Chat: `client.chat.completions.create(model=..., messages=[...])`.
- **Fallback content=None**: deepseek-v4-flash puede devolver `content=None` cuando todo el output se consume en `reasoning_content`. Solución: extraer las últimas 3 oraciones de `reasoning_content` como respuesta.

### Configuración de chunking (data/process/rag.py)
- `CHUNK_MIN_CHARS = 200`
- `CHUNK_MAX_CHARS = 500`
- `Overlap = 0` (ninguno)
- **Función**: `chunk_document(doc_text)` → `list[dict]` con `text`, `section`, `source_document`, `chunk_index`.
- **Parseo**: `_parse_markdown_sections()` extrae secciones por `# Title`.
- **Corpus**: 4 archivos `.es.md` en `docs/company-knowledge-base/`.

### Pipeline de recuperación (data/pipelines/rag.py)
- `DEFAULT_K = 5`
- `DEFAULT_MIN_SCORE = 0.3`
- **Signatures**:
  - `retrieve(query: str, *, k: int = 5, min_score: float = 0.3) -> list[dict]`
  - `query(question: str, *, k: int = 5, min_score: float = 0.3) -> str`
  - `generate_answer(question: str, context: list[dict]) -> str`
- **Temperatura de generación**: 0.3
- **Max tokens**: 2000
- **Respuesta sin contexto**: `"No tengo información suficiente en la base de conocimiento para responder esta pregunta."`

### Servidor standalone RAG (services/api/routes/rag_standalone.py)
- **Ejecución**: `QDRANT_URL=http://localhost:6333 uv run python services/api/routes/rag_standalone.py` desde raíz.
- **Puerto**: 8000.
- **Rutas**:
  - `GET /` → HTML UI con 4 preguntas de ejemplo, loading spinner, sticky input.
  - `POST /knowledge/query` → endpoint público RAG.
  - `POST /rag/query` → endpoint RAG router.
  - `GET /rag/health` → `{"status":"ok","collection":"healthcore_knowledge","points_count":9}`.
  - `POST /rag/setup` → reindexación.
- **CORS**: habilitado para `*`.
- **sys.path**: modificado para resolver imports desde raíz del proyecto.

### Documentación RAG
- `docs/rag/rag-design.md` — 13 secciones en inglés.
- `docs/rag/rag-design.es.md` — 13 secciones en español (traducción completa).
- **Evaluación**: `data/eval/test-queries.json` — 8 queries cubriendo los 4 documentos.
- **KPI targets**: Recall@3 ≥ 80%, Faithfulness 100%, Threshold coverage 100%.

### UI RAG (uis/website/app/rag/page.tsx)
- Página de chat Q&A para coordinadores de HealthCore.
- Protegida por AuthGuard.
- Input de texto + botón de envío.
- Respuestas del LLM con fuentes referenciadas.
- Loading spinner durante la generación.

### uis/Dockerfile
- **Imagen base**: `node:22-alpine`.
- **3 etapas**: base, deps-website, deps-backoffice, runner.
- **Puertos**: 3000 (website) y 3001 (backoffice).
- **Entrypoint**: `start.sh` que lanza ambos Next.js en paralelo con `npm run dev`.

### services/Dockerfile
- **Imagen base**: `python:3.12-slim`.
- **Instalación**: `pip install uv` → `uv pip install --system` desde ambos `requirements.txt`.
- **Puertos**: 8000 (api) y 8010 (incidents-api).
- **Entrypoint**: `entrypoint.sh` que selecciona `uvicorn` según `SERVICE_NAME`.

### Variables de entorno para Docker (.env)
- `SUPPLIERS_API_URL=http://backend:8000`
- `INCIDENTS_API_URL=http://backend:8000` (¡no backend:8010!)
- `NEXT_PUBLIC_INVENTORY_API_URL=http://backend:8000`
- `NEXT_PUBLIC_INCIDENTS_API_URL=/api/incidents`
- `JWT_SECRET_KEY=dev-secret-not-for-production`
- `RESEND_API_KEY=` (vacío, simulación en consola)

## Tests y TypeScript

### Jest (uis/backoffice)
- `jest.config.ts` configurado con `ts-jest` y `tsconfig.test.json`.
- `tsconfig.test.json`: extiende `tsconfig.json`, añade `types: ["jest", "node"]`, incluye `__tests__`.
- 11 tests pasando (0.723s): suppliers proxy, auth, suppliers API.
- Ejecución: `npx jest` desde `uis/backoffice/`.

### TypeScript
- `__tests__` excluido del `tsconfig.json` principal para evitar conflictos de tipos.
- Recarga de ventana VS Code necesaria después de cambios en tsconfig (TypeScript cachea el proyecto).

## Restricciones técnicas
- El contenido y campos deben seguir exactamente CONTEXT.md para cumplir evaluación.
- Bilingüismo obligatorio en la experiencia pública (EN/ES).
- API URL del tracker depende de variable de entorno NEXT_PUBLIC_API_URL.
- Validación de TypeScript exigida sin errores en raíz y en UI Next.js.
- `status` de proveedor limitado a "active" y "suspended": no ampliar el enum aunque el negocio pida más estados.
- data/process/suppliers_db.json y services/api/.venv están en .gitignore: son artefactos regenerables.
- **Inventario**: `current_stock` no se almacena ni se modifica directamente. Solo se cambia mediante órdenes.
- **Inventario**: `consumption_type` validado en schema Pydantic, solo `"clinical_use"` y `"expiry_waste"`.
- **Inventario**: stock insuficiente → HTTP 400 antes de escribir en BD.
- **Inventario**: los datos de inventario son operativos, no PHI (confirmado por Claire Whitfield).
- El proyecto tiene estructura de plantilla; no todo el monorepo está operativo en runtime aún.
- **Serialización**: los endpoints de auth no autenticados (forgot/reset/change-password) deben devolver solo `message` — nunca reenviar el email en la respuesta.
- **Serialización**: los schemas de listado deben ser más ligeros que los de detalle (sin `notes` en proveedores, sin `user_id` en perfiles).
- **Caché — MemoryCache**: implementación ligera con `dict` + `time.monotonic()` para expiración. No requiere dependencias externas (no Redis). La invalidación es por prefijo de clave, no selectiva.
- **Caché — Limitación**: la caché en memoria no persiste entre reinicios del servidor ni comparte estado entre workers. Si la aplicación escala horizontalmente, cada worker tendrá entradas de caché independientes y el beneficio se reduce. Para multi-worker se requiere migrar a Redis.
- **Caché — TTLs**: se usan TTLs cortos (30-60 segundos) para equilibrar frescura de datos con reducción de carga. No se usan TTLs largos (>5 min) en ningún endpoint por la naturaleza operativa de los datos.
- **Caché — Frontend (useMemo)**: la dependencia explícita en el array de `useMemo` es crítica para evitar recálculos en cadena. Si un `useMemo` depende de otro valor computado, debe declarar esa dependencia (ej: `[sortedClaims]`).
- **Caché — Lazy Loading**: los componentes importados con `next/dynamic` y `ssr: false` se descargan bajo demanda desde el navegador. El servidor no los procesa en SSR. Requieren `export default` en un archivo independiente.

## Comandos útiles
- Preview estático en Codespaces: npx --yes serve . --listen 4173 --no-clipboard
- Typecheck raiz: npm run typecheck
- Tracker dev: cd uis/talent-pipeline-tracker && npm run dev
- Tracker typecheck: cd uis/talent-pipeline-tracker && npm run typecheck
- Seed de proveedores: cd services/api && uv run seed (falla desde la raíz: el pyproject vive en services/api)
- Seed de inventario: el mismo `uv run seed` incluye seed_inventory()
- API dev (principal): cd services/api && uv run uvicorn main:app --port 8000 --reload
- API dev (incidencias): cd services/incidents-api && uv run uvicorn main:app --port 8010 --reload
- Backoffice dev: cd uis/backoffice && npm run dev (http://localhost:3000)
- Backoffice build: cd uis/backoffice && npm run build
- Backoffice checks: cd uis/backoffice && npm run typecheck && npm run lint
- Tests API principal: cd services/api && uv run pytest
- Tests API incidencias: cd services/incidents-api && uv run pytest
- Website dev: cd uis/website && npm run dev
- Login test admin: admin@healthcore.com / Admin123! (creado vía API)
- Login telemetry admin: admin@healthcore.com (seed en TinyDB, password vía env var o generada con secrets)
- Login telemetry test: test@healthcore.com (seed en TinyDB, password vía env var o generada con secrets)
- Servidor standalone telemetry: cd services/telemetry && python server_standalone.py (puerto 8000)
- Seed usuarios telemetry: cd services/telemetry && python seed_auth_users.py
- Analysis pipeline test: cd services/telemetry && python -c "from analysis import *; r=run_all(); print({k: len(v) for k,v in r.items()})"
- Dashboard telemetry: http://localhost:3000/telemetry (backoffice, requiere login)
- **Auth Standalone**: `cd services/api && python auth_standalone.py` (puerto 8000, login + /me)
- **Reporting API**: `cd services/reporting && uvicorn main:app --host 0.0.0.0 --port 8001 --reload`
- **Reporting Dashboard**: http://localhost:3001/reporting (backoffice, requiere login)
- **Pipeline (Prefect)**: `cd data/pipelines && python -c "from runner import trigger_monthly_clinic_supply_performance; print(trigger_monthly_clinic_supply_performance())"`

## Servicios de Reporting y Pipeline

### Auth Standalone (`services/api/auth_standalone.py`)
- **Propósito**: Servidor FastAPI ligero que provee únicamente `POST /auth/login` y `GET /auth/me` para el backoffice.
- **Stack**: bcrypt + python-jose (JWT HS256, 24h expiración) + TinyDB (`data/process/suppliers_db.json`).
- **CORS**: permitido para todos los orígenes (desarrollo).
- **No depende de SQLModel ni Supabase**: evita el crash de `models.py` L315 en Python 3.14.
- **Credenciales semilla**: `admin@healthcore.com` (admin), `test@healthcore.com` (user). Contraseñas vía env vars (`SEED_ADMIN_PASSWORD`, `SEED_TEST_PASSWORD`) o generadas con `secrets.token_urlsafe()`.
- **Bug corregido**: `/auth/me` cambiado de query param a `Header(None)` para leer correctamente `Authorization: Bearer <token>`.

### Reporting API (`services/reporting/`)
- **Propósito**: API independiente (puerto 8001) que expone KPIs mensuales de suministros por clínica.
- **Stack**: FastAPI + SQLAlchemy (text()) + Supabase PostgreSQL.
- **Auth**: `OAuth2PasswordBearer` con misma `JWT_SECRET_KEY` que `services/api/`. Valida tokens sin acceder a base de datos de usuarios.
- **Endpoints**:
  - `GET /reporting/monthly-clinic-supply-performance` — lista KPIs del último periodo o por mes específico
  - `GET /reporting/pipeline-runs/latest` — última ejecución del pipeline
  - `POST /reporting/pipeline-runs` — disparo manual del pipeline
- **Clinic Name Mapping**: `CLINIC_NAMES` dict en `routes/reporting.py` asigna nombres reales a IDs `clinic-001`..`clinic-010`.
- **Tabla destino**: `reporting.monthly_clinic_supply_performance` en Supabase PostgreSQL.

### Pipeline de Datos (`data/pipelines/`)
- **Orquestador**: Prefect 3.8.8.
- **Componentes**:
  - `extract.py`: Extracción de datos fuente (telemetry_events + suppliers).
  - `transform.py`: Transformación y agregación — Bug corregido: int clinic_id crasheaba `.strip()`.
  - `load.py`: Carga en tabla destino reporting.
  - `flows.py`: Flujos Prefect (`@flow`) — Bug corregido: `.submit()` no soportado en Prefect 3.x para `@flow` objects.
  - `runner.py`: `trigger_monthly_clinic_supply_performance()` — entry point de ejecución.
  - `run_store.py`: Persistencia de metadatos de ejecución en tabla `pipeline_runs`.
  - `database.py`: Conexiones SQLAlchemy a base de datos destino (Supabase PostgreSQL).
  - `models.py`: Modelos de datos del pipeline.
  - `PIPELINE_DESIGN.md`: Documento de diseño (archivo ignorado por Copilot).
- **Limitaciones conocidas**:
  - Prefect 3.8.8: `@flow` objects no tienen `.submit()`. Llamar directamente.
  - Supabase PgBouncer: prepared statement cache conflict. Usar raw SQL.
  - Python 3.14 + SQLModel 0.0.48: `TypeError: issubclass()` — servicios standalone evitan el crash.

### Demo Data (Reporting)
- 10 filas insertadas directamente en `reporting.monthly_clinic_supply_performance` para Octubre 2026.
- 5 clínicas US (USD) + 5 clínicas UK (GBP).
- Coste total mensual: $13,251.25.

### Dashboard Reporting (`uis/backoffice/app/reporting/page.tsx`)
- Página protegida por AuthGuard en `/reporting`.
- Tabla de KPIs y resumen visual.
- Proxy en `next.config.ts`: `/api/reporting/:path*` → `http://localhost:8001/reporting/:path*`.
- **Fix JWT**: Reemplazado `fetch(url)` por `request<T>(url)` (httpClient.ts) para incluir Bearer token.

## Modelo de pronóstico de ventas (`scripts/sales_forecast/`)

### Stack
- **Gestor de paquetes**: `uv` 0.13.5 (proyecto propio en la raíz con `uv init --bare --name healthcore-sales-forecast`). Prohibido `pip install` y `pipenv`.
- **Python 3.14.2** (`.venv/bin/python`), `requires-python = ">=3.14"`.
- **pandas 3.1.0** — carga, validación e ingeniería de features.
- **scikit-learn 1.9.1** — `StandardScaler`, `r2_score` (base del K2).
- **xgboost 3.4.1** — `XGBRegressor` con `tree_method="hist"`.
- **matplotlib 3.11.2** — backend `Agg` (sin display en CI/Codespaces), gráfico con `fill_between`.
- **pytest 9.2.0** — suite de `tests/pipelines/`.

### Módulos
- **`data.py`**: constantes (`EXPECTED_COLUMNS`, `DATE_START`, `DATE_END`, `TEST_START`, `TRAIN_END`, `SCALE_COLS`, `WARMUP_ROWS=12`, `FEATURES`), `load_sales()`, `_fill_missing_values()`, `_add_causal_features()`, `_season_code()`, `prepare_features()`, `temporal_split_and_scale()`, `build_train_test_sets()`, `_assert_split_invariants()`.
- **`metrics.py`**: `mse()`, `rmse()`, `mape()`, `psi()`, `psi_growth_adjusted()`, `gini_predictive()`, `k2_score()`, `metrics_table()`. Umbrales `PSI_STABLE=0.10`, `PSI_MODERATE=0.25`.
- **`model.py`**: `train_sales_model()` → `ForecastResult(model, y_train_pred, y_test_pred, test_months, test_real, metrics, feature_importance, walk_forward_rmse_by_year)`; `_walk_forward_validation()` reentrena por año con su propio scaler.
- **`visualize.py`**: `uncertainty_sigma()` (RMS de los RMSE walk-forward) y `plot_forecast_with_band()` (`ALPHA=1.96`).
- **`scripts/train_sales_forecast.py`**: entrypoint de 7 pasos que imprime el resumen para Finanzas y exporta artefactos.

### Datos y artefactos
- **Entrada**: `data/raw/healthcore_sales.csv` (provisto en el escenario, no generado). 120 filas, serie `consolidated`, 2016-01..2025-12.
- **Salida**: `reports/sales_forecast/metrics.json` y `reports/sales_forecast/forecast_vs_real.png`.
- **Documentación**: `predic-ventas-model-regresion.md`.

### Comandos
- Entrenar y generar artefactos: `uv run scripts/train_sales_forecast.py` (o `uv run python scripts/train_sales_forecast.py`).
- Tests del split: `uv run pytest tests/pipelines/test_sales_forecast_split.py -v`.

---

## MCP Server — HealthCore MCP OAuth Tools (mcps/)

### Stack técnico
- **Python 3.14**, gestionado con `uv` (pyproject.toml raíz).
- **Dependencias**: `mcp>=1.24.0,<2`, `mcpauth>=0.1.0`, `fastmcp>=1.0.0`, `httpx`, `pydantic`.
- **langchain-mcp-adapters v0.3.2** en `services/agent/tools/mcp_client.py` (convierte tools MCP a BaseTool de LangChain).
- **Uvicorn 0.54.0** con `--http h11 --forwarded-allow-ips '*'`.

### Estructura de archivos

```
mcps/
├── __init__.py              # Paquete
├── server.py                # FastMCP app + SelectiveBearerASGI composition
├── auth.py                  # build_auth_server_config(), build_bearer_middleware(), SelectiveBearerASGI, ContextVar auth_info
├── config.py                # Configuración de entorno (MCP_DEV_TOKEN_SCOPES por defecto)
├── tools.py                 # 10 tools MCP (5 incidents + 5 inventory)
├── README.md                # EN documentation
└── README.es.md             # ES documentation

services/agent/tools/
├── mcp_client.py            # MCP Client con langchain-mcp-adapters (async, cache)
├── incidents.py             # DEPRECATED (legacy HTTP direct)
├── inventory.py             # DEPRECATED (legacy HTTP direct)
└── __init__.py              # Actualizado para reflejar MCP Client

docs/
└── mcp-server.md            # Documentación completa del MCP Server
```

### Componentes clave

| Componente | Archivo | Propósito |
|---|---|---|
| **FastMCP v1** | `mcps/server.py` | Servidor MCP con `stateless_http=True`, Streamable HTTP. 10 tools registradas con `@mcp.tool()`. |
| **mcpauth** | `mcps/auth.py` | `MCPAuth(server=AuthServerConfig)` en modo Resource Server. `bearer_auth_middleware()` para validación JWT. |
| **SelectiveBearerASGI** | `mcps/auth.py` | Wrapper ASGI que aplica Bearer solo en rutas protegidas y propaga auth_info via ContextVar. |
| **ContextVar auth_info** | `mcps/auth.py` | `get_auth_info()` / `set_auth_info()` — permite acceso al auth_info desde funciones de tool de FastMCP. |
| **Config** | `mcps/config.py` | Variables de entorno. `MCP_DEV_TOKEN_SCOPES` asigna TODOS los scopes por defecto si no está configurado. |
| **Tools** | `mcps/tools.py` | 10 funciones decoradas con `@mcp.tool()`. Incidencias (5): consulta real. Inventario (5): 2 lectura + 3 rechazo explícito. |
| **MCP Client** | `services/agent/tools/mcp_client.py` | `load_mcp_tools(session=session)` → `_tools_cache`. 6 funciones asíncronas que envuelven tools MCP. |

### Variables de entorno

| Variable | Default | Descripción |
|---|---|---|
| `MCP_HOST` | `0.0.0.0` | Host de escucha |
| `MCP_PORT` | `9100` | Puerto |
| `MCP_TRANSPORT` | `streamable-http` | Transporte MCP |
| `MCP_PUBLIC_URL` | — | URL pública para el issuer (se infiere desde MCP_ISSUER o localhost si falta) |
| `MCP_ISSUER` | `MCP_PUBLIC_URL` o `http://localhost:9100` | Issuer esperado en JWT |
| `MCP_JWKS_URI` | — | URI del JWKS endpoint (producción con validación JWT) |
| `MCP_SKIP_AUTH` | — | ⚠️ `1` para deshabilitar OAuth (NUNCA en producción ni con clientes remotos). Log WARNING si está activado. |
| `MCP_DEV_TOKEN` | `hc_dev_token_no_usar_en_produccion` | Token fijo para desarrollo |
| `MCP_DEV_TOKEN_SCOPES` | (todos los scopes) | Scopes del token dev. Si no está configurado, se asignan todos (modo permisivo para desarrollo). |
| `INCIDENTS_API_URL` | `http://incidents-backend:8010` | Incidents API |
| `INVENTORY_API_URL` | `http://backend:8000` | Inventory API |
| `AGENT_JWT_TOKEN` | — | JWT para inventario interno |
| `MCP_SERVER_URL` | `http://mcp-server:9100` | URL del MCP Server (para el cliente) |
| `MCP_AGENT_TOKEN` | — | Bearer JWT del agente contra MCP Server |

### OAuth Flow

```
Cliente MCP → GET /.well-known/oauth-protected-resource (público, sin auth)
            ← authorization_servers, scopes_supported
Cliente MCP → POST /mcp + Authorization: Bearer <JWT>
            → SelectiveBearerASGI → mcpauth.bearer_auth_middleware()
            → valida: issuer, signature (JWKS), exp, scopes
            → auth_info se propaga a ContextVar (get_auth_info())
            → FastMCP (stateless_http) → tool execution
            → Log: Tool OK/ERROR/DENIED | tool=... | client=<sub> | ...
```

### Comandos

```bash
# Arranque local (autenticación activada, token dev)
uv run uvicorn mcps.server:app --host 0.0.0.0 --port 9100

# Probar tools/list (con token dev)
curl -X POST http://localhost:9100/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "Authorization: Bearer hc_dev_token_no_usar_en_produccion" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'

# Probar sin token (401 Unauthorized)
curl -X POST http://localhost:9100/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'

# Metadata RFC 9728 (público, sin auth)
curl http://localhost:9100/.well-known/oauth-protected-resource

# Tests de autenticación
uv run pytest tests/test_mcp_server_auth.py -v
```

### Decisiones técnicas clave

| Decisión | Opción | Motivo |
|---|---|---|
| **OAuth** | MCP Auth (mcpauth) modo Resource Server | Alineado con especificación MCP Auth; desacoplado de FastMCP; soporta OIDC; scopes por tool |
| **Transporte** | Streamable HTTP (`stateless_http=True`) | Un solo endpoint HTTP; múltiples clientes simultáneos; sin estado de sesión |
| **Auth wrapper** | SelectiveBearerASGI (ASGI puro) | Preserva lifespan de FastMCP; evita Starlette Mount que rompe session manager |
| **ContextVar auth_info** | `get_auth_info()` / `set_auth_info()` | Las funciones de tool pueden acceder al auth_info del request actual sin pasar request explícitamente |
| **Scopes por defecto** | Todos si `MCP_DEV_TOKEN_SCOPES` vacío | Desarrollo fluido sin IDP real; se personaliza en producción |
| **Logging** | `Tool OK/ERROR/DENIED \| tool=... \| client=<sub> \| ...` | Auditoría completa con subject del token validado |
| **Rechazo escritura** | Tools existen + error controlado | RETO 2: el cliente no debe recibir "tool not found" |
| **Integración LangGraph** | langchain-mcp-adapters | Convierte tools MCP a BaseTool de LangChain; integración nativa con LangGraph |
| **DNS Rebinding** | `TransportSecuritySettings(enable_dns_rebinding_protection=False)` | FastMCP bloquea Host headers de túneles por defecto; se deshabilita para proxies reversos legítimos |

## Sistema de Memoria Persistente del Agente — Hito 8 (services/agent/memory/)

### Stack técnico
- **Runtime**: Python 3.14+ (uv)
- **Backend de almacenamiento**: TinyDB 4.9.0+ (JSON document store, zero-config, ya en el proyecto)
- **LangGraph >=1.2.22**: StateGraph con MemorySaver checkpointing
- **Sin dependencias nuevas**: TinyDB ya era dependencia del proyecto para telemetría y DLQ

### Estructura de archivos
```
services/agent/memory/
├── __init__.py          # Documento de arquitectura con 6 principios de diseño
├── store.py             # Backend TinyDB: 3 tablas, PHI validation, auditoría, consolidación
├── classifier.py        # Clasificador de intención basado en reglas léxicas (sin LLM)
├── pipeline.py          # Orquestador: auto-evaluación, extracción, formato de propuesta
└── nodes.py             # 3 nodos LangGraph + 3 routers para integración en el grafo
```

### Almacenamiento: TinyDB (store.py)
- **Base de datos**: `data/process/agent_memory/agent_memory.json` (único archivo JSON)
- **3 tablas TinyDB**:
  1. `memory_facts` — Documentos con: `content` (string), `category` (operational|incident_pattern|staff_preference), `created_at` (ISO timestamp), `updated_at` (ISO), `expires_at` (ISO opcional), `consolidated` (bool), `source` (proposal_made|proposal_approved|consolidated_summary)
  2. `pending_proposal` — Máximo 1 documento: `proposal_text` (string), `candidate_fact` (string), `category`, `created_at` (ISO), `message_id` (string opcional)
  3. `audit_log` — Documentos con: `event_type` (string: fact_added|fact_deleted|proposal_made|proposal_approved|proposal_rejected|proposal_edited|proposal_discarded|memory_consolidated|phi_blocked), `timestamp` (ISO), `content_preview` (primeros 100 chars), `metadata` (dict opcional)

### PHI Compliance
- **8+ patrones PHI** (HIPAA + UK GDPR, expandidos — términos clínicos ahora cubren 20+ condiciones, apellidos hispanos 70+, teléfono internacional con lookbehind, MRN con colon, fechas standalone):
  - `NOMBRE_PERSONA`: Nombres propios con caracteres acentuados `[A-Z][a-zA-ZáéíóúñÁÉÍÓÚ]+`
  - `SSN_US`: `\b\d{3}-\d{2}-\d{4}\b`
  - `NHS_UK`: `\b\d{3}\s\d{3}\s\d{4}\b`
  - `EMAIL`: `[\w._%+-]+@[\w.-]+\.[a-zA-Z]{2,}`
  - `MRN_MEDICAL_RECORD`: `\bMRN[:\s-]?\d+\b`
  - `CLINICAL_TERM`: Términos como 'diagnosis', 'prognosis', 'biopsy', 'diabetes', 'cáncer', 'leucemia', etc. (20+ condiciones)
  - `BIRTH_DATE`: `\b\d{2}/\d{2}/\d{4}\b`
  - `PHONE_PATTERN`: `\+?\d{1,3}[\s-]?\d{1,4}[\s-]?\d{1,4}[\s-]?\d{1,4}`
  - `ADDRESS_PATTERN`: Direcciones con números y palabras clave (Street, Road, Avenue, etc.)
- **Validación dual**: `validate_phi_safe()` se llama ANTES de mostrar propuesta al usuario y ANTES de `add_fact()`
- **Ofuscación en auditoría**: Solo primeros 100 chars del texto sensible se guardan en audit_log

### Clasificador de Intención (classifier.py)
- **Sin LLM**: Clasificación basada en reglas léxicas con umbrales de confianza
- **5 intenciones**: approve (≥0.70), reject (≥0.75), edit (≥0.85), discard (0.0 por defecto), no_proposal (1.0 cuando no hay pendiente)
- **Extracción de ediciones**: `_extract_edit_text()` extrae texto entre comillas dobles
- **Detección de cambio de tema**: `user_changed_topic()` basada en bigramas del mensaje del usuario
- **Regla crítica**: «Nunca se asume aprobación por silencio o ambigüedad» — discard es el default con confidence 0.0

### Pipeline de Memoria (pipeline.py)
- **Auto-evaluación**: `auto_evaluate_proposal(question, answer, facts, tool_results, tool_errors)` se llama tras cada respuesta. `_should_evaluate` reescrito con trigger keywords, detección hipotética/condicional, y query phrases de consulta.
- **18 trigger keywords**: recuerda, aprende, guarda, memoriza, almacena, favorito, etc. (expandidos con "pidió", "debe", "alerta", "cierre", "no-show", "fue porque", "hubo")
- **Indicador «no memorizable» reducido**: solo "gracias" — los anteriores ("reporte", "dashboard", "esta semana") se movieron a trigger keywords
- **3 categorías**: operational, incident_pattern, staff_preference
- **Formato de propuesta**: `📝 **¿Quieres que recuerde esto para la próxima vez?**` + candidate fact
- **Máximo 1 propuesta pendiente**: Si ya hay pendiente, se omite evaluación para no reemplazarla

### Integración en Grafo LangGraph (graph.py + nodes.py)
- **3 nuevos nodos**: `load_memory_context` (carga facts + chequea propuesta pendiente), `process_proposal` (procesa respuesta del usuario), `auto_evaluate_memory` (evalúa si la respuesta merece memoria)
- **3 nuevos routers**: `route_after_load_memory` → process_proposal o classify_query, `route_after_process_proposal` → classify_query o END, `route_after_auto_evaluate` → END
- **6 nuevos campos en AgentState**: `memory_facts`, `memory_context`, `memory_proposal`, `memory_proposal_handled`, `memory_proposal_handled_text`, `memory_proposal_result`, `run_id`
- **Entrypoint actualizado**: `receive_question → load_memory_context` (antes iba directo a classify_query)
- **Grafo**: 10 nodos originales + 3 nodos de memoria = 13 nodos total

### Política de Consolidación
- **Threshold**: 50 facts (configurable en `consolidate_memory(force=False)`)
- **TTL**: 90 días (facts con `expires_at < now` se purgan)
- **Auto-asignación**: `add_fact()` asigna `_DEFAULT_TTL_DAYS` (90) via helper `_now_plus_days(days)` cuando `consolidated=False` y `expires_at` no se proporciona
- **Determinista**: `_build_summary()` agrupa facts por categoría y genera resumen
- **Resumen**: Se escribe como nuevo fact con categoría `consolidated_summary`; facts originales se marcan como consolidados

### Variables de Entorno (ninguna nueva)
- El sistema de memoria no requiere variables de entorno adicionales
- El path de la base de datos es fijo: `data/process/agent_memory/agent_memory.json`
- Dependencias: TinyDB (ya instalada), LangGraph (ya instalado), datetime (stdlib), re (stdlib), typing (stdlib)

### Tests
```bash
# Ejecutar todos los tests del agente (incluyendo memoria)
uv run python -m pytest tests/pipelines/test_agent_graph.py -v

# Solo tests de memoria
uv run python -m pytest tests/pipelines/test_agent_graph.py -v -k "memory"

# Tests de PHI específicamente
uv run python -m pytest tests/pipelines/test_agent_graph.py -v -k "phi"
```

## RFP Intake Pipeline — Hito 9 · Parte 1 (data/pipelines/rfp_intake/)

### Stack técnico
- **Python 3.14+**, gestionado con `uv` (pyproject.toml raíz).
- **Dependencias**: `markitdown[pdf]>=0.1.9` (PDF→Markdown con pdfminer para parsing semántico), `py-readability-metrics>=1.4.5` (5 métricas de legibilidad), `nltk>=3.9.0` (syllable counting fallback), `openai>=1.70.0` (clasificador y workers), `langgraph>=0.3.0` (pipeline graph), `langchain-openai>=0.3.0`.
- **PostgreSQL/Supabase**: 3 tablas SQLModel — `rfp_tickets`, `rfp_metadata`, `rfp_department_sections`.
- **Celery**: Tarea `process_rfp_pipeline` en `services/celery_app.py`, bound to `rfp.process_pipeline`, `autoretry_for=(Exception,)`.

### Estructura de archivos

```
data/pipelines/rfp_intake/
├── __init__.py          # Paquete
├── models.py            # Enums (TicketStatus, DepartmentId, ProgramType), modelos (ReadabilityMetrics, RfpMetadata, etc.)
├── converter.py         # PDF → Markdown (MarkItDown con pdfminer, sin fallback PyPDF2)
├── readability.py       # 5 métricas de legibilidad (Flesch, Kincaid, Gunning Fog, Coleman-Liau, ARI)
├── classifier.py        # Two-stage: reglas pre-filter → OpenAI gpt-4o-mini (json response_format)
├── orchestrator.py      # Descompone documento en 3 secciones por departamento (regex patterns)
├── workers.py           # Workers LLM con fallback rule-based. NUNCA inventa cifras.
├── synthesizer.py       # Consolidación: executive summary, conflict detection, alerts, handoff
├── graph.py             # run_rfp_pipeline(): 6 nodos secuenciales, cada uno persiste a PostgreSQL
└── tasks.py             # Celery task wrapper (asyncio.run(run_rfp_pipeline(...)))

services/api/
├── models_rfp.py        # 3 tablas SQLModel (TicketDB, RfpMetadataDB, DepartmentSectionDB)
└── routes/rfp.py        # 4 endpoints FastAPI

uis/backoffice/app/
├── rfp/page.tsx             # Upload + ticket list (polling 5s)
├── rfp/[ticket_id]/page.tsx # Detail con metadata, readability, departments, PHI alerts
└── api/rfp/                 # 4 proxy routes Next.js

scripts/
├── rerun_rfp_ticket.py      # CLI reprocess sin Celery
└── smoke_test_rfp.py        # Smoke test rápido

tests/pipelines/
├── test_rfp_classifier.py   # 8 tests
└── test_rfp_workers.py      # 8 tests
```

### Pipeline Graph (6 nodos secuenciales)

| Nodo | Función | Descripción |
|---|---|---|
| N1 | `convert_pdf_to_markdown(pdf_path)` | PDF → Markdown vía MarkItDown con pdfminer |
| N2 | `extract_metadata_and_readability(content)` | 5 métricas de legibilidad + metadatos del cliente |
| N3 | `classify_document(content)` | Two-stage: reglas pre-filter + LLM gpt-4o-mini |
| N4 | `orchestrate(content, metadata)` | Descompone en 3 secciones por departamento |
| N5 | `workers(departments, metadata)` | Enriquecimiento con key_aspects + open_questions |
| N6 | `synthesize(departments, metadata, ticket_id)` | Consolidación, conflict detection, handoff |

### Endpoints API (rutas reales: `/rfp/*`)

| Método | Ruta | Descripción |
|---|---|---|
| `POST` | `/rfp/upload` | Sube PDF, crea ticket, encola Celery. Responde 202 |
| `GET` | `/rfp/tickets` | Lista tickets con client_name |
| `GET` | `/rfp/tickets/{ticket_id}` | Detalle con metadata + department_sections |
| `POST` | `/rfp/tickets/{ticket_id}/reprocess` | Reabre ticket fallido/descartado |

### Proxy Routes (Next.js → Backend)

| Navegador | Backend |
|---|---|
| `POST /api/rfp/upload` | `POST /rfp/upload` |
| `GET /api/rfp/tickets` | `GET /rfp/tickets` |
| `GET /api/rfp/tickets/{id}` | `GET /rfp/tickets/{id}` |
| `POST /api/rfp/tickets/{id}/reprocess` | `POST /rfp/tickets/{id}/reprocess` |

### Clasificador (classifier.py)
- **Two-stage**: (1) reglas pre-filter sin LLM → detecta NO-RFP obvios (pitch, CV, newsletter), (2) OpenAI via 4Geeks AI (`deepseek-v4-flash`) con `response_format={"type": "json_object"}` para clasificación fina.
- **Configuración LLM**: Lee `API_KEY` y `HOST` del `.env` (variables de 4Geeks AI). `OpenAI(api_key=LLM_API_KEY, base_url=LLM_HOST)`. Modelo definido en `RFP_CLASSIFIER_MODEL`.
- **Early return**: Si las reglas pre-filter detectan YES-RFP con alta confianza, se retorna inmediatamente sin invocar LLM (con intento opcional de enriquecimiento en try/except).
- **Patrones NO-RFP**: pitch de ventas ("cutting-edge", "revolutionize"), CV/currículum ("objective", "professional summary"), newsletter/artículo genérico, EHR vendor pitch ("our platform was built for", "unified ehr", "modernize your").
- **Patrones YES-RFP**: "request for proposal", "solicitud de propuesta", HealthCore + programa de salud, referral partnership, student health, partnership enquiry.
- **PHI detection**: si el clasificador detecta PHI en el documento, lo registra como alarma.

### Workers (workers.py)
- Cada worker recibe `(department_id, metadata, raw_extract)`.
- **Configuración LLM**: Misma que classifier — `API_KEY`/`HOST` desde `.env`, modelo `RFP_WORKER_MODEL` (`deepseek-v4-flash`).
- **Revenue worker**: extrae términos financieros, presupuesto, moneda. Fallback: asigna moneda según `client_country`.
- **Clinical worker**: extrae capacidad operativa, clínicas, personal, volúmenes. Detecta PHI.
- **Compliance worker**: extrae requisitos regulatorios, tipo de datos, cláusulas. Fallback: BAA (US) o DPA (UK) según `client_country`.
- **Regla inquebrantable**: NUNCA inventa cifras, volúmenes, headcount ni PHI. Si falta información → se registra como `open_questions`.

### DB Tables (SQLModel)

- **`rfp_tickets`**: `ticket_id` (UUID, PK), `status` (analizando/descartado/analisis_completo/error), `raw_pdf_path`, `classification_reason`, `synthesis`, `handoff_payload` (JSONB), `error_detail`, `created_at`, `updated_at`.
- **`rfp_metadata`**: `ticket_id` (FK unique), `client_name`, `client_country` (US/UK), `program_type`, `covered_population`, `deadline`, `budget_range`, `currency`, `departments_needed` (JSONB), `extra_departments_mentioned` (JSONB), `readability` (JSONB), `word_count`, `estimated_complexity`.
- **`rfp_department_sections`**: `ticket_id` (FK indexed), `department_id`, `key_aspects` (JSONB), `open_questions` (JSONB), `contains_phi`, `draft_content`, `evaluation_results` (JSONB para Parte 2), `approval_status` (para Parte 3), `approver`, `approved_at`.

### Comandos

```bash
# Tests (16/16)
uv run python -m pytest tests/pipelines/test_rfp_classifier.py tests/pipelines/test_rfp_workers.py -v

# Verificar API
curl http://localhost:8000/rfp/tickets

# Reprocesar ticket desde CLI
uv run python scripts/rerun_rfp_ticket.py <ticket_id>

# Smoke test
uv run python scripts/smoke_test_rfp.py
```

### Decisiones técnicas clave

| Decisión | Opción | Motivo |
|---|---|---|
| **Backend de almacenamiento** | TinyDB (no SQLite, no Redis, no Qdrant) | Zero-config, sin servidor, ya instalado en proyecto, JSON legible |
| **Clasificación de intención** | Reglas léxicas (no LLM) | Sin latencia de red, sin coste de API, determinista y testeable |
| **Validación PHI** | Dual (antes de proponer + antes de escribir) | Evita fugas de PHI incluso si una validación falla |
| **Propuesta pendiente** | Máximo 1 (singleton) | Simplifica el flujo; evita propuestas en cascada |
| **Consolidación** | Automática por threshold + TTL | Memoria no crece indefinidamente; resúmenes deterministas |
| **Auditoría** | 8 tipos de evento + preview ofuscado | Trazabilidad completa sin exponer datos sensibles |
| **Integración en grafo** | Nodos síncronos (sync, no async) | El grafo principal usa funciones síncronas; memory nodes adoptan el mismo patrón |

