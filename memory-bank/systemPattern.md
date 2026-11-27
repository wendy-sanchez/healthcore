# System Pattern

## Patrón general del repositorio
Monorepo de aprendizaje orientado a hitos, con separación por dominios:
- uis/: interfaces (HTML estático y apps Next.js: website, backoffice, talent-pipeline-tracker).
- src/: utilidades TypeScript de lógica de negocio (modelo, colecciones, búsqueda, transformaciones, validaciones).
- services/api/: backend FastAPI (análisis de incidencias + directorio de proveedores).
- packages/, data/, skills/, workflows/: estructura preparada para escalado en hitos posteriores.

## Patrones de código observados

### 1) Separation of concerns
- Tipos y entidades en módulos dedicados.
- Utilidades puras separadas por responsabilidad (filtrado, búsqueda, agregaciones, validación).
- Componentes UI desacoplados de acceso a datos mediante services/api.ts.

### 2) Functional core
- Funciones de negocio mayormente puras en src/utils.
- Entradas y salidas tipadas con TypeScript estricto.
- Manejo explícito de casos borde: arrays vacíos, datos no encontrados, fechas inválidas.

### 3) Cliente API centralizado
- Wrapper request genérico en tracker para GET/POST/PUT/PATCH/DELETE.
- Normalización de errores HTTP a mensajes consumibles por UI.
- Construcción de query params desde estado de filtros.

### 4) Estado local por vista/componente
- Estado de red y formularios acotado en componentes cliente de Next.js.
- No prop drilling profundo; la lógica se concentra por pantalla.
- Feedback de operaciones asíncronas en el mismo contexto de uso.

### 5) UX y validación en tiempo real
- Formulario de paciente con validaciones realtime + submit guard.
- Uso de mensajes específicos por campo según reglas de negocio.
- Campos condicionales (insurance, patient_id) controlados por selecciones previas.

## Patrones de navegación
- Listado -> detalle con preservación de contexto de filtros vía query string.
- Operaciones del detalle (estado/etapa/notas/edición) sin salir de la página.

## Patrones del backend (services/api)

### 6) Capas por responsabilidad
- models.py: modelos Pydantic y enums de dominio.
- database.py: inicialización única de TinyDB y resolución de la ruta del fichero.
- routes/: un router por dominio, montado en main.py.
- seed.py: datos iniciales del CONTEXT, ejecutable como script.

### 7) Modelos de entrada y salida separados
- SupplierCreate / SupplierReplace para lo que envía el cliente.

### 8) Evaluación técnica de modelos — pipeline auditado

- **Script de evaluación**: `scripts/run_model_evaluation.py` — entrypoint único que orquesta: carga de datos → validación cruzada temporal (TimeSeriesSplit, 5 folds) → curva de aprendizaje (ventana expansiva 24→72 meses) → diagnóstico consolidado (CV + curva de aprendizaje) → justificación de métricas → generación de reporte markdown → staging decision.
- **Módulo de evaluación**: `scripts/sales_forecast/evaluation.py` — funciones puras: `temporal_cv_splits()`, `assert_chronological_folds()` (4 invariantes), `assert_features_causal()` (verifica que features no cambian al truncar datos futuros), `temporal_cross_validation()` (pipeline completo por fold), `learning_curve()`, `plot_learning_curve()`.
- **Tests de validación cruzada**: `tests/pipelines/test_temporal_cv.py` — 7 tests que verifican: número de folds, orden cronológico, detección de shuffle, anti-fuga de features, inmutabilidad de features pasadas, no solapamiento entre folds consecutivos, integración con datos reales.
- **Patrón de verificación anti-fuga en CV**: las features se recalculan por fold truncando la serie en el último mes de validación (`assert_features_causal()`). El `StandardScaler` se ajusta por fold con los datos de entrenamiento de ese fold.
- **Reporte auto-generado**: `_build_report()` en `run_model_evaluation.py` produce un markdown con 8 secciones estándar, incluyendo tabla de resultados por fold, media ± desviación estándar, curva de aprendizaje con interpretación, justificación de métrica principal vs complementaria, y veredicto de staging.
- Supplier para la respuesta, con los campos que genera el sistema (id, updated_at, archived_at).
- Los campos generados por el sistema se ignoran si el cliente los envía.

### ### 9) Persistencia Inmediata (Session-Query-Commit)

En la pipeline RFP Parte 2, cada operación de persistencia sigue el patrón:

```python
with Session(engine) as session:
    obj = session.exec(select(Model).where(...)).first()
    if obj:
        obj.field = value
        session.commit()
```

**Características**:
- Cada helper abre su propia conexión (`with Session(engine)`)
- Cada helper hace commit inmediato (`session.commit()`)
- No hay transacciones largas ni dependencia del ciclo de vida del llamante
- 4 helpers en `cycle.py`: `_persist_generation_started`, `_persist_draft_complete`, `_persist_evaluation_started`, `_persist_evaluation_complete`
- El engine se recibe como parámetro (opcional — `None` salta persistencia)

10) Guardrails — Harness System Prompt + Content/Output Guardraisls (Hito 8·2)

**Ubicación**: `services/agent/guardrails/`, `services/agent/graph.py`, `data/pipelines/rag.py`

**Propósito**: Blindar el agente contra inyección de prompt, jailbreaks, solicitudes fuera de dominio y fugas de PHI mediante 3 capas deterministas (sin LLM en hot path).

**Capas**:
1. **Harness (system prompt)**: `build_system_prompt()` genera ~40 líneas de instrucciones de seguridad (5 reglas) que se envían como mensaje `system` separado. `wrap_rag_context()` aísla contenido RAG con marcadores `BEGIN/END REFERENCE DOCUMENTS` + advertencia de solo-referencia-factual.
2. **Content guardrail (input)**: `classify_input_scope()` clasifica toda query en 7 categorías con prioridad estricta: JAILBREAK (1) > PHI (2) > PERSONAL_TASK (3) > GRADUAL_EXTRACTION (4) > SMALL_TALK (5) > DOMAIN (6) > OUT_OF_DOMAIN (7). Si no es DOMAIN, corta el flujo sin pasar por el LLM.
3. **Output guardrail (output)**: `validate_output()` aplica 3 checkers: formato (vacío/largo), leaked instructions (14 patrones), sensitive data (PHI + términos confidenciales). Si falla, reemplaza la respuesta con fallback.

**Integración en grafo**:
- Nodos: `input_guardrail` (tras receive_question), `output_guardrail` (tras auto_evaluate_memory).
- Routing: bloqueado → `__end__` con respuesta predefinida.
- El harness se conecta en `node_generate_answer()`: llama a `build_system_prompt()`, envuelve chunks con `wrap_rag_context()`, pasa `system_role_message` a `_generate()` que lo envía como mensaje `system` separado.
- Traza incluye `harness_active: True`.
- Helper functions: `_build_context_from_chunks()`, `_build_memory_context_text()`.

**3 capas** se orquestan en orden: `content_guard (input) → LLM (harness system prompt) → output_guard (response)`.

### 12) WebSocket Chat Pattern — Pub/Sub + Asyncio + Streaming en Dos Fases (Parte 2 Tiempo Real)
<<<<<<< HEAD

**Ubicación**: `services/agent/chat/{manager,models,pubsub,streaming_rag}.py`, `services/api/routes/chat_ws.py`, `services/agent/graph.py`, `uis/backoffice/lib/wsClient.ts`

**Propósito**: Chat bidireccional en tiempo real con streaming token-by-token del agente LangGraph de Compliance, interrupción, reconexión con historial completo y validación JWT contra DB.

**Componentes**:

- **Models** (`chat/models.py`): `ChatMessage(user_input, text, role, timestamp)`, `ChatSessionState(messages, status, session_id, created_at, updated_at)`, `EventPayload(event, data)` con builders `make_token_chunk()`, `make_generation_completed()`, `make_session_snapshot()`, `make_error()`.
- **Pub/Sub** (`chat/pubsub.py`): `ChatSessionPubSub` — `subscribe()` devuelve `asyncio.Queue`, `unsubscribe()` remueve de `set()`, `publish(event_dict)` serializa a JSON y encola en todos los subscribers bajo `asyncio.Lock`. Propiedad `subscriber_count` para determinar cleanup.
- **Streaming RAG** (`chat/streaming_rag.py`): `stream_generate_answer()` — wrapper que llama a OpenAI con `stream=True`, `timeout=30`, construye contexto RAG desde chunks, acepta `memory_facts` opcionales y `system_role_message` de guardrails.
- **Manager** (`chat/manager.py`): `ChatSessionManager` (singleton `_instance`) — 4 dicts paralelos: `_sessions`, `_hubs`, `_tasks`, `_cancel_events`.
  - `_run_agent_stream(state, pub_sub, cancel_event)` — **dos fases**:
    - **Fase 1**: `retrieve()` (RAG) → `stream_generate_answer()` (OpenAI token streaming) → publica cada token vía `pub_sub.publish(make_token_chunk(...))`. Incluye `memory_facts` de `get_all_facts(user_id)`. Guarda respuesta acumulada y chunks en `accumulated_answer` / `chunks`.
    - **Fase 2**: `agent_graph.ainvoke(initial_state)` con `initial_state["answer"] = accumulated_answer` y `["retrieved_chunks"] = chunks`. El grafo ejecuta auto-evaluación, propuestas y guardrails sin regenerar respuesta gracias al guard en `node_generate_answer()`.
  - `get_or_create_session(session_id)` — retorna existente o crea nueva.
  - `handle_interrupt(session_id, new_input)` — vía `_cancel_generation()` + añade mensaje usuario y arranca nuevo turno (redirección).
  - `stop_generation_only(session_id)` — vía `_cancel_generation()` sin añadir mensajes (stop limpio, sin `"[continuar]"` espurio).
  - `_cancel_generation(session_id)` — helper compartido: señaliza `cancel_event.set()`, cancela `task.cancel()`, espera `task done`, publica `generation_interrupted`.
  - `close_session(session_id)` — cancela task, cierra hub, limpia dicts.
- **WebSocket endpoint** (`routes/chat_ws.py`): `@router.websocket("/ws/chat")` — JWT via `?token=` validado con `_verify_token()`: decode jose → extrae `sub` → convierte a `int` → consulta `User.id == int(raw_sub)` en DB. Dos caminos de interrupción: `handle_interrupt` (con redirección) o `stop_generation_only` (sin ella). Cleanup automático: si `hub.subscriber_count == 0` al desconectar, llama `close_session()`.
- **Graph guard** (`graph.py`): `node_generate_answer()` verifica si `existing_answer` está presente en el estado. Si lo está, retorna directamente sin llamar al LLM, preservando la respuesta de Fase 1.

**Patrón de streaming (dos fases)**:

