"""
routes/agent.py — FastAPI router para el agente LangGraph de soporte.

Endpoints:
  POST /agent/query     — Ejecuta el grafo del agente y devuelve la respuesta.
  GET  /agent/trace/{run_id}  — Recupera la traza de una corrida específica.
  GET  /agent/traces    — Lista las trazas recientes.

Seguridad:
  - Todos los endpoints requieren autenticación JWT vía el mismo esquema
    que el backoffice (Bearer token).
  - No se permite PHI en ninguna entrada o salida del agente.

El endpoint NO contiene lógica de negocio — solo invoca el grafo compilado.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from services.agent.graph import run_agent, get_trace, list_traces
from services.api.rate_limiter import check_rate_limit
from services.api.security import get_current_user, require_role

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agent", tags=["agent"])


# ── Request / Response models ────────────────────────────────────────


class QueryRequest(BaseModel):
    question: str = Field(
        ...,
        min_length=3,
        max_length=2000,
        description="Pregunta del coordinador sobre políticas de HealthCore.",
    )


class TraceEventItem(BaseModel):
    node: str
    status: str
    timestamp: str
    routing: str | None = None
    metadata: dict | None = None


class QueryResponse(BaseModel):
    answer: str = Field(
        ...,
        description="Respuesta generada por el agente basada en la base de conocimiento.",
    )
    run_id: str = Field(
        ...,
        description="Identificador único de la corrida. Úsalo para recuperar la traza.",
    )


class TraceResponse(BaseModel):
    run_id: str
    execution_status: str = ""
    routing_log: list[str] = []
    events: list[dict] = []
    num_chunks_retrieved: int = 0
    timestamp: str = ""


class TracesListItem(BaseModel):
    run_id: str
    num_events: int
    execution_status: str | None = None
    timestamp: str = ""


class TracesListResponse(BaseModel):
    traces: list[TracesListItem]


# ── Endpoints ────────────────────────────────────────────────────────


@router.post("/query", response_model=QueryResponse)
async def agent_query(
    req: QueryRequest,
    request: Request,
    current_user = Depends(require_role("admin", "manager")),
) -> QueryResponse:
    """Ejecuta el agente de soporte LangGraph para responder una pregunta.

    El flujo completo:
      1. Recibe y valida la pregunta.
      2. Recupera contexto relevante de la base de conocimiento (Qdrant).
      3. Genera una respuesta usando el contexto recuperado.
      4. Persiste la traza completa de la corrida.

    El endpoint no contiene lógica de negocio — solo invoca el grafo.
    Si el grafo falla en cualquier nodo, responde con un mensaje de error claro.
    """
    # Rate limiting por usuario para prevenir abuso del agente
    if not check_rate_limit(current_user.email):
        raise HTTPException(
            status_code=429,
            detail="Demasiadas solicitudes. Intenta de nuevo más tarde.",
        )

    import uuid
    run_id = str(uuid.uuid4())

    try:
        final_state = await run_agent(question=req.question, run_id=run_id, user_id=current_user.id)
    except ValueError:
        raise HTTPException(
            status_code=422,
            detail="La pregunta no cumple con el formato requerido.",
        ) from None
    except RuntimeError:
        raise HTTPException(
            status_code=503,
            detail=(
                "Ocurrió un error al procesar tu solicitud. "
                "Por favor intenta de nuevo más tarde."
            ),
        ) from None

    # Si el grafo terminó con error pero aún así produjo estado final
    if final_state.get("error") and not final_state.get("answer"):
        raise HTTPException(
            status_code=503,
            detail=(
                "Ocurrió un error al procesar tu solicitud. "
                "Por favor intenta de nuevo más tarde."
            ),
        )

    return QueryResponse(
        answer=final_state.get("answer", ""),
        run_id=run_id,
    )


@router.get("/trace/{run_id}", response_model=TraceResponse)
def get_agent_trace(
    run_id: str,
    current_user = Depends(require_role("admin", "manager")),
) -> TraceResponse:
    """Recupera la traza completa de una corrida del agente.

    La traza incluye:
      - Los eventos de cada nodo ejecutado (en orden).
      - El log de enrutamiento (decisiones en cada bifurcación).
      - Metadados de control (sin contenido sensible).

    **Control de acceso:**
      - Admin: puede ver cualquier traza.
      - Manager: solo puede ver sus propias trazas.

    Si la traza no existe o el usuario no tiene permiso, se devuelve 404
    (no 403) para evitar enumeración de run_ids.
    """
    trace = get_trace(run_id)
    if trace is None:
        raise HTTPException(
            status_code=404,
            detail=f"No se encontró traza para run_id '{run_id}'.",
        )

    # Authorization: admin sees all, manager sees only own traces.
    # Legacy traces without user_id are NOT accessible to managers.
    if current_user.role.value != "admin":
        trace_owner = trace.get("user_id")
        if trace_owner is None or trace_owner != current_user.id:
            raise HTTPException(
                status_code=404,
                detail=f"No se encontró traza para run_id '{run_id}'.",
            )

    return TraceResponse(
        run_id=trace.get("run_id", run_id),
        execution_status=trace.get("execution_status", ""),
        routing_log=trace.get("routing_log", []),
        events=trace.get("events", []),
        num_chunks_retrieved=trace.get("num_chunks_retrieved", 0),
        timestamp=trace.get("timestamp", ""),
    )


@router.get("/traces", response_model=TracesListResponse)
def list_agent_traces(
    limit: int = 20,
    current_user = Depends(require_role("admin", "manager")),
) -> TracesListResponse:
    """Lista las trazas más recientes (solo metadatos, sin contenido sensible).

    **Control de acceso:**
      - Admin: lista todas las trazas.
      - Manager: lista solo sus propias trazas.

    Args:
        limit: Número máximo de trazas a devolver (default 20).
    """
    # Manager sees only their own traces; admin sees all
    filter_user_id: int | None = None
    if current_user.role.value != "admin":
        filter_user_id = current_user.id

    traces = list_traces(limit=limit, user_id=filter_user_id)
    return TracesListResponse(
        traces=[
            TracesListItem(
                run_id=t.get("run_id", ""),
                num_events=t.get("num_events", 0),
                execution_status=t.get("execution_status"),
                timestamp=t.get("timestamp", ""),
            )
            for t in traces
        ]
    )