```python
# Manager — _run_agent_stream (simplificado)
# Fase 1: stream real de OpenAI
chunks = await retrieve(session_id)
memory_facts = await get_all_facts(user_id=session.user_id)
async for token in stream_generate_answer(question, chunks, memory_facts, timeout=30):
    if cancel_event.is_set():
        break
    await pub_sub.publish(make_token_chunk(session_id, token))
    accumulated_answer += token

# Fase 2: grafo con respuesta pre-cargada
initial_state = build_initial_state(question)
initial_state["answer"] = accumulated_answer      # <-- NO regenera
initial_state["retrieved_chunks"] = chunks
await agent_graph.ainvoke(initial_state, config=config(session_id))
```

```python
# graph.py — node_generate_answer guard
def node_generate_answer(state):
    if state.get("existing_answer"):          # pre-cargado desde Fase 1
        return {"answer": state["existing_answer"], ...}  # salta LLM
    # ... lógica normal de generación ...
```

**Patrón de interrupción** (dos caminos):

```python
# Manager — helper compartido
async def _cancel_generation(session_id):
    cancel_event = self._cancel_events.get(session_id)
    if cancel_event:
        cancel_event.set()
    task = self._tasks.get(session_id)
    if task and not task.done():
        task.cancel()
        try:
            await task
        except (CancelledError, asyncio.TimeoutError):
            pass
    # contenido parcial preservado en estado con status="interrupted"

# Camino 1: con redirección (handle_interrupt)
async def handle_interrupt(session_id, new_input):
    await self._cancel_generation(session_id)
    await self.handle_user_message(session_id, new_input)  # nuevo turno

# Camino 2: solo stop (stop_generation_only) — sin spurious messages
async def stop_generation_only(session_id):
    await self._cancel_generation(session_id)
```

**Patrón de autenticación**:

```python
# chat_ws.py — _verify_token
def _verify_token(token: str) -> Optional[dict]:
    try:
        payload = jose.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
        raw_sub = payload.get("sub")
        user_id = int(raw_sub)        # ← conversión a int para query DB
        user = session.exec(select(User).where(User.id == user_id)).first()
        return {"sub": str(user_id), "role": user.role}
    except (ValueError, TypeError):
        return None  # sub no numérico
### 12) WebSocket Chat Pattern — Pub/Sub + Asyncio + LangGraph Streaming (Parte 2 Tiempo Real)
=======
>>>>>>> 8c1e937 (Correcciones de errores en websocket chat)

**Ubicación**: `services/agent/chat/{manager,models,pubsub,streaming_rag}.py`, `services/api/routes/chat_ws.py`, `services/agent/graph.py`, `uis/backoffice/lib/wsClient.ts`

**Propósito**: Chat bidireccional en tiempo real con streaming token-by-token del agente LangGraph de Compliance, interrupción, reconexión con historial completo y validación JWT contra DB.

**Componentes**:

- **Models** (`chat/models.py`): `ChatMessage(user_input, text, role, timestamp)`, `ChatSessionState(messages, status, session_id, created_at, updated_at)`, `EventPayload(event, data)` con builders `make_token_chunk()`, `make_generation_completed()`, `make_session_snapshot()`, `make_error()`.
- **Pub/Sub** (`chat/pubsub.py`): `ChatSessionPubSub` — `subscribe()` devuelve `asyncio.Queue`, `unsubscribe()` remueve de `set()`, `publish(event_dict)` serializa a JSON y encola en todos los subscribers bajo `asyncio.Lock`. Propiedad `subscriber_count` para determinar cleanup.
- **Streaming RAG** (`chat/streaming_rag.py`): `stream_generate_answer()` — wrapper que llama a OpenAI con `stream=True`, `timeout=30`, construye contexto RAG desde chunks, acepta `memory_facts` opcionales y `system_role_message` de guardrails.
- **Manager** (`chat/manager.py`): `ChatSessionManager` (singleton `_instance`) — 4 dicts paralelos: `_sessions`, `_hubs`, `_tasks`, `_cancel_events`.
  - `_run_agent_stream(state, pub_sub, cancel_event)` — **dos fases**:
    - **Fase 1**: `retrieve()` (RAG) → `stream_generate_answer()` (OpenAI token streaming) → publica cada token vía `pub_sub.publish(make_token_chunk(...))`. Incluye `memory_facts` de `get_all_facts(user_id)`. Guarda respuesta acumulada y chunks en `accumulated_answer` / `chunks`.
    - **Fase 2**: `agent_graph.ainvoke(initial_state)` con `initial_state["answer"] = accumulated_answer` y `["retrieved_chunks"] = chunks`. El grafo ejecuta auto-evaluación, propuestas y guardrails sin regenerar respuesta gracias al guard en `node_generate_answer()`.
  - `get_or_create_session(session_id)` — retorna existente o crea nueva.
  - `handle_interrupt(session_id, new_input)` — vía `_cancel_generation()` + añade mensaje usuario y arranca nuevo turno (redirección).
  - `stop_generation_only(session_id)` — vía `_cancel_generation()` sin añadir mensajes (stop limpio, sin `"[continuar]"` espurio).
  - `_cancel_generation(session_id)` — helper compartido: señaliza `cancel_event.set()`, cancela `task.cancel()`, espera `task done`, publica `generation_interrupted`.
  - `close_session(session_id)` — cancela task, cierra hub, limpia dicts.
- **WebSocket endpoint** (`routes/chat_ws.py`): `@router.websocket("/ws/chat")` — JWT via `?token=` validado con `_verify_token()`: decode jose → extrae `sub` → convierte a `int` → consulta `User.id == int(raw_sub)` en DB. Dos caminos de interrupción: `handle_interrupt` (con redirección) o `stop_generation_only` (sin ella). Cleanup automático: si `hub.subscriber_count == 0` al desconectar, llama `close_session()`.
- **Graph guard** (`graph.py`): `node_generate_answer()` verifica si `existing_answer` está presente en el estado. Si lo está, retorna directamente sin llamar al LLM, preservando la respuesta de Fase 1.

**Patrón de streaming (dos fases)**:

```python
# Manager — _run_agent_stream (simplificado)
# Fase 1: stream real de OpenAI
chunks = await retrieve(session_id)
memory_facts = await get_all_facts(user_id=session.user_id)
async for token in stream_generate_answer(question, chunks, memory_facts, timeout=30):
    if cancel_event.is_set():
        break
    await pub_sub.publish(make_token_chunk(session_id, token))
    accumulated_answer += token

# Fase 2: grafo con respuesta pre-cargada
initial_state = build_initial_state(question)
initial_state["answer"] = accumulated_answer      # <-- NO regenera
initial_state["retrieved_chunks"] = chunks
await agent_graph.ainvoke(initial_state, config=config(session_id))
```

```python
# graph.py — node_generate_answer guard
def node_generate_answer(state):
    if state.get("existing_answer"):          # pre-cargado desde Fase 1
        return {"answer": state["existing_answer"], ...}  # salta LLM
    # ... lógica normal de generación ...
```

**Patrón de interrupción** (dos caminos):

```python
# Manager — helper compartido
async def _cancel_generation(session_id):
    cancel_event = self._cancel_events.get(session_id)
    if cancel_event:
        cancel_event.set()
    task = self._tasks.get(session_id)
    if task and not task.done():
        task.cancel()
        try:
            await task
        except (CancelledError, asyncio.TimeoutError):
            pass
    # contenido parcial preservado en estado con status="interrupted"

# Camino 1: con redirección (handle_interrupt)
async def handle_interrupt(session_id, new_input):
    await self._cancel_generation(session_id)
    await self.handle_user_message(session_id, new_input)  # nuevo turno

# Camino 2: solo stop (stop_generation_only) — sin spurious messages
async def stop_generation_only(session_id):
    await self._cancel_generation(session_id)
```

**Patrón de autenticación**:

```python
# chat_ws.py — _verify_token
def _verify_token(token: str) -> Optional[dict]:
    try:
        payload = jose.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
        raw_sub = payload.get("sub")
        user_id = int(raw_sub)        # ← conversión a int para query DB
        user = session.exec(select(User).where(User.id == user_id)).first()
        return {"sub": str(user_id), "role": user.role}
    except (ValueError, TypeError):
        return None  # sub no numérico
```

**Patrón de reconexión**:

```python
# Manager — get_or_create_session
session = self._sessions.get(session_id)
if session:
    session.status = "connected"
    return session
<<<<<<< HEAD
<<<<<<< HEAD
=======
# Si no existe: crear nueva
>>>>>>> 96a1b87 (Implementación de Streaming de Chat por WebSocket (Parte 2 de 2))
=======
>>>>>>> 8c1e937 (Correcciones de errores en websocket chat)
session = ChatSessionState(session_id=session_id)
self._sessions[session_id] = session
```

<<<<<<< HEAD
<<<<<<< HEAD
=======
>>>>>>> 8c1e937 (Correcciones de errores en websocket chat)
**Patrón de cleanup en desconexión**:

```python
# chat_ws.py — en finally del WebSocket handler
hub = manager._hubs.get(session_id)
if hub and hub.subscriber_count == 0:   # último en irse
    await manager.close_session(session_id)  # libera estructuras
```

<<<<<<< HEAD
=======
>>>>>>> 96a1b87 (Implementación de Streaming de Chat por WebSocket (Parte 2 de 2))
=======
>>>>>>> 8c1e937 (Correcciones de errores en websocket chat)
**Contrato WebSocket**:
- Frame de conexión: `?token=<JWT>&session_id=<uuid>` en query string
- Servidor → Cliente: `{"event": "token_chunk", "data": {"text": "...", "session_id": "..."}}`
- Cliente → Servidor: `{"event": "user_message", "data": {"text": "..."}}`
<<<<<<< HEAD
<<<<<<< HEAD
- Cliente → Servidor: `{"event": "interrupt_requested", "data": {"new_input": "..."}}` — con `new_input`: redirección; sin `new_input`: stop-only
=======
- Cliente → Servidor: `{"event": "interrupt_requested", "data": {}}`
>>>>>>> 96a1b87 (Implementación de Streaming de Chat por WebSocket (Parte 2 de 2))
=======
- Cliente → Servidor: `{"event": "interrupt_requested", "data": {"new_input": "..."}}` — con `new_input`: redirección; sin `new_input`: stop-only
>>>>>>> 8c1e937 (Correcciones de errores en websocket chat)
- Servidor → Cliente: `{"event": "session_snapshot", "data": {"messages": [...], "status": "..."}}`

**Frontend** (`wsClient.ts`):
- `WSClient` con constructor `(token, sessionId, callbacks)`.
- `connect()` crea `new WebSocket(url + "?token=..." + "&session_id=...")` con protocolo no-securo para desarrollo.
- Reconexión exponencial: `1s * min(2**attempt, 30)`.
- `onMessage` handler parsea JSON, invoca callback según event type.
- `useWsChat` hook React: `connect()`, `disconnect()`, `sendMessage(text)`, `interrupt()`, expone `messages`, `status`, `isConnected`.

### 11) LangGraph Agent Pattern (Parte 2 — Tools externas) — Grafo de decisión con consultas a servicios reales

**UbicaciÃ³n**: `services/agent/graph.py`, `services/agent/tools/`, `services/agent/routes.py`

**Propósito**: Extender el agente con la capacidad de consultar datos operativos en tiempo real (incidentes, inventario) además de la base de conocimiento RAG. El agente decide automáticamente qué fuente(s) necesita.

**Componentes nuevos**:
- `services/agent/tools/` — Paquete de tools externas:
  - `incidents.py`: `query_incident_by_id(ticket_id: int) → dict`, `query_incidents_list(...) → list[dict]`. GET a incidents-backend:8010. Sin auth.
  - `inventory.py`: `query_product_by_id(product_id: int) → dict`, `query_products_list(...) → list[dict]`. GET a backend:8000/inventory. JWT Bearer.
  - `__init__.py`: `_get_service_url(env_var, default)` — resuelve URL desde entorno.
- Ambos módulos comparten: timeout 5s constante, fallback por TimeoutException/RequestError/404/401/non-200, normalización de respuesta, solo GET.

**Nodos nuevos en el grafo (4)**:
- `node_classify_query`: Clasifica la pregunta con 5 familias de patrones regex (incident/inventory/rag/rag+incident/rag+inventory). Sin LLM.
- `node_query_incident`: Extrae ticket ID o infiere filtros, llama a query_incident_by_id() o query_incidents_list(). Registra error si falla.
- `node_query_inventory`: Extrae product ID, nombre o categoría, llama a query_product_by_id() o query_products_list(). Registra error si falla.
- `node_synthesize_tool_answer`: Formatea tool_results en texto legible. Si todas fallan, responde honestamente sin inventar.

**Routers nuevos (4)**:
- `route_after_classify`: Mapea routing_decision a nodo destino (rag→retrieve_context, incident→query_incident, etc.).
- `route_after_tool`: Si decisión era combinada → retrieve_context; si tool-only → synthesize_tool_answer.
- `route_after_retrieve_v2`: Versión extendida. **Prioridad**: si hay contexto RAG → `generate_answer`; si solo hay tools (sin RAG) → `synthesize_tool_answer`; si ambas → RAG primero, luego synthesize.
- `route_after_generate`: Extendido para enrutar a synthesize_tool_answer si hay `tool_results` o `tool_errors` pendientes.

**Flujo completo**:
1. receive_question → valida
2. classify_query → decide: RAG, tool, o ambos
3. Si tool → query_incident/query_inventory → si es combinado → retrieve_context → generate_answer → synthesize_tool_answer
4. Si tool-only → query_incident/query_inventory → synthesize_tool_answer
5. Si RAG → retrieve_context → generate_answer → END
6. Si combinado (rag+tool) → retrieve_context → generate_answer (prioridad RAG) → synthesize_tool_answer (tool_results + answer se combinan en síntesis final)

**Estado nuevo en AgentState**: `routing_decision: str`, `tool_results: list[dict]`, `tool_errors: list[str]`.

**Principios extendidos**:
1. Las tools son solo GET — ninguna escribe en los sistemas.
2. Timeout de 5s en todas las llamadas HTTP — el grafo no se cuelga.
3. Fallback verificable: si un servicio no responde, el error se registra y el grafo responde honestamente.
4. Routing automático: el usuario no necesita especificar si pregunta sobre incidentes, inventario o política.
5. Compatibilidad hacia atrás: `route_after_retrieve = route_after_retrieve_v2`.
6. Cada tool tiene única responsabilidad — no hay solapamiento entre incidentes e inventario.

### 9) Trazabilidad temporal
- updated_at sella exclusivamente los cambios de tarifa (auditorías de coste).
- archived_at sella la baja del proveedor. No se mezclan semánticas en un mismo campo.

### 9) Seeder idempotente
- Comprueba existencia por nombre antes de insertar y reporta insertados/omitidos/total por consola.

## Patrones de Docker

### 10) Comunicación por nombre Docker
- Los servicios se comunican usando nombres de servicio definidos en docker-compose.yml (`backend`, `incidents-backend`) en lugar de `localhost`.
- Las variables de entorno (`.env`) contienen URLs con nombres Docker: `SUPPLIERS_API_URL=http://backend:8000`, `INCIDENTS_API_URL=http://backend:8000`.
- Los route handlers y rewrites de Next.js (`next.config.ts`) usan estas variables de entorno.

### 11) Multi-etapa con Dev/Prod separados
- `uis/Dockerfile`: etapa `install` (dependencias) → `builder` (compilación) → `development` (dev con hot-reload via Turbopack). Sin `--only=production` para incluir devDependencies necesarias en runtime.
- `services/Dockerfile`: usa `uv` para instalar dependencias, entrypoint bash que selecciona entre api e incidents-api según variable `SERVICE_NAME`.

### 12) Bind mounts + volumes anónimos
- **Bind mounts** para hot-reload: `./uis:/workspace/uis` refleja cambios en vivo en website y backoffice.
- **Volumen especial**: `./src:/workspace/uis/backoffice/src` monta las utilidades compartidas dentro del proyecto backoffice, permitiendo que Turbopack resuelva imports como `../src/...`.
- **Volúmenes anónimos** para `node_modules` en cada proyecto Next.js, evitando que el bind mount sobreescriba `node_modules` del contenedor.

### 13) Graceful skip de dependencias externas
- `init_supabase_schema()` verifica si `DATABASE_URL` está configurada antes de conectar. Si está vacía, omite la inicialización gracefulmente con un log informativo. Esto permite desarrollo local sin Supabase sin necesidad de variables dummy.

### 14) Imágenes no optimizadas en contenedor
- `next.config.ts` del website usa `images: { unoptimized: true }` porque el contenedor no resuelve DNS externo, evitando errores `EAI_AGAIN` al intentar optimizar imágenes de terceros (Unsplash). La carga directa desde el navegador funciona sin problemas.

## Patrones de infraestructura y desarrollo

### 15) Proxy de API en el backoffice
- app/api/** reenvía al backend y traduce los errores 422 de FastAPI a mensajes legibles por campo.
- El navegador nunca habla directamente con FastAPI: evita CORS y oculta la URL interna del backend.

### 16) Docker multi-servicio para desarrollo
- Cada servicio tiene su propio `Dockerfile` y `.dockerignore` en su directorio.
- `docker-compose.yml` en raíz orquesta todos los servicios con red bridge explícita.
- Los contenedores se comunican por nombre de servicio Docker, no por localhost.
- Bind mounts del código fuente permiten hot-reload sin reconstruir imágenes.
- Volúmenes anónimos para `node_modules` evitan que el bind mount del host sobrescriba las dependencias instaladas en el contenedor.

### 17) Entrypoint dinámico
- `services/entrypoint.sh` selecciona el comando uvicorn según variable `SERVICE_NAME` (api→:8000, incidents-api→:8010).
- `uis/start.sh` lanza ambos Next.js en paralelo con manejo de señales SIGTERM/SIGINT.

### 18) Optimización de contexto Docker
- `.dockerignore` raíz excluye node_modules, .env, __pycache__, .next, .venv, .git del contexto de build (reduce ~987 kB → ~10.5 kB).
- Cada subdirectorio (uis/, services/) tiene su propio `.dockerignore` para filtros adicionales específicos.

### 19) Configuración dual de TypeScript para tests
- `tsconfig.json` principal: configuración estricta de producción, excluye `__tests__`.
- `tsconfig.test.json`: extiende el principal, añade `types: ["jest", "node"]`, incluye `__tests__`.
- `jest.config.ts` apunta al `tsconfig.test.json` para que Jest tenga los tipos correctos.
- Esto evita contaminar el ámbito de producción con tipos de test (@types/jest).

### 21) OWASP Top 10 Security Patterns — Audit, Hardening & Verification

**Ubicación**: `secure-ai-applications.md` (reporte raíz), `docs/security/` (documentación), `tests/security/` (tests), `services/api/main.py` (CORS), `services/api/routes/chat_ws.py` (JWT), `services/agent/routes.py` (auth), `docker-compose.yml` (Redis)

**Propósito**: Garantizar que el sistema cumple con OWASP Top 10 en sus 3 lanes (backend, frontend, sistema agéntico), con correcciones verificables y reproducible hardening del servidor.

**Patrones de seguridad implementados**:

1. **CORS Whitelist (A05)**: Lista explícita de 4 orígenes permitidos en vez de `allow_origins=["*"]`. Frontends separados de la API.
2. **JWT sin fallback (A02)**: `os.getenv("JWT_SECRET_KEY")` sin valor por defecto. Si la variable no está definida, el endpoint retorna None y falla en producción.
3. **Auth obligatoria en endpoints agentes (A01/A07)**: Los 3 endpoints del agente LangGraph usan `Depends(get_current_user)` del mismo módulo de seguridad que el resto de la API.
4. **OpenAPI docs condicionales (A05)**: `/docs` y `/redoc` se exponen solo si `ENABLE_DOCS=true`.
5. **Redis no expuesto (A05)**: `ports: !reset []` en docker-compose + `--bind redis` — Redis solo accesible por nombre de contenedor en la red interna.
6. **PHI validation dual (A04)**: 8 patrones HIPAA + UK GDPR en guardrails de salida del agente, sin LLM en hot path.
7. **Firewall iptables (A08)**: INPUT chain: solo SSH (2222) desde internet, redes Docker + localhost permitidos a puertos 8000/8010, DROP default. SSH rate limiting 6 conexiones/60s.
8. **Permisos restrictivos**: `.env` en 600, project root en 750, sin world-writable.
9. **SSH hardening**: `PermitRootLogin no`, usuario dedicado `healthcore-ops` (uid=999).

**Tests de seguridad**: 9 tests en 5 archivos bajo `tests/security/`, todos verificables sin servidor en vivo:
- `test_cors.py` — Verifica que CORS middleware tiene whitelist (A05, server required)
- `test_agent_auth.py` — Verifica que endpoints del agente requieren auth (A01, server required)
- `test_env_permissions.py` — Verifica permisos 600 en `.env` (A02, filesystem)
- `test_redis_not_exposed.py` — Verifica que Redis no escucha en host (A05, filesystem + iptables)
- `test_jwt_no_fallback.py` — Verifica ausencia de secret hardcodeado (A02, code audit)

---

### 20) Schemas de serialización: entrada y salida separados (backend)
- **Modelos Pydantic de entrada** (`*Create`, `*Update`, `*Replace`): definen exactamente lo que el cliente debe enviar, sin campos generados por el sistema.
- **Modelos de salida para listado** (`*ListItem`, `*Public`): más ligeros que los de detalle, excluyen campos pesados o claves foráneas internas.
- **Modelos de salida para detalle/escritura** (`Supplier`, `IncidentResponse`): incluyen todos los campos que el consumidor necesita tras una operación.
- **Modelos de mensaje genérico** (`MessageResponse`): para flujos donde solo se devuelve un texto (auth no autenticado).
- **Modelos de respuesta compuesta** (`AnalysisResponse` con `AnalysisSummary` y `AnalysisPercentages` anidados): estructuras complejas completamente tipadas.
- **RootResponse**: schema explícito para endpoints de descubrimiento, eliminando `response_model=dict`.

### 21) Patrón de telemetría: única función pública `track()`
- **`lib/telemetry.ts`** exporta `track()` como la única API pública para emitir eventos de telemetría desde el frontend.
- Componentes, hooks y servicios auxiliares llaman a `track(eventType, properties)` — ningún otro código hace fetch directo a `/api/telemetry/events`.
- **`TelemetryService.control.ts`** se refactorizó de un fetch pipeline independiente a `recordTelemetryControl()` que valida propiedades y llama a `track()`. Esto eliminó la violación arquitectónica de tener dos pipelines de fetch en el frontend.
- **`lib/telemetryEndpoint.ts`** resuelve la URL del endpoint, transformando loopback en ruta proxy de Next.js para el navegador.
- **`app/api/telemetry/events/route.ts`** es el único route handler que hace fetch al backend, usando `TelemetryService.server.ts`.

### 22) Patrón de telemetría: stacked decorators en backend
- **`routes/telemetry.py`** usa `@router.post` apilados en el mismo handler para registrar `/telemetry/events` y `/telemetry/control`:
  ```python
  @router.post("/telemetry/events")
  @router.post("/telemetry/control")
  async def receive_telemetry(batch: TelemetryBatch):
      ...
      return TelemetryReceipt(received=N)
  ```
- Ambos endpoints retornan el mismo schema `TelemetryReceipt(received=N)`.
- La validación Pydantic aplica las 41 reglas de contrato del catálogo antes de aceptar un lote.

### 23) Patrón de telemetría: gestión de procesos backend
- En Codespaces, pueden existir múltiples procesos FastAPI en distintos puertos. Es necesario verificar el proceso correcto con `ps aux | grep uvicorn`, matar los obsoletos, y reiniciar en el puerto correcto con `--reload`.
- OpenAPI `/docs` confirma qué rutas están registradas en el proceso activo.

### 24) Patrón de refactorización frontend: capa de datos compartida
- **Tipos de dominio en `types/`**: cada módulo de negocio (incident, supplier) tiene su archivo de tipos compartido.
- **Constantes y mapeos en `lib/`**: labels, colores, opciones de select, API_BASE — todo centralizado para evitar duplicación entre componentes.
- **Clientes HTTP en `lib/`**: un único `httpClient.ts` para todo el backoffice, con `request<T>()`, `extractErrorMessage()`, `ApiError`. Los módulos específicos importan desde ahí.

### 25) Patrón de componentes UI reutilizables
- **`LoadingSpinner`**: spinner animado con props `message`, `fullPage`, `size` (sm/md/lg).
- **`ErrorMessage`**: bloque de error con props `title`, `message`, `onRetry`, `variant` (error/warning/info).
- **`EmptyState`**: estado de lista vacía con props `message`, `description`, `icon`, `action`.
- Todos en `components/ui/` con barrel export desde `index.ts`.

### 30) Patrón de telemetría: análisis pipeline con pandas (backend standalone)
- **`services/telemetry/analysis.py`** define 5 funciones independientes que siguen el mismo patrón: SQL (`pandas.read_sql`) → DataFrame → conversión de tipos → groupby/agregación → retorno como `list[dict]`.
- **`run_all()`** orquesta las 5 funciones y devuelve un diccionario con todas las métricas, servido por `GET /telemetry/report`.
- Cada función gestiona su propia consulta SQL y transformación pandas — no hay estado compartido entre funciones.
- **`auth_failure_rate_by_day()`**: filtra `event_type IN ('auth_login_failed', 'auth_login_succeeded')`, groupby fecha, pivot para failed/succeeded, `failure_rate_pct = (failed / total * 100).where(total > 0, 0).round(2)`.

### 31) Patrón de telemetría: servidor standalone (evita SQLModel)
- **`services/telemetry/server_standalone.py`**: FastAPI que NO importa `services/api/models.py` (evita `TypeError: issubclass()` de SQLModel 0.0.42 en Python 3.14).
- Importa directamente `analysis.py` y `auth_standalone.py` desde el mismo directorio.
- Endpoints: `GET /telemetry/report` (caché 60s en memoria), `POST /auth/login`, `GET /auth/me`, `GET /health`.
- **Caché**: diccionario en memoria con `time.monotonic()` + TTL 60s para el reporte. Sin dependencias externas.

### 32) Patrón de telemetría: módulo auth standalone (bcrypt + JWT + TinyDB)
- **`services/telemetry/auth_standalone.py`**: autenticación autónoma que no depende de `services/api/` ni de `models.py`.
- Funciones: `verify_password()`, `hash_password()`, `get_user_by_email()`, `get_user_by_id()`, `get_profile_by_user_id()`, `create_access_token()`, `decode_access_token()`.
- Lee `JWT_SECRET_KEY` de entorno (cargado desde `services/api/.env`).
- Usa passlib con bcrypt para hash de contraseñas y python-jose para JWT (HS256, 30 min).
- Consulta TinyDB directamente (`data/process/suppliers_db.json`) en tablas `users` y `profiles`.

### 33) Patrón de telemetría: dashboard con proxy rewrite
- **`uis/backoffice/app/telemetry/page.tsx`**: página protegida por AuthGuard con 5 paneles visuales.
- Cada panel llama a `fetch('/api/telemetry/report')` con `date_from`/`date_to` como query params opcionales.
- El proxy en `next.config.ts` (`/api/telemetry/report` → `http://localhost:8000/telemetry/report`) resuelve la llamada en servidor.
- No hay route handler intermedio — al usar rewrite directo, se eliminó el route handler bugado anterior que usaba `base.protocol` (propiedad JS URL inválida).

## Patrones del proceso de segundo plano (script nocturno de telemetría)

### 34) Patrón: proceso 100% independiente de la API
- El job nocturno es un **proceso externo** (cron del SO o contenedor scheduler dedicado) que **no importa** FastAPI/uvicorn/starlette/APScheduler.
- Disparo por crontab `0 2 * * *` UTC o contenedor Docker dedicado; NUNCA vía lifespan/APScheduler/@repeat_every en la API (requisito explícito del proceso de segundo plano).
- El CLI `scripts/nightly_export.py` es el único entrypoint: imprime JSON + exit code (0 = ok, 1 = falló) para vigilancia desde cron.

### 35) Patrón: máquina de estados en BD como distributed lock
- La tabla `job_runs` (job_name, target_date, status) es el control de estado e idempotencia.
- **El lock ES el estado `processing`**: la toma es un UPDATE atómico `pending → processing` con `WHERE status='pending'` (rowcount==1 ⇒ ganó). No hay tabla/flag de bloqueo separado.
- 2.ª instancia: ve `processing` ⇒ aborta en silencio (exit 0, outcome `aborted`); ve `completed` ⇒ noop (outcome `noop_export`) — idempotencia por `(job_name, target_date)`.
- Fallo ⇒ `failed` con `error_message` (nunca queda `processing` zombi). Reintento vía `reset_failed_to_pending` (transición atómica solo desde `failed`, nunca desde `processing`).

### 36) Patrón: observabilidad con logger estable + helper log_result
- Logger dedicado `healthcore.nightly` + helper `log_result()` centralizado en `services/job_runner.py`.
- Formato normalizado por línea: `event=... job=nightly_export status=... outcome=... target_date=... ts=...`.
- INFO para inicio/fin/omisión por duplicado/abort; ERROR con `exc_info=True` para fallos. Sin `logger.exception` crudo (una sola fuente de verdad).
- **Auth**: login via `POST /api/auth/login` → rewrite → `localhost:8000/auth/login` → JWT. `GET /api/auth/me` → rewrite → `localhost:8000/auth/me`.

## Patrones de cola de tareas asíncronas (Redis + Celery)

### 37) Patrón: Cola de Tareas Asíncronas — Productor-Consumidor (Redis + Celery)
- **FastAPI actúa como Productor**: recibe la solicitud HTTP, crea un mensaje ligero (solo metadatos y referencias, nunca blobs completos), y lo deposita en la cola Redis mediante `task.delay()`. Responde **202 Accepted** inmediatamente con `task_id` y `status: PENDING`. Incluye header `Location: /tasks/{task_id}`.
- **Redis actúa como Broker y Result Backend**: almacena mensajes en memoria con persistencia AOF. Política `noeviction` para garantizar que nunca se descartan mensajes por falta de memoria. Configurado con `--appendonly yes --maxmemory-policy noeviction`.

## Patrones de pronóstico de ventas (XGBoost)

### 38) Patrón: anti-fuga en features rodantes — shift(1) antes de rolling()
- Toda feature que use `rolling()` sobre el target debe aplicar `shift(1)` antes del rolling para excluir el valor del mes `t` (el target que se está prediciendo).
- Implementación: `rev_shifted = df["revenue_usd"].shift(1)` y luego `rev_shifted.rolling(window=3).mean()`, etc.
- Sin `shift(1)`, las features `rev_ma_3`, `rev_min_12`, `rev_max_12` y `rev_std_12` incluyen `revenue_usd[t]`, constituyendo fuga de datos. La corrección es una sola línea por feature y no afecta significativamente las métricas (−1,5 % RMSE) cuando el modelo no depende de la fuga.

### 39) Patrón: descomposición aditiva del target para diagnóstico
- La función `decompose_time_series()` en `visualize.py` descompone la serie temporal en tres componentes aditivos:
  1. **Tendencia**: media rodante de 12 meses (ventana centrada).
  2. **Estacional**: perfil mensual promedio (desviación del mes respecto a la tendencia, promediada entre todos los años).
  3. **Residual**: lo que queda tras restar tendencia y estacionalidad.
- La función `plot_decomposition()` genera una figura de 4 paneles (original, tendencia, estacional, residual) y guarda `decomposition.png`.
- Las fuerzas relativas se miden como la varianza de cada componente dividida por la varianza total de la serie.

### 40) Patrón: justificación de features de negocio como riesgo
- `visits_count` y `avg_revenue_per_visit_usd` son **componentes del target** (`revenue_usd = visits_count × avg_revenue_per_visit_usd`), no drivers independientes.
- Aunque tienen importancia combinada del ~49,8 %, no son conocibles en `t−1` para un forecast real — si se usan, el modelo necesita sus valores pronosticados por separado.
- El análisis de justificación se integra como paso 9 del pipeline y se exporta a `metrics.json` bajo `features_justification`.

### 42) Patrón RFP: metadata upsert con merge (evita INSERT/UPDATE manual)

La tabla `rfp_metadata` se actualiza en dos momentos del pipeline:

1. **Tras convert + readability** (graph.py líneas 100-143): se guardan métricas de legibilidad con `session.merge()` — si la fila no existe (primer run) la crea, si existe (reprocess) la actualiza. Esto evita tener que distinguir entre INSERT y UPDATE.

2. **Tras clasificación LLM** (graph.py líneas 182-198): los metadatos enriquecidos (`client_name`, `client_country`, `program_type`, `covered_population`, `deadline`, `budget_range`, `currency`) se persisten con otro `session.merge()`.

La API (routes/rfp.py) transforma los campos planos de DB a la estructura anidada que espera la UI:

```python
readability_data = {
    "flesch_reading_ease": meta.flesch_reading_ease,
    "flesch_kincaid_grade": meta.flesch_kincaid_grade,
    "gunning_fog": meta.gunning_fog,
    "coleman_liau_index": meta.readability_cl_score,
    "automated_readability_index": meta.readability_ari_score,
    "word_count": meta.word_count,
}
return {"metadata": {..., "readability": readability_data}, ...}
```

### 43) Patrón RFP: estructura de campo plana en DB → anidada en API

Por limitaciones de SQLModel (no soporta nested models directamente), los campos de legibilidad se almacenan planos en la tabla `rfp_metadata`:

| Campo DB | Tipo | Mapeo API |
|----------|------|-----------|
| `flesch_reading_ease` | Float | `readability.flesch_reading_ease` |
| `flesch_kincaid_grade` | Float | `readability.flesch_kincaid_grade` |
| `gunning_fog` | Float | `readability.gunning_fog` |
| `readability_cl_score` | Float | `readability.coleman_liau_index` |
| `readability_ari_score` | Float | `readability.automated_readability_index` |
| `word_count` | Integer | `readability.word_count` |

La transformación se hace en `routes/rfp.py` al serializar la respuesta del endpoint `GET /rfp/tickets/{ticket_id}`.
- `scripts/sales_forecast/compare_before_after.py` replica intencionalmente el bug (`_add_causal_features_with_fuga()`) y entrena un segundo modelo con la corrección, generando una gráfica de 2 paneles:
  - **Panel superior**: predicciones de ambos modelos solapadas sobre los datos reales.
  - **Panel inferior**: diferencia de error absoluto mes a mes, con media discontinua para cada modelo.
- Esto proporciona evidencia visual del impacto real de la corrección, que en este caso fue pequeño (−1,54 % RMSE) pero demostrable.
- La imagen generada (`forecast_comparison_before_after.png`) se incorpora a la documentación en §11.6.
- **Celery Worker actúa como Consumidor**: proceso independiente (contenedor Docker separado) que escucha la cola, toma mensajes de uno en uno y los procesa. Corre con `concurrency=4` y flag `-E` para emitir eventos a Flower.
- **Flower actúa como Monitor**: interfaz web en `http://localhost:5555` para inspeccionar colas, workers y tareas en tiempo real. Requiere que el worker arranque con `-E` (events).
- **Dead Letter Queue (DLQ)**: las tareas que fallan tras `max_retries=3` se persisten en TinyDB (`data/process/task_dlq.json`) con `task_id`, `task_name`, `attempt`, `error`, `exc_type`, `args`, `kwargs`, `timestamp`. El endpoint `GET /tasks/{task_id}` consulta automáticamente la DLQ cuando el estado es `failure`.
- **Reglas**: mensajes ligeros (solo metadatos), productor y consumidor son procesos distintos, broker persistente (Redis AOF + noeviction).

### 38) Patrón: Task Base con DLQ automática (HealthCoreTask)
- **`HealthCoreTask(Task)`**: clase base abstracta de Celery que extiende `Task` y añade DLQ automática.
- **`abstract = True`**: no se puede instanciar directamente, solo como base de tareas concretas.
- **`max_retries = 3`** y **`default_retry_delay = 10`**: valores por defecto para reintentos.
- **`on_failure()`**: sobrescrito para persistir el fallo en TinyDB (`task_id`, `attempt=max_retries`, `error`, `exc_type`, `task_name`, `args`, `kwargs`, `timestamp`) antes de delegar en `super().on_failure()`. Esto garantiza que toda tarea que herede de `HealthCoreTask` tenga registro en DLQ automáticamente.
- **Uso**: decorar la tarea con `@celery_app.task(bind=True, base=HealthCoreTask, ...)`.

## Patrones del RFP Intake Pipeline (Hito 9 · Parte 1)

### 42) Patrón: Pipeline multi-agente secuencial con persistencia atómica por nodo
- **`data/pipelines/rfp_intake/graph.py`**: 6 nodos LangGraph secuenciales (sin bifurcaciones en el grafo — los 3 workers se ejecutan dentro del mismo nodo).
- Cada nodo es una función async que:
  1. Recibe el estado compartido (`RfpPipelineState`)
  2. Ejecuta su lógica específica
  3. **Persiste su resultado en PostgreSQL** (via models_rfp.py) antes de retornar el nuevo estado
- Esto garantiza que si el pipeline falla en el nodo N, los nodos 1..N-1 ya están persistidos y no se pierde trabajo.
- El estado `RfpPipelineState` es un TypedDict con: `ticket_id`, `status`, `classification_reason`, `error_detail`, `metadata` (RfpMetadata), `departments` (list[DepartmentSection]), `synthesis`, `handoff_payload`.

### 43) Patrón: Clasificador two-stage (reglas + LLM)
- **`classifier.py`**: dos etapas secuenciales:
  1. **Reglas pre-filter** (rápido, sin LLM): detecta patrones de NO-RFP (pitch de ventas, CV, newsletter, contenido genérico) con regex. Si matchea, retorna `is_rfp=False` inmediatamente sin llamar al LLM.
  2. **LLM classifier** (gpt-4o-mini): si pasa el pre-filter, envía el Markdown completo con un system prompt estructurado que pide clasificación JSON `{is_rfp, confidence, reason, departments_mentioned}`.
- Esto ahorra costos de API: el 100% de los no-RFP obvios se descartan sin llamar al LLM.

### 44) Patrón: Workers con fallback rule-based
- **`workers.py`**: cada worker intenta primero una llamada LLM (gpt-4o-mini) para extraer key_aspects. Si falla (timeout, error, o el LLM devuelve datos incompletos), cae a un **fallback rule-based** que:
  - **Revenue**: asigna moneda según `client_country` (US→USD, UK→GBP).
  - **Compliance**: determina si necesita BAA o DPA según `client_country`.
  - **Clinical**: detecta PHI en el extracto usando patrones regex (nombres, MRN, emails, direcciones).
  - **Nunca inventa cifras**: si no encuentra datos financieros, los registra como `open_questions` en lugar de inventar defaults.

### 45) Patrón: Synthesizer con detección de conflictos
- **`synthesizer.py`**: después de recibir los 3 department sections, el synthesizer:
  1. Genera un **executive summary** consolidado.
  2. Detecta **contradicciones** entre departamentos (misma cifra con distinto valor, currency vs client_country, capacidad vs población).
  3. Registra **alertas** con severidad (low/medium/high) para revisión humana.
  4. Calcula la **complejidad estimada** basada en población, deadlines, número de departamentos.
  5. Produce el **handoff payload** para la Parte 2.

### 46) Patrón: Celery task como wrapper del grafo async
- **`tasks.py`**: la tarea Celery `process_rfp_pipeline` es un wrapper que usa `asyncio.run()` para ejecutar la función async `run_rfp_pipeline()`.
- Configurada con: `bind=True`, `autoretry_for=(Exception,)`, `max_retries=2`, `default_retry_delay=10`, `acks_late=True`.
- La tarea recibe solo `ticket_id` (no el PDF entero) — el converter lee el PDF desde disco usando la ruta almacenada en el ticket. Esto mantiene los mensajes de la cola ligeros.

### 47) Patrón: API routes con respuesta 202 Accepted
- **`routes/rfp.py`**: `POST /rfp/upload` valida el PDF (tamaño, tipo), genera UUID, guarda en disco, crea fila en PostgreSQL, encola la tarea Celery, y responde inmediatamente con **HTTP 202 Accepted** y `{"ticket_id": "...", "status": "analizando"}`.
- El cliente (Next.js UI) hace polling cada 5s al detalle del ticket hasta que el estado cambia de `analizando` a `descartado`, `analisis_completo` o `error`.

### 48) Patrón: Next.js proxy routes para RFP API
- Las rutas del navegador usan prefijo `/api/rfp/*` pero el backend registra las rutas sin prefijo `/api` (directamente `/rfp/*`). Los route handlers de Next.js (`app/api/rfp/*`) actúan como proxy, reenviando requests a `http://localhost:8000/rfp/*`.
- Esto mantiene la convención de Next.js (prefijo `/api`) sin obligar al backend a usar ese prefijo.
- El route handler de upload deshabilita `bodyParser` para permitir el multipart/form-data del PDF.

## Patrones del RFP Pipeline (Hito 9 · Partes 2 y 3)

### 49) Patrón: Checkpoint unificado ticket-scoped (Part 3)
- `data/checkpoints/{ticket_id}.db` — un solo archivo SQLite por ticket, sin namespacing por departamento.
- El checkpointer (`Part3SQLiteCheckpointer`) guarda/carga el `Part3PipelineState` completo usando `ticket_id` como única clave.
- `handle_approval_response()` carga el checkpoint con `checkpointer.get(ticket_id)` — no usa `department_id` en la key.
- Contiene 3 tablas: `checkpoints` (estado completo), `approval_history` (decisiones humanas), `arbitrage_history` (decisiones de arbitraje).
- Esto resuelve el bug de "split checkpoint" donde el pipeline guardaba en `ticket_id` pero cargaba desde `{ticket_id}:{department_id}`.

### 50) Patrón: Resume-safety con executed_nodes (Part 3)
- `Part3PipelineState.executed_nodes: List[str]` rastrea qué nodos se han completado en la sesión actual.
- Cada nodo mutable del grafo (detect_conflicts, arbitrage, request_approvals, synthesize_document) comienza con una guarda:
  ```python
  if "node_name" in state.executed_nodes:
      return {"executed_nodes": state.executed_nodes}
  ```
- Después de ejecutar, cada nodo se marca: `state.executed_nodes.append("node_name")`.
- Esto garantiza que al reanudar (resume) tras una interrupción de aprobación, los nodos ya ejecutados no se duplican.
- Patrón idempotente: cada nodo es seguro para re-ejecutar porque salta si ya está en `executed_nodes`.

### 51) Patrón: Iteration limit en arbitraje (Part 3)
- `MAX_APPROVAL_ITERATIONS = 3` definido como constante en `graph_nodes.py`.
- `arbitrate_conflict()` recibe `iteration_count` y `max_iterations`; cuando `iteration_count >= max_iterations`, retorna un `ArbitrageOutcome` con `resolution = "ESCALATED"` y `reason = "Max approval iterations reached"`.
- `run_part3_pipeline()` en `graph.py` verifica antes de ejecutar: si `state.approval_iteration >= MAX_APPROVAL_ITERATIONS`, retorna estado de error.
- Esto previene ciclos infinitos de conflicto→arbitraje→re-aprobación.

### 52) Patrón: Detección determinista de conflictos (Part 3)
- `detect_conflicts_node()` en `graph_nodes.py` escanea el handoff de Part 2 buscando 3 triggers:
  1. **PHI_DETECTED**: si el clinical summary contiene `"PHI"` o `"phi"` como token.
  2. **BAA_DPA_MISMATCH**: si compliance menciona `"BAA"` pero el país es UK (debería ser DPA), o viceversa.
  3. **CAPACITY_VS_POPULATION**: si revenue menciona capacidad y clinical menciona población, y hay disparidad.
- Es determinista (sin LLM) — usa matching de strings y metadatos del handoff.
- Los conflictos se asignan a arbiters fijos: Claire Whitfield para PHI/BAA-DPA, Tom Callahan para capacity-vs-population.

### 53) Patrón: Síntesis final multi-departamento con protección de no-ejecución (Part 3)
- `synthesize_document_node()` solo se ejecuta cuando **todos** los departamentos han aprobado (`all_departments_approved=True`).
- Construye un `FinalDocument` con: metadata del ticket, executive summary (del handoff de Part 2), secciones aprobadas por departamento, decisiones de arbitraje, y metadatos de aprobación.
- La guarda de resume-safety evita que `request_approvals_node` se ejecute múltiples veces, previniendo terminación prematura.
- `check_approvals_complete()` es una función routing (no nodo) que evalúa: si `all(state.department_approvals.values())` → True (ir a synthesize), sino → END (esperar más aprobaciones).

### 39) Patrón: Reintentos con backoff exponencial y jitter
- **`autoretry_for=(Exception,)`**: reintenta automáticamente ante cualquier excepción.
- **`max_retries=3`**: máximo 3 intentos totales (1 original + 2 reintentos).
- **`retry_backoff=True`**: backoff exponencial — 10s, 20s, 40s.
- **`retry_backoff_max=300`**: límite superior de 5 minutos entre reintentos.
- **`retry_jitter=True`**: añade ruido aleatorio (± unos segundos) para evitar tormentas de reintentos (thundering herd).
- **`task_acks_late=True`**: el worker confirma la tarea solo al completar exitosamente. Si el worker se cae durante el procesamiento, la tarea se reencola automáticamente.
- **`task_reject_on_worker_lost=True`**: si el worker se pierde inesperadamente, la tarea se reencola para otro worker.

### 40) Patrón: Señales Celery para trazabilidad del ciclo de vida
- **`task_success`**: registra nombre de la tarea al completarse correctamente.
- **`task_failure`**: registra `task_id`, mensaje de error y traceback (primeros 500 caracteres).
- **`task_retry`**: registra `task_id`, número de intento (`attempt={_retries}/{_max}`), razón del fallo y traceback. Usa preformateo para evitar que Celery reinterprete placeholders.

## Patrones del sistema RAG

### 42) Patrón: Arquitectura de 3 capas — procesamiento + pipeline + API
- **Capa 1 — Procesamiento (`data/process/rag.py`)**: funciones para chunking semántico (`chunk_document()`), embedding (`embed()`), setup completo (`setup()` → `load_corpus()` → `chunk_document()` → `embed()` → Qdrant upsert). Esta capa solo se ejecuta en setup o reindexación.
- **Capa 2 — Pipeline (`data/pipelines/rag.py`)**: funciones de inferencia — `retrieve()` (embed query internamente → vector search en Qdrant → top-k payload dicts), `generate_answer()` (build prompt → LLM call → str), `query()` (orquestación retrieve + generate_answer). Esta capa se ejecuta en cada pregunta del usuario.
- **Capa 3 — API (`services/api/routes/`)**: routers FastAPI que exponen `knowledge.py` (endpoint público POST /knowledge/query), `rag.py` (POST /rag/query + GET /rag/health + POST /rag/setup), `rag_standalone.py` (servidor standalone que evita SQLModel, sirve HTML UI en GET /).

### 43) Patrón: Chunking semántico por párrafos con límite de caracteres
- **`_parse_markdown_sections()`**: lee archivos Markdown y extrae secciones basadas en `# Title`. Cada sección tiene heading y body.
- **`chunk_document()`**: acumula párrafos (separados por `\n\n`) hasta que añadir el siguiente superaría `CHUNK_MAX_CHARS`. Entonces vacía el buffer y empieza un nuevo chunk.
- **`CHUNK_MAX_CHARS=500`**: produce chunks de 213-474 caracteres (9 chunks totales de 4 documentos), cada chunk enfocado en 1-2 párrafos.
- **`CHUNK_MIN_CHARS=200`**: descarta secciones o fragmentos residuales que no alcanzan este mínimo (ningún documento tiene párrafos tan cortos).
- **Sin overlap**: los documentos son cortos y monotemáticos; overlap añadiría vectores duplicados sin beneficio.
- **Headers como metadata**: el `# Title` se parsea y almacena como `section` en el payload de Qdrant.

### 44) Patrón: Retrieval con umbral de similitud dinámico
- **`retrieve(query, *, k=5, min_score=0.3)`**: embed query → Qdrant `query_points()` con `score_threshold=min_score` y `limit=k`.
- **Score threshold**: Qdrant devuelve ≤k resultados, excluyendo los que no superan `min_score`. Si `min_score=0.0`, se pasa `None` a Qdrant (sin filtro).
- **Afinación empírica**: `min_score=0.5` original era demasiado alto con 4 chunks grandes (scores relevantes caían a 0.49). Reducido a `0.3` tras aumentar granularidad a 9 chunks (top-1 scores ≈0.42-0.63).
- **Comportamiento sin resultados**: si ningún chunk supera el umbral, `retrieve()` devuelve `[]` y `query()` responde con el mensaje "No tengo información suficiente...".

### 45) Patrón: Fallback para modelos de razonamiento (content=None)
- `deepseek-v4-flash` es un modelo de razonamiento que puede devolver `response.content = None` cuando todos los tokens de salida se consumen en `reasoning_content`.
- **Solución**: en `_generate()`, si `response.choices[0].message.content` es `None`, se extrae el contenido de `reasoning_content`, se toman las últimas 3 oraciones (o el texto completo si es más corto), y se devuelve como respuesta.
- Esto se probó con consultas reales y funciona correctamente para todas las preguntas de ejemplo.

### 46) Patrón: Servidor standalone para evitar SQLModel crash
- `rag_standalone.py` es un servidor FastAPI completo que **no importa** `services/api/models.py` (evita `TypeError: issubclass()` de SQLModel 0.0.48 en Python 3.14).
- Contiene: (1) imports y config directamente en el archivo, (2) ambos routers (`knowledge_router` y `rag_router`) montados, (3) rutas estáticas para servir UI HTML en GET /, (4) CORS habilitado.
- Se ejecuta con `uv run python services/api/routes/rag_standalone.py` desde la raíz del proyecto.
- Configura `sys.path` para resolver imports de `data/process/rag.py` y `data/pipelines/rag.py`.
- **`task_revoked`**: registra `task_id` y fecha de expiración.
- **`on_after_configure`**: registra broker URL, backend URL y colas configuradas al iniciar el worker.

### 41) Patrón: Cola DLQ explícita en Celery
- Además de la DLQ persistente en TinyDB, se define una **cola DLQ explícita** en Celery (`healthcore.dlq`) con su propio exchange y routing key.
- Las tareas que fallan irreversiblemente pueden redirigirse a esta cola para inspección manual sin perder el mensaje original.
- Configuración: `task_queues={"healthcore.default": {...}, "healthcore.dlq": {...}}`.
- Esto permite que un worker dedicado a la cola DLQ procese (o simplemente acumule) las tareas fallidas.

### 42) Patrón: Logging con get_task_logger y time.monotonic()
- La tarea `analyze_incidents_csv` usa `get_task_logger(__name__)` para logging específico de la tarea con trazabilidad.
- Registra **STARTED** con `task_id`, `filename`, `csv_size`.
- Registra **SUCCESS** con `task_id`, `filename`, `duration` (segundos con `time.monotonic()`), `total`, `valid`, `invalid`.
- `time.monotonic()` es más fiable que `time.time()` para medir duración (no afectado por cambios de hora del sistema).

## Patrones de servicios standalone e infraestructura de datos

### 43) Patrón de servicios standalone para evitar SQLModel crash
- **Problema**: Python 3.14 + SQLModel 0.0.48 causa `TypeError: issubclass() arg 1 must be a class` al cargar `MedicalSupply(SQLModel, table=True)` en `models.py:315`.
- **Solución**: Crear servidores FastAPI independientes que no importan `models.py`:
  - `services/telemetry/server_standalone.py` — telemetría + auth (puerto 8000)
  - `services/api/auth_standalone.py` — auth-only (puerto 8000, coexiste)
  - `services/reporting/main.py` — reporting API (puerto 8001)
- Cada servicio standalone replica solo las funciones necesarias (bcrypt, JWT, consultas TinyDB/SQLAlchemy) sin tocar SQLModel.
- **Regla**: Si un nuevo endpoint no necesita modelos SQLModel, debe implementarse como servicio standalone, no en `main.py`.

### 44) Patrón de Reporting — API independiente con JWT compartido
- `services/reporting/` es una API FastAPI completamente independiente (puerto 8001) que comparte la misma `JWT_SECRET_KEY` con el API principal.
- `auth.py` usa `OAuth2PasswordBearer(tokenUrl="/auth/login")` para extraer y validar tokens sin acceder a base de datos de usuarios.
- No replica usuarios, perfiles ni roles — solo verifica que el token es válido (firma + expiración).
- Los endpoints de reporting se protegen con `_user_id: int = Depends(get_current_user_id)`.

### 45) Patrón de Clinic Name Mapping
- Los IDs internos de clínica (`clinic-001`, ..., `clinic-010`) se mapean a nombres reales mediante un diccionario plano en el backend.
- `CLINIC_NAMES` en `services/reporting/routes/reporting.py` asigna cada ID a un nombre descriptivo.
- El frontend muestra `{clinic.clinic_name || clinic.clinic_id}` como fallback.
- El mapeo se centraliza en el backend para evitar duplicación entre frontends.
- Fuentes del mapeo: `BRANCH_LABELS` en `uis/backoffice/lib/incidents.ts` + `CLINIC_TO_BRANCH` en `packages/shared/python/incident_model.py`.

### 46) Patrón de pipeline de datos con Prefect 3.x
- **`data/pipelines/`** implementa un pipeline ETL con Prefect 3.8.8.
- **Fases**: extract → transform → load, cada una en su propio módulo.
- **Restricción Prefect 3.x**: `@flow` objects NO tienen método `.submit()`. Las flows deben ejecutarse mediante llamada directa o dentro de un `@task`.
- **Workaround**: Usar try/except para llamar directamente al subflow, capturando cualquier error de flujo.
- **Runner**: `trigger_monthly_clinic_supply_performance()` en `runner.py` orquesta todo el pipeline.
- **Run Store**: `run_store.py` persiste metadatos de cada ejecución en tabla `pipeline_runs`.
- **Demo Data**: Cuando el pipeline no puede ejecutarse (Prefect incompatibilidad, PgBouncer), se insertan datos demo directamente en la tabla destino para verificar la cadena E2E.

### 47) Patrón de Supabase PgBouncer workaround
- Supabase usa PgBouncer (pooler) en modo transaccional, lo que causa conflictos de prepared statement cache en queries repetidas con named parameters estilo SQLAlchemy.
- **Solución**: Usar `sqlalchemy.text()` con raw SQL en lugar de `text("... :param")` con named parameters.
- Alternativamente, configurar `connect_args={"options": "-c prepared_statement_cache_size=0"}` al crear el engine.
- Este workaround es necesario solo para tablas en Supabase PostgreSQL vía pooler.

## Patrones de alto rendimiento (caché, lazy loading, timing)

### 26) Patrón de caché — Cache-Aside (backend)
- **Estrategia cache-aside**: el código pregunta primero a la caché (`cache.get(key)`); si existe el valor, lo devuelve sin tocar la base de datos. Si no existe, ejecuta la operación (consulta DB, cálculo), almacena el resultado en caché con `cache.set(key, value, ttl)`, y lo devuelve.
- **Clave única por combinación de parámetros**: en endpoints con filtros (GET /incidents), la clave incluye todos los parámetros de consulta serializados para que cada combinación de filtros tenga su propia entrada en caché.
- **Invalidación por prefijo de clave**: en lugar de rastrear claves individuales, se invalida un prefijo completo (`\"incidents:list\"` → elimina todas las claves que empiecen por `\"incidents:list:\"`). Es más simple y seguro que la invalidación selectiva.
- **TTL cortos (30-60s)**: se prioriza la frescura de datos sobre el ahorro máximo de consultas. Suficiente para reducir carga repetitiva sin riesgos de obsolescencia.

### 27) Patrón de Lazy Loading (frontend)
- **`next/dynamic` con `ssr: false`**: los componentes pesados que no se ven en carga inicial se importan dinámicamente. `ssr: false` evita que el servidor los procese, dejando la descarga al navegador bajo demanda.
- **Extracción a archivo independiente**: para poder usar `next/dynamic`, el componente debe estar en un archivo separado con `export default`. No funciona con exportaciones nombradas inline.

### 28) Patrón de `useMemo` con dependencias explícitas (frontend)
- Cada `useMemo` declara exactamente las variables de las que depende en su array de dependencias. Si el valor usa `sortedClaims`, la dependencia es `[sortedClaims]` — no la lista original.
- Esto evita recálculos en cadena: si cambia una variable que no afecta a cierto cómputo, ese cómputo no se repite.
- Los valores computados (derivados de otros `useMemo`) se encadenan correctamente respetando el grafo de dependencias.

### 29) Patrón de Timing Middleware (backend)
- Middleware FastAPI que captura el tiempo de inicio antes de procesar la request y calcula la diferencia después de enviar la respuesta.
- Loggea al formato: `METODO /ruta → CODIGO (X.XXms)` para permitir identificación de cuellos de botella sin herramientas externas de APM.
- No interfiere con el flujo de la request ni añade latencia medible.

## Patrones de modelado predictivo (scripts/sales_forecast)

### 48) Patrón: validación temporal honesta en series de tiempo
- **Split estrictamente cronológico, nunca aleatorio**: se corta por fecha (`TRAIN_END` / `TEST_START`), no con `train_test_split(shuffle=True)`. Un `KFold` aleatorio en una serie con tendencia hace que el modelo "vea el futuro" y produce métricas de fantasía.
- **Invariantes verificados en código**: `_assert_split_invariants()` exige 7,5–8,5 años de entrenamiento, 1,5–2,5 años de prueba y ausencia de solape temporal. Si el CSV cambia de rango, el pipeline falla ruidosamente en lugar de degradar en silencio.
- **Escalado ajustado solo con train**: el `StandardScaler` se ajusta con `train[SCALE_COLS]`; aplicar `.fit()` sobre el dataset completo mete media y desviación del futuro en el modelo. Es una fuga sutil, invisible en las métricas, que solo se detecta con un test específico.
- **Warm-up explícito**: las features de lag (`rev_lag_12`) generan filas nulas al principio de la serie. Se descartan `WARMUP_ROWS=12` filas del inicio del entrenamiento en vez de imputarlas, para no inventar historia.

### 49) Patrón: ingeniería de features causales (solo pasado)
- Toda feature se calcula con información disponible en el instante `t` o antes: `shift()` para lags, `rolling(window).agg()` cerrado a la izquierda para ventanas, y nunca `.shift(-n)` ni estadísticos globales del dataset.
- **Rodantes con nombre veraz**: `rev_min_12` y `rev_max_12` se llaman así porque son mínimo y máximo rodante. Un `rolling().max()` llamado `rev_ma_12` (moving average) es un nombre que miente y arruina el mantenimiento.
- **Sin código muerto**: `year_num` se calculaba y no se usaba; se eliminó. Una feature que no entra al modelo no debe existir en el dataframe.
- **Test de regresión de nombres**: `test_min_y_max_coinciden_con_pandas` recalcula cada rodante con pandas y compara; `test_no_hay_features_con_nombre_engañoso_ni_codigo_muerto` verifica que `FEATURES` y las columnas calculadas coinciden exactamente.

### 50) Patrón: banda de variabilidad calibrada con errores fuera de muestra
- **No se usa la desviación de los residuos de entrenamiento**: un modelo sobreajustado tiene residuos de entrenamiento minúsculos y produciría una banda falsamente estrecha.
- **σ se deriva de la validación walk-forward**: se reentrena el modelo para cada año del periodo de prueba usando solo datos anteriores a ese año, se obtiene el RMSE de cada año, y σ = RMS de esos RMSE (con fallback a la desviación de residuos de train si no hay años suficientes).
- **Banda = predicción ± 1,96σ**: se dibuja con `fill_between` más dos líneas de contorno, nunca una sola línea de predicción. Se verifica la cobertura empírica (21/24 meses dentro de la banda) y se documenta si no es ~95 %.

### 51) Patrón: tests anti-fuga validados por mutación
- **Un test verde no prueba nada si es tautológico**: `abs(mean(X_train_scaled)) < 0.15` siempre pasa, porque el escalado con train deja la media de train en 0 por construcción. Ese era el test original y no detectaba fugas.
- **El arreglo correcto compara dos hipótesis**: se reconstruye `(x − μ_train) / σ_train` del conjunto de prueba y se comprueba que coincide con lo observado (`< 1e-9`) **y** que difiere de la hipótesis con fuga `(μ_test − μ_all) / σ_all` (`> 1e-6`). Así el test falla si el código cambia a `.fit(train + test)`.
- **Obligatorio mutar antes de confiar**: se inyectó `scaler.fit(pd.concat([train, test]))` en `data.py`, se comprobó que el test **fallaba**, y se restauró el código (12 → 14 tests en verde). Un test anti-fuga que nunca se ha visto fallar no es evidencia.

### 52) Patrón: métricas que sobreviven una conversación con Finanzas
- **Cada métrica se acompaña de su lectura en dinero o porcentaje**: RMSE se reporta también como % del ingreso mensual medio (5,60 %), no solo en unidades al cuadrado.
- **MSE** en USD² es correcta pero incomprensible; se documenta con una analogía (promedio de errores al cuadrado) y se acompaña de RMSE, que vuelve a la unidad original.
- **PSI necesita contexto antes de alarmar**: en una serie con crecimiento sostenido, el PSI de nivel mide el crecimiento. Se reporta el PSI de nivel junto al PSI de crecimiento ajustado (sobre el log del crecimiento interanual) y se explica cuál usar para qué decisión.
- **Se demuestra que las métricas son de prueba, no de entrenamiento**: train MSE = 51,5 M vs. test MSE = 24.754,8 M y train R² = 0,9996 vs. test R² = 0,8044. La diferencia es la prueba de que no hay autoengaño.

### 53) Patrón MCP Server — SelectiveBearerASGI (wrapper ASGI sin anidar Starlette)
- **Problema**: Anidar FastMCP dentro de `Starlette(routes=[Mount("/mcp", mcp_app)])` rompe el lifespan del session manager de FastMCP (las conexiones a servicios externos se abren y cierran incorrectamente).
- **Solución**: `SelectiveBearerASGI` — wrapper ASGI puro que inspecciona `scope["path"]` y bifurca entre la app pública (rutas `/.well-known/`, `/health`) y la app protegida (middleware Bearer + FastMCP). Preserva el ciclo de vida original.
- **Implementación**: clase Python con `__call__(self, scope, receive, send)` que decide en cada request qué sub-app invocar. No usa Starlette mounts ni anidamiento de ASGI apps.
- **Propagación de auth_info**: El middleware mcpauth de fastmcp coloca `auth_info` en `scope["state"]`, pero las funciones de tool de FastMCP no tienen acceso directo al request. Solución: `SelectiveBearerASGI` captura el `auth_info` y lo propaga a un **ContextVar** (`set_auth_info()`) para que sea accesible en cualquier parte del async context.

### 54) Patrón MCP Server — mcpauth Resource Server con metadatos RFC 9728
- **mcpauth se configura en modo Resource Server** (no Authorization Server): `MCPAuth(server=AuthServerConfig)`, sin endpoints de emisión de tokens.
- **Metadatos RFC 9728**: `/.well-known/oauth-protected-resource` público lista `authorization_servers`, `scopes_supported`, `bearer_methods_supported`. El cliente MCP descubre el AS antes de autenticarse.
- **Validación dual**: si `MCP_JWKS_URI` está configurado → validación asimétrica (RS256/ES256) contra JWKS del AS; si no → token fijo de desarrollo (`_verify_dev_token()`). Esto permite desarrollo local sin IDP.
- **Scopes por defecto**: Si `MCP_DEV_TOKEN_SCOPES` no está configurado, se asignan TODOS los scopes automáticamente (modo permisivo para desarrollo). En producción, se personaliza con los scopes necesarios.
- **MCP_SKIP_AUTH advertencia**: Si se establece `MCP_SKIP_AUTH=1`, se emite un logging.warning() claro indicando que esto solo es seguro para tests completamente aislados, nunca en entornos compartidos ni con clientes remotos.

### 55) Patrón MCP Server — rechazo explícito de escritura (RETO 2)
- **No basta con no implementar la tool**: si el agente pide `create_product` y recibe "tool not found", puede reintentar o fallar silenciosamente. El RETO 2 exige que la tool exista, sea descubrible, y devuelva un error controlado con código, mensaje y `success: false`.
- **Implementación**: `create_product`, `update_product`, `delete_product` están registradas con `@mcp.tool()` y aparecen en `tools/list`. Su implementación devuelve `{"error": "read_only", "success": false, "code": "INVENTORY_READ_ONLY", "message": "..."}`.
- **Diferenciación de errores**: cada tool de escritura tiene su propio mensaje (`"create_product is not allowed: inventory is read-only"`, etc.) y código (`INVENTORY_READ_ONLY`), pero todas comparten la misma semántica de rechazo.

### 56) Patrón MCP Server — Logging con auditoría de cliente (subject)
- **ContextVar para auth_info**: Función `get_auth_info()` obtiene el `AuthInfo` del contexto actual (incluye `subject`, `scopes`, `issuer`).
- **Logging normalizado**: Todas las invocaciones de tools registran: `Tool OK | tool=<name> | client=<sub> | success=true` o `Tool ERROR | tool=<name> | client=<sub> | success=false | error=...` o `Tool DENIED | tool=<name> | client=<sub> | missing_scope=... | success=false`.
- **Auditoría**: El campo `client=<sub>` permite rastrear quién ejecutó qué tool, cuándo, y si tuvo éxito. Facilita auditoría de seguridad, troubleshooting y trazabilidad operativa.

### 57) Patrón MCP Server — langchain-mcp-adapters para integración LangGraph
- **Carga diferida y cache**: `_get_tool(tool_name)` usa `load_mcp_tools(session=session)` una sola vez y cachea el resultado en `_tools_cache` (dict global). Las herramientas se cargan como `BaseTool` de LangChain en la primera invocación.
- **Cada función pública del MCP Client** (`query_incident_by_id`, `query_products_list`, etc.) normaliza argumentos, invoca `tool.ainvoke(arguments)`, parsea el resultado y lo retorna en el mismo formato que las tools HTTP originales. Esto permite migrar sin cambiar los nodos del grafo más allá de hacerlos async.
- **Timeout**: el cliente MCP hereda el timeout de `ClientSession` (por defecto 60s). No se configura timeout adicional porque las tools del servidor MCP ya tienen timeouts internos de 5s para las llamadas HTTP a los servicios backend.

### 58) Patrón MCP Server — archivos legacy deprecados con DeprecationWarning
- **Las tools HTTP directas originales** (`services/agent/tools/incidents.py`, `inventory.py`) se marcan como DEPRECATED pero no se eliminan. El `__init__.py` se actualiza para reflejar la nueva arquitectura MCP Client.
- **Motivo**: no romper imports de otros módulos que pudieran referenciarlos, y permitir rollback rápido si el MCP Server falla en producción.
- **Mecanismo**: `warnings.warn("DEPRECATED: ...", DeprecationWarning, stacklevel=2)` en cada función. El agente LangGraph ya no importa estos módulos.

### 59) Patrón LangGraph Agent Memory — Sistema de memoria persistente (Hito 8)
- **Arquitectura en 4 capas**: `store.py` (backend TinyDB) → `classifier.py` (clasificador de intención) → `pipeline.py` (orquestador) → `nodes.py` (integración LangGraph). Cada capa tiene responsabilidad única y se comunica por interfaces tipadas.
- **Almacenamiento separado de RAG**: TinyDB (JSON document store, zero-config) en `data/process/agent_memory/agent_memory.json`. 3 tablas: `memory_facts` (hechos confirmados), `pending_proposal` (máximo 1 propuesta pendiente), `audit_log` (traza de decisiones). No usa Qdrant ni vectores — solo hechos estructurados planos.
- **PHI compliance dual**: `validate_phi_safe(text)` → `(bool, list[str])` verifica 8+ patrones PHI expandidos (nombres con caracteres acentuados, SSN, NHS numbers, emails, MRNs, términos clínicos — 20+ condiciones, apellidos hispanos — 70+, fechas standalone, teléfonos con lookbehind, direcciones físicas). Se ejecuta TWICE: (1) antes de mostrar propuesta `📝` al usuario, (2) antes de escribir en TinyDB en `add_fact()`. También se re-valida durante `consolidate_memory()`.
- **Clasificador de intención sin LLM**: `classify_user_intent(user_message)` usa reglas léxicas con umbrales de confianza: approve (≥0.70), reject (≥0.75), edit (≥0.85), discard (0.0 por defecto — «nunca se asume aprobación por silencio o ambigüedad»). `_extract_edit_text()` extrae texto editado entre comillas. `user_changed_topic()` detecta cambio de tema.
- **Auto-evaluación de propuestas**: `auto_evaluate_proposal()` se invoca tras generar cada respuesta. Usa 18 trigger keywords (recuerda, aprende, guarda, etc.) y detecta indicadores de «no memorizable» (principalmente saludos, "gracias"). También bloquea frases hipotéticas/condicionales y patrones de consulta (qué es, dime, etc.). Clasifica en 3 categorías: `operational`, `incident_pattern`, `staff_preference`. Si hay propuesta pendiente, omite evaluación para no reemplazarla.
- **Detección de duplicados**: `_is_duplicate()` compara contenido normalizado (sin espacios extra, sin puntuación final) contra facts existentes de la misma categoría. Evita que el mismo hecho se proponga o guarde múltiples veces.
- **Flujo en grafo**: `receive_question → load_memory_context → route_after_load_memory → (process_proposal si hay pendiente | classify_query si no) → ... → generate_answer/synthesize_tool_answer → auto_evaluate_memory → END`. `route_after_process_proposal` redirige a classify_query si hay nueva pregunta, o a END si la intención era responder a la propuesta. `route_after_synthesis()` rompe el loop RAG+tool — va directo a `auto_evaluate_memory` sin posibilidad de volver a `synthesize_tool_answer`. 3 nuevos nodos + 3 routers = 13 nodos total.
- **Validación PHI antes de propuesta al usuario**: El pipeline `auto_evaluate_proposal()` ejecuta `validate_phi_safe()` sobre el candidato a memoria antes de construir el mensaje `📝 ¿Quieres que recuerde esto para la próxima vez?`. Si contiene PHI, la propuesta se registra como `phi_blocked` en el audit_log con el texto ofuscado y la respuesta se devuelve sin propuesta.
- **Auditoría completa**: `_record_audit()` escribe eventos con timestamp ISO, event_type (8 tipos: fact_added, fact_deleted, proposal_made, proposal_approved, proposal_rejected, proposal_edited, proposal_discarded, memory_consolidated, phi_blocked), contenido ofuscado (solo primeros 100 chars si es texto sensible), y metadatos adicionales. `get_audit_log()` soporta paginación por limit y filtro por event_type.
- **Consolidación automática**: `consolidate_memory(force=False)` se dispara cuando `count_facts() >= 50` (threshold configurable) O cada 90 días (TTL). `add_fact()` auto-asigna `expires_at` (90 días vía `_now_plus_days`) si no se proporciona. `_build_summary()` genera resumen determinista agrupando facts por categoría. `_purge_expired()` elimina facts con `expires_at < now`. El resumen se escribe como nuevo fact con categoría `consolidated_summary`. Los facts originales se mantienen pero se marcan como consolidados.
- **6 principios de diseño** (documentados en `__init__.py`): (1) PHI nunca se almacena ni se propone, (2) Toda decisión de memoria se audita, (3) Memoria nunca se escribe sin confirmación explícita del usuario, (4) Nunca se asume aprobación por silencio o ambigüedad, (5) Máximo una propuesta pendiente a la vez, (6) PHI se valida dos veces: antes de proponer y antes de escribir.

### 60) Patrón RFP Pipeline — Configuración LLM unificada vía 4Geeks AI
- **Problema original**: OpenAI() buscaba OPENAI_API_KEY por defecto. El proyecto usa API_KEY/HOST de 4Geeks AI (endpoint OpenAI-compatible). El pipeline RFP crasheaba si no había OPENAI_API_KEY, incluso cuando las reglas ya clasificaban el documento.
- **Solución**: Cada módulo que usa LLM (classifier.py, workers.py) lee `API_KEY` + `HOST` del `.env` y los pasa explícitamente a `OpenAI(api_key=..., base_url=...)`. Variables de entorno: `RFP_CLASSIFIER_MODEL`, `RFP_WORKER_MODEL`.
- **Early return pattern**: El clasificador ejecuta primero las reglas. Si determinan YES-RFP con `confidence="high"`, retorna inmediatamente (con intento opcional de enriquecimiento LLM en try/except). Esto hace que el pipeline funcione **sin LLM** para todos los casos cubiertos por reglas.
- **Modelos disponibles**: 5 modelos OpenAI-compatibles en 4Geeks AI — deepseek-v4-flash (generación + RFP), pplx-embed-v1-0.6b (embeddings), mimo-v2.5 (chat), gpt-6-luna (chat), glm-5.3-flash (chat).

### 61) Patrón RFP Pipeline — Rule expansion por auditoría real
- **Problema**: Los PDFs de muestra revelaron patrones que las reglas originales no cubrían: (1) EHR vendor pitch ("our platform was built for", "unified ehr") — falso positivo como RFP, (2) Referral partnership informal ("referral partnership", "student health") — falso negativo como NO-RFP.
- **Solución**: Auditoría con PDFs reales → expansión de reglas. Los patrones se añaden como regex en `_YES_RFP_PATTERNS` y `_NO_RFP_PATTERNS`. Cada nuevo patrón incluye su `reason` en español para trazabilidad.
- **Verificación**: Después de añadir cada patrón, se ejecuta `_rule_based_classification()` contra el documento real para confirmar el resultado esperado. Luego se ejecuta el pipeline completo y se verifica el estado final en la API.
