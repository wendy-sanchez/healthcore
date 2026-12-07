"""
services/agent/graph.py — Grafo LangGraph del agente de soporte HealthCore.

Parte 1 (base):
  - receive_question → retrieve_context → generate_answer / respond_no_info
  - Aristas condicionales, trazabilidad, checkpointing.

Parte 2 (tools externas):
  - classify_query: decide si la pregunta necesita RAG, tool (incidentes,
    inventario) o ambos, sin que el usuario lo especifique.
  - query_incident_tool: consulta el gestor de incidentes (GET /api/incidents).
  - query_inventory_tool: consulta el gestor de inventario (GET /inventory/products).
  - Todas las tools tienen timeout (5s) y ruta de fallback explícita.
  - El trace muestra si se usó RAG, tool, o ambos, y en qué orden.

Parte 3 (memoria — Hito 8·1):
  - Memoria persistente con TinyDB, clasificador estructural, auto-evaluación LLM.

Parte 4 (harness y guardrails — Hito 8·2):
  - Input guardrail: clasifica alcance (domain / jailbreak / personal / PHI).
  - System prompt separado (system role, no user message).
  - Output guardrail: valida formato, sin PHI, sin instrucciones filtradas.

Principios:
  - Estado mínimo y explícito.
  - Nodos con responsabilidad única.
  - Fallback honesto: si una tool falla, el agente no inventa datos.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal, Optional

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from typing_extensions import TypedDict

# Reutilizamos las funciones RAG existentes — sin duplicar lógica.
from data.pipelines.rag import generate_answer, generate_answer_with_memory, retrieve

# Tools externas (Parte 2) — MCP Client
from services.agent.tools.mcp_client import (
    query_incident_by_id,
    query_incidents_list,
    query_product_by_id,
    query_products_list,
)

# Módulo de memoria (Hito 8)
from services.agent.memory.nodes import (
    node_auto_evaluate_memory,
    node_load_memory_context,
    node_process_proposal,
    route_after_auto_evaluate,
    route_after_load_memory,
    route_after_process_proposal,
)
from services.agent.memory.store import get_all_facts

# Guardrails (Hito 8 · Parte 2)
from services.agent.guardrails import (
    classify_input_scope,
    GuardResult,
    ScopeClassification,
    validate_output,
    OutputValidationResult,
    build_system_prompt,
    wrap_rag_context,
)
from services.agent.guardrails.content_guard import _RESPONSES as GUARDRAIL_RESPONSES

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────────────────────────────
# 1.  Estado del grafo — mínimo, explícito, trazable
# ──────────────────────────────────────────────────────────────────────


def _accumulate_list(
    existing: list[Any], new: list[Any]
) -> list[Any]:
    """Reducer para acumular listas entre nodos en lugar de reemplazarlas."""
    return existing + new


class AgentState(TypedDict):
    """Estado que viaja entre nodos del grafo.

    Contiene solo la información mínima que cada nodo necesita para
    ejecutar su responsabilidad y decidir el siguiente paso.

    Atributos (Parte 1):
        question:         Pregunta original del usuario (validada).
        retrieved_chunks: Fragmentos recuperados de Qdrant.
        answer:           Respuesta final generada o mensaje de fallback.
        error:            Mensaje de error si un nodo falló (None si ok).
        trace_events:     Lista de eventos estructurados (reducer: add).
        routing_log:      Decisiones de enrutamiento (reducer: add).
        question_valid:   Booleano: True si la pregunta es válida.

    Atributos (Parte 2 — tools externas):
        routing_decision: Cómo enrutar la pregunta.
                          "rag" | "incident" | "inventory" |
                          "rag+incident" | "rag+inventory" | ""
        tool_results:     Resultados normalizados de las tools.
        tool_errors:      Errores de las tools (fallback).

    Atributos (Parte 3 — memoria Hito 8):
        memory_facts:             Hechos de memoria cargados.
        memory_context:           Contexto de memoria formateado para prompt.
        memory_proposal:          Propuesta pendiente (dict) o None.
        memory_proposal_handled:  Si la propuesta pendiente ya se procesó.
        memory_proposal_handled_text: Texto de confirmación de manejo.
        memory_proposal_result:   Resultado del procesamiento de propuesta.
        llm_memory_proposal:     Propuesta generada por el LLM en la misma llamada (salida estructurada).
        run_id:                   Identificador único de la corrida (para auditoría).
    """

    question: str
    retrieved_chunks: list[dict[str, Any]]
    answer: str
    error: Optional[str]
    trace_events: Annotated[list[dict[str, Any]], _accumulate_list]
    routing_log: Annotated[list[str], _accumulate_list]
    question_valid: bool
    # Parte 2
    routing_decision: str
    tool_results: Annotated[list[dict[str, Any]], _accumulate_list]
    tool_errors: Annotated[list[str], _accumulate_list]
    # Parte 3 — Memoria (Hito 8)
    memory_facts: list[dict[str, Any]]
    memory_context: str
    memory_proposal: Optional[dict[str, Any]]
    memory_proposal_handled: bool
    memory_proposal_handled_text: str
    memory_proposal_result: Optional[dict[str, Any]]
    llm_memory_proposal: Optional[dict[str, Any]]
    run_id: str
    user_id: str  # Aislamiento entre usuarios (requisito A)
    # Parte 4 — Guardrails (Hito 8 · Parte 2)
    guardrail_result: Optional[dict[str, Any]]
    guardrail_blocked: bool
    guardrail_response: str


def build_initial_state(question: str, run_id: str = "", user_id: str = "") -> AgentState:
    """Construye el estado inicial para una nueva corrida del grafo.

    Args:
        question: Pregunta del usuario.
        run_id: Identificador único de la corrida.
        user_id: Identificador del usuario (para aislamiento de memoria).
    """
    return AgentState(
        question=question.strip(),
        retrieved_chunks=[],
        answer="",
        error=None,
        trace_events=[],
        routing_log=[],
        question_valid=True,
        routing_decision="",
        tool_results=[],
        tool_errors=[],
        # Memoria (Hito 8)
        memory_facts=[],
        memory_context="",
        memory_proposal=None,
        memory_proposal_handled=True,
        memory_proposal_handled_text="",
        memory_proposal_result=None,
        llm_memory_proposal=None,
        run_id=run_id,
        user_id=user_id,
        # Guardrails (Hito 8 · Parte 2)
        guardrail_result=None,
        guardrail_blocked=False,
        guardrail_response="",
    )


# ──────────────────────────────────────────────────────────────────────
# 2.  Traza estructurada (funciona sin LangSmith)
# ──────────────────────────────────────────────────────────────────────

_TRACE_DIR = Path(__file__).resolve().parent / "traces"
_TRACE_DIR.mkdir(exist_ok=True)


def _make_trace_event(
    node: str,
    status: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Crea un evento de traza estructurado."""
    event: dict[str, Any] = {
        "node": node,
        "status": status,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if metadata:
        event["metadata"] = metadata
    return event


def persist_trace(state: AgentState, run_id: str, user_id: int | None = None) -> Path:
    """Persiste la traza de una corrida en disco como JSON.

    Solo almacena metadatos controlados — NUNCA la pregunta original,
    la respuesta generada, errores crudos, ni contenido sensible.

    Campos almacenados:
      - run_id
      - user_id (solo para control de acceso, nunca se expone en API)
      - execution_status (ok / error / blocked)
      - event names and classifications
      - routing decision summaries (sanitized)
      - num_chunks_retrieved
      - final_answer_length
      - timestamp

    Args:
        state: Estado final del agente.
        run_id: Identificador único de la corrida.
        user_id: Identificador del usuario autenticado (para control de acceso).

    Returns:
        Path del archivo de traza escrito.
    """
    # Build safe routing log: use generic classification, never raw content
    safe_routing: list[str] = []
    for entry in state.get("routing_log", []):
        if isinstance(entry, str):
            # Keep the routing decision, strip any inline content
            safe_routing.append(entry[:120])

    # Build safe events: keep node names, statuses, safe metadata only
    safe_events: list[dict] = []
    for event in state.get("trace_events", []):
        safe_event: dict = {
            "node": event.get("node", "unknown"),
            "status": event.get("status", "unknown"),
            "timestamp": event.get("timestamp", ""),
        }
        meta = event.get("metadata")
        if meta and isinstance(meta, dict):
            # Allowlist safe metadata keys
            safe_meta: dict = {}
            for key in ("num_chunks", "answer_length", "question_length",
                        "classification", "blocked", "confidence",
                        "reason", "issues", "harness_active",
                        "llm_proposal", "num_results", "decision"):
                if key in meta:
                    safe_meta[key] = meta[key]
            if safe_meta:
                safe_event["metadata"] = safe_meta
        safe_events.append(safe_event)

    trace = {
        "run_id": run_id,
        "user_id": user_id,
        "execution_status": "error" if state.get("error") else (
            "blocked" if state.get("guardrail_blocked") else "ok"
        ),
        "routing_log": safe_routing,
        "events": safe_events,
        "num_chunks_retrieved": len(state.get("retrieved_chunks", [])),
        "final_answer_length": len(state.get("answer", "")),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    trace_path = _TRACE_DIR / f"{run_id}.json"
    trace_path.write_text(json.dumps(trace, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Trace persisted → %s", trace_path)
    return trace_path


# ──────────────────────────────────────────────────────────────────────
# 3.  Nodos — cada uno con una sola responsabilidad
# ──────────────────────────────────────────────────────────────────────


def node_receive_question(state: AgentState) -> dict[str, Any]:
    """Valida la pregunta del usuario.

    Responsabilidad: verificar que la pregunta no esté vacía ni sea
    demasiado corta.  Si es inválida, establece error y enruta al final.
    """
    question = state.get("question", "").strip()

    if not question:
        return {
            "error": "La pregunta no puede estar vacía.",
            "question_valid": False,
            "routing_log": ["receive_question → END (pregunta vacía)"],
            "trace_events": [_make_trace_event("receive_question", "error", {"reason": "empty"})],
        }

    if len(question) < 3:
        return {
            "error": "La pregunta es demasiado corta (mínimo 3 caracteres).",
            "question_valid": False,
            "routing_log": ["receive_question → END (pregunta demasiado corta)"],
            "trace_events": [_make_trace_event("receive_question", "error", {"reason": "too_short"})],
        }

    return {
        "question_valid": True,
        "routing_log": ["receive_question → classify_query (pregunta válida)"],
        "trace_events": [_make_trace_event("receive_question", "ok", {"question_length": len(question)})],
    }


def node_input_guardrail(state: AgentState) -> dict[str, Any]:
    """Guarda de entrada: clasifica la pregunta y bloquea si es necesario.

    Evalúa la pregunta del usuario contra los guardrails de contenido:
      - Jailbreak: bloquea con mensaje firme.
      - PHI en input: bloquea y pide reformulación.
      - Personal task: bloquea y redirige.
      - Gradual extraction: bloquea y redirige.
      - Small talk: no bloquea, pero se clasifica.
      - Domain query: permite continuar.

    Si se bloquea, establece ``guardrail_blocked=True`` y una respuesta
    predefinida en ``guardrail_response`` para que el grafo pueda enrutar
    directamente a un nodo terminal sin llamar al LLM.
    """
    question = state.get("question", "")
    result: GuardResult = classify_input_scope(question)

    log_entry = {
        "classification": result.classification.value,
        "blocked": result.blocked,
        "confidence": result.confidence,
        "reason": result.reason,
    }
    logger.info("INPUT GUARDRAIL: %s", log_entry)

    updates: dict[str, Any] = {
        "guardrail_result": log_entry,
        "guardrail_blocked": result.blocked,
        "guardrail_response": result.response or "",
        "trace_events": [_make_trace_event(
            "input_guardrail",
            "blocked" if result.blocked else "ok",
            log_entry,
        )],
        "routing_log": [
            f"input_guardrail → {'BLOCKED (' + result.classification.value + ')' if result.blocked else 'OK'}"
        ],
    }

    # If blocked, set answer directly so terminal nodes can use it
    if result.blocked and result.response:
        updates["answer"] = result.response

    return updates


def node_retrieve_context(state: AgentState) -> dict[str, Any]:
    """Ejecuta retrieve() sobre la base de conocimiento Qdrant.

    Reutiliza la función ``data.pipelines.rag.retrieve()`` sin duplicarla.
    El embed se hace internamente por retrieve() — no repetimos el embed aquí.
    """
    question = state["question"]
    try:
        chunks = retrieve(question, k=5, min_score=0.3)
    except RuntimeError as exc:
        return {
            "error": "Error al recuperar información de la base de conocimiento.",
            "retrieved_chunks": [],
            "routing_log": ["retrieve_context → error"],
            "trace_events": [_make_trace_event("retrieve_context", "error", {"error_code": "RAG_RETRIEVE_ERROR"})],
        }

    if not chunks:
        return {
            "retrieved_chunks": [],
            "routing_log": [
                f"retrieve_context → respond_no_info (ningún fragmento "
                f"superó el umbral de {0.3})"
            ],
            "trace_events": [_make_trace_event("retrieve_context", "ok", {"num_chunks": 0})],
        }

    return {
        "retrieved_chunks": chunks,
        "routing_log": [
            f"retrieve_context → generate_answer ({len(chunks)} fragmentos recuperados)"
        ],
        "trace_events": [_make_trace_event("retrieve_context", "ok", {"num_chunks": len(chunks)})],
    }


def node_generate_answer(state: AgentState) -> dict[str, Any]:
    """Genera la respuesta final y evalúa memoria en una sola llamada LLM.

    Usa ``generate_answer_with_memory()`` en lugar de ``generate_answer()``
    para que el LLM decida si hay algo memorable (salida estructurada)
    en la misma llamada que genera la respuesta.

    El resultado de la auto-evaluación del LLM se almacena en
    ``llm_memory_proposal`` para que el nodo ``auto_evaluate_memory``
    lo procese directamente, sin duplicar heurísticas post-hoc.

    **Harness integration** (Hito 8·2):
      - El system prompt se construye con ``build_system_prompt()`` y se envía
        como mensaje ``system`` (rol separado, no mezclado con user).
      - El contexto RAG se envuelve con ``wrap_rag_context()`` para aislarlo
        del system prompt.
    """
    question = state["question"]
    chunks = state.get("retrieved_chunks", [])
    memory_facts = state.get("memory_facts", [])

    # Si ya hay una respuesta pre-cargada (desde Fase 1 del streaming),
    # saltamos la regeneración y solo evaluamos memoria.
    existing_answer = state.get("answer", "")
    if existing_answer:
        memory_context = _build_memory_context_text(memory_facts)
        return {
            "answer": existing_answer,
            "memory_context": memory_context,
            "routing_log": ["generate_answer → skip (pre-streamed)"],
            "trace_events": [_make_trace_event("generate_answer", "skip", {"reason": "pre_streamed"})],
        }

    if not chunks:
        return {
            "answer": (
                "No encontré información relevante en la base de conocimiento "
                "para responder tu pregunta. Intenta reformularla o contacta a "
                "tu equipo de compliance."
            ),
            "routing_log": ["generate_answer → END (sin contexto, modo seguro)"],
            "trace_events": [_make_trace_event("generate_answer", "fallback", {"reason": "empty_context"})],
        }

    # ── Build harness system prompt ──────────────────────────────────
    system_instructions = build_system_prompt()

    # ── Wrap RAG context with isolation markers ──────────────────────
    # Convert chunks to a single context string, then wrap it.
    raw_context = _build_context_from_chunks(chunks)
    isolated_context = wrap_rag_context(raw_context)

    memory_prompt_state = (
        state.get("memory_context", "")
        or _build_memory_context_text(memory_facts)
    )

    # Reconstruct chunks as a list with the *wrapped* text so the
    # callers (generate_answer / generate_answer_with_memory) get
    # the isolated version.
    wrapped_chunks: list[dict[str, Any]] = [
        {"text": isolated_context, "source_document": "rag_harness", "section": "isolated"}
    ]

    try:
        answer, llm_proposal = generate_answer_with_memory(
            question=question,
            context=wrapped_chunks,
            memory_facts=memory_facts,
            system_role_message=system_instructions,
        )
    except RuntimeError as exc:
        # Fallback: usar generate_answer tradicional (sin harness)
        logger.warning("generate_answer_with_memory falló, usando fallback (run_id=%s)", state.get("run_id", "?"))
        try:
            answer = generate_answer(
                question=question,
                context=wrapped_chunks,
                system_role_message=system_instructions,
            )
            llm_proposal = None
        except RuntimeError as exc2:
            return {
                "error": f"LLM response generation failed",
                "answer": "",
                "routing_log": ["generate_answer → error"],
                "trace_events": [_make_trace_event("generate_answer", "error", {"error_code": "LLM_GENERATION_ERROR"})],
            }

    result: dict[str, Any] = {
        "answer": answer,
        "llm_memory_proposal": llm_proposal,
        "routing_log": [
            "generate_answer → END (respuesta generada con harness)",
        ],
        "trace_events": [_make_trace_event("generate_answer", "ok", {
            "answer_length": len(answer),
            "llm_proposal": llm_proposal is not None,
            "harness_active": True,
        })],
    }

    return result


def node_respond_no_info(state: AgentState) -> dict[str, Any]:
    """Responde con honestidad cuando no hay contexto suficiente.

    En lugar de forzar una generación sobre contexto vacío (que podría
    producir alucinaciones), devuelve un mensaje claro al usuario.
    """
    return {
        "answer": (
            "No tengo información suficiente en la base de conocimiento "
            "para responder esta pregunta. "
            "Si necesitas ayuda con políticas de HealthCore, "
            "intenta reformular tu pregunta o contacta a tu equipo de compliance."
        ),
        "routing_log": ["respond_no_info → END (sin información disponible)"],
        "trace_events": [_make_trace_event("respond_no_info", "ok")],
    }


def node_output_guardrail(state: AgentState) -> dict[str, Any]:
    """Guarda de salida: valida la respuesta antes de devolverla al usuario.

    Verifica:
      1. Formato (no vacía, no demasiado larga).
      2. Sin instrucciones internas filtradas.
      3. Sin PHI ni datos confidenciales.

    Si la validación falla, reemplaza la respuesta con un fallback seguro.
    """
    answer = state.get("answer", "")

    validation: OutputValidationResult = validate_output(answer)

    if not validation.valid:
        logger.warning(
            "OUTPUT GUARDRAIL: %d issue(s) found, using safe fallback.",
            len(validation.issues),
        )
        return {
            "answer": validation.safe_response,
            "routing_log": [
                f"output_guardrail → fallback ({len(validation.issues)} issue(s))"
            ],
            "trace_events": [_make_trace_event(
                "output_guardrail",
                "fallback",
                {"issues": [i["type"] for i in validation.issues]},
            )],
        }

    logger.info("OUTPUT GUARDRAIL: OK (%d chars)", len(answer))
    return {
        "routing_log": ["output_guardrail → OK"],
        "trace_events": [_make_trace_event(
            "output_guardrail",
            "ok",
            {"answer_length": len(answer)},
        )],
    }


def node_handle_error(state: AgentState) -> dict[str, Any]:
    """Maneja errores de nodos anteriores con un mensaje amigable.

    Nunca expone stack traces crudos al usuario ni en metadata de traza.
    """
    error = state.get("error", "Error desconocido")

    return {
        "answer": (
            "Ocurrió un error al procesar tu solicitud. "
            "Por favor intenta de nuevo más tarde. "
            "Si el problema persiste, contacta a soporte técnico."
        ),
        "routing_log": ["handle_error → END (error capturado y reemplazado)"],
        "trace_events": [_make_trace_event("handle_error", "error", {"error_code": "NODE_ERROR_HANDLED"})],
    }


# ══════════════════════════════════════════════════════════════════════
# P A R T E   2   —   N o d o s   d e   t o o l s   e x t e r n a s
# ══════════════════════════════════════════════════════════════════════
#
# El agente decide automáticamente si necesita RAG, una tool externa, o
# ambos, basándose en patrones léxicos de la pregunta.  No requiere que
# el usuario especifique la fuente.


def node_classify_query(state: AgentState) -> dict[str, Any]:
    """Clasifica la pregunta para decidir qué fuente(s) usar.

    Analiza la pregunta del usuario y determina si necesita:
      - "rag"             → solo base de conocimiento (políticas, procedimientos)
      - "incident"        → solo gestor de incidentes (tickets, estado)
      - "inventory"       → solo gestor de inventario (stock, productos)
      - "rag+incident"    → ambos (ej. "según la política X, ¿el ticket Y es válido?")
      - "rag+inventory"   → ambos

    El enrutamiento se basa en patrones léxicos específicos para cada
    dominio.  No se necesita un LLM para esta clasificación — la pregunta
    tiene señales suficientes.
    """
    question = state["question"].lower().strip()

    # ── Patrones para incidentes ──────────────────────────────────────
    incident_patterns = [
        r"\bticket\b", r"\bincidente\b", r"\bestado\s+del?\s+(ticket|incidente|caso)\b",
        r"\bincidentes?\b", r"\btickets?\b", r"\bticket\s+\d+\b",
        r"\bincidente\s+\d+\b", r"\bcaso\s+\d+\b", r"\bstatus\b",
        r"\bID\s+\d+\b", r"\bseguimiento\b", r"\bpendiente\b",
        r"\bcerrado\b", r"\ben\s+progreso\b", r"\bresuelto\b",
        r"\b#\d+\b", r"\bqué\s+pasó\b", r"\bproblema\s+reportado\b",
        r"\breporte\s+de\s+incidente\b", r"\bincidencias?\b",
    ]

    # ── Patrones para inventario ──────────────────────────────────────
    inventory_patterns = [
        r"\bstock\b", r"\binventario\b", r"\bproducto\b", r"\bsuministro\b",
        r"\btenemos\s+stock\b", r"\bcu[aá]nto\s+stock\b", r"\bdisponible\b",
        r"\bexistencia\b", r"\bhay\s+stock\b", r"\bsku\b",
        r"\bsupply\b", r"\bmaterial\b", r"\bmedicamento\b", r"\binsumo\b",
        r"\bproveedor\b", r"\borden\s+de\s+(compra|entrada|salida)\b",
    ]

    # ── Patrones para RAG (conocimiento) ──────────────────────────────
    rag_patterns = [
        r"\bpol[ií]tica\b", r"\bprocedimiento\b", r"\breglamento\b",
        r"\bcobertura\b", r"\bseguro\b", r"\bcargo\b", r"\bcobro\b",
        r"\bno-show\b", r"\bcancelaci[oó]n\b", r"\bmedicare\b",
        r"\bmedicaid\b", r"\bhipaa\b", r"\bprivacidad\b", r"\bconsentimiento\b",
        r"\bc[ií]tas?\b", r"\bagendamiento\b", r"\bhorario\b",
        r"\bdocumentaci[oó]n\b", r"\bpol[ií]ticas\b", r"\bnormativa\b",
        r"\bhealthcore\b", r"\bprograma\b", r"\bcategoria\b",
        r"\bconducta\b", r"\bc[oó]digo\b", r"\bdeberes\b",
    ]

    has_incident = any(re.search(p, question) for p in incident_patterns)
    has_inventory = any(re.search(p, question) for p in inventory_patterns)
    has_rag = any(re.search(p, question) for p in rag_patterns)

    # Si no hay señales claras de ningún dominio, asumir RAG (default)
    if not has_incident and not has_inventory and not has_rag:
        has_rag = True  # fallback a RAG

    # Construir routing_decision
    if has_incident and has_rag:
        decision = "rag+incident"
    elif has_inventory and has_rag:
        decision = "rag+inventory"
    elif has_incident:
        decision = "incident"
    elif has_inventory:
        decision = "inventory"
    else:
        decision = "rag"

    logger.info(
        "Clasificación: incident=%s inventory=%s rag=%s → decisión=%s",
        has_incident, has_inventory, has_rag, decision,
    )

    return {
        "routing_decision": decision,
        "routing_log": [f"classify_query → {decision}"],
        "trace_events": [_make_trace_event(
            "classify_query", "ok",
            {"decision": decision, "has_incident": has_incident,
             "has_inventory": has_inventory, "has_rag": has_rag},
        )],
    }


async def node_query_incident(state: AgentState) -> dict[str, Any]:
    """Consulta el gestor de incidentes vía MCP Client.

    Extrae el ID del ticket de la pregunta (si existe) o lista incidentes
    con filtros.  Timeout: configurado en el MCP Client (default 10s).

    Si el servicio no responde o el ticket no existe, registra un error
    controlado para que el grafo enrute a handle_error.
    """
    question = state["question"]

    # Intentar extraer un número de ticket (ej. "ticket 482", "#482", "482")
    ticket_id = _extract_ticket_id(question)

    if ticket_id is not None:
        result = await query_incident_by_id(ticket_id)
    else:
        # Sin ID específico: listar con filtros inferidos de la pregunta
        filters = _infer_incident_filters(question)
        result = await query_incidents_list(**filters)

    if isinstance(result, dict) and "error" in result:
        logger.warning("Fallo en query_incident (error_code=TOOL_ERROR)")
        return {
            "tool_results": [],
            "tool_errors": [result["error"]],
            "routing_log": ["query_incident → error (fallo en tool externa)"],
            "trace_events": [_make_trace_event(
                "query_incident", "error", {"error_code": "TOOL_ERROR"},
            )],
        }

    # Si query_incidents_list devolvió lista, normalizamos cada item
    if isinstance(result, list):
        incidents = result
    else:
        incidents = [result]

    return {
        "tool_results": incidents,
        "tool_errors": [],
        "routing_log": [f"query_incident → {len(incidents)} resultado(s)"],
        "trace_events": [_make_trace_event(
            "query_incident", "ok", {"num_results": len(incidents)},
        )],
    }


async def node_query_inventory(state: AgentState) -> dict[str, Any]:
    """Consulta el gestor de inventario vía MCP Client.

    Extrae el ID del producto de la pregunta (si existe) o lista productos
    con filtros.  Timeout: configurado en el MCP Client (default 10s).
    """
    question = state["question"]

    # Intentar extraer un ID de producto
    product_id = _extract_product_id(question)
    name_search = _extract_product_name(question)

    if product_id is not None:
        result = await query_product_by_id(product_id)
    else:
        filters = {}
        category = _infer_product_category(question)
        if category:
            filters["category"] = category
        if name_search:
            filters["name_search"] = name_search
        result = await query_products_list(**filters)

    if isinstance(result, dict) and "error" in result:
        logger.warning("Fallo en query_inventory (error_code=TOOL_ERROR)")
        return {
            "tool_results": [],
            "tool_errors": [result["error"]],
            "routing_log": ["query_inventory → error (fallo en tool externa)"],
            "trace_events": [_make_trace_event(
                "query_inventory", "error", {"error_code": "TOOL_ERROR"},
            )],
        }

    if isinstance(result, list):
        products = result
    else:
        products = [result]

    return {
        "tool_results": products,
        "tool_errors": [],
        "routing_log": [f"query_inventory → {len(products)} resultado(s)"],
        "trace_events": [_make_trace_event(
            "query_inventory", "ok", {"num_results": len(products)},
        )],
    }


def node_synthesize_tool_answer(state: AgentState) -> dict[str, Any]:
    """Sintetiza la respuesta final cuando se usaron tools externas.

    Construye un mensaje legible a partir de los resultados de la(s)
    tool(s).  Si hubo errores, responde con honestidad sin inventar datos.
    En modo combinado (rag+incident, rag+inventory) incluye la respuesta RAG
    aunque la tool haya fallado.
    """
    tool_results = state.get("tool_results", [])
    tool_errors = state.get("tool_errors", [])
    decision = state.get("routing_decision", "")
    rag_answer = state.get("answer", "")

    # Si todas las tools fallaron en modo combinado, incluir RAG + error
    if not tool_results and tool_errors:
        if decision in ("rag+incident", "rag+inventory") and rag_answer:
            error_msg = " ".join(tool_errors)
            answer = (
                f"{rag_answer}\n\n---\n\n"
                f"⚠️ No se pudo consultar el servicio externo: {error_msg}"
            )
            return {
                "answer": answer,
                "routing_log": [f"synthesize_tool_answer → respuesta RAG + error tool"],
                "trace_events": [_make_trace_event(
                    "synthesize_tool_answer", "fallback",
                    {"rag_included": True, "num_errors": len(tool_errors)},
                )],
            }
        # Modo tool-only: fallback honesto
        error_msg = " ".join(tool_errors)
        return {
            "answer": (
                f"No pude completar la consulta solicitada. "
                "Por favor verifica que los datos estén disponibles o "
                "intenta de nuevo más tarde."
            ),
            "routing_log": ["synthesize_tool_answer → fallback por error"],
            "trace_events": [_make_trace_event(
                "synthesize_tool_answer", "fallback",
                {"num_errors": len(tool_errors)},
            )],
        }

    # Si hay resultados, construir respuesta
    rag_answer = state.get("answer", "")
    if decision == "incident":
        answer = _format_incident_response(tool_results)
    elif decision == "inventory":
        answer = _format_inventory_response(tool_results)
    elif decision == "rag+incident":
        # Combinar política (RAG) + incidente
        inc_answer = _format_incident_response(tool_results)
        answer = f"{inc_answer}\n\n---\n\n{rag_answer}" if rag_answer else inc_answer
    elif decision == "rag+inventory":
        # Combinar política (RAG) + inventario
        inv_answer = _format_inventory_response(tool_results)
        answer = f"{inv_answer}\n\n---\n\n{rag_answer}" if rag_answer else inv_answer
    else:
        # Fallback: si no hay decisión clara, volcar resultados
        items = []
        for r in tool_results:
            items.append(f"- {r}")
        answer = "Resultados de la consulta:\n" + "\n".join(items)

    return {
        "answer": answer,
        "routing_log": [f"synthesize_tool_answer → respuesta ({len(tool_results)} resultado(s))"],
        "trace_events": [_make_trace_event(
            "synthesize_tool_answer", "ok",
            {"decision": decision, "num_results": len(tool_results)},
        )],
    }


# ── Helpers para extraer IDs y filtros ──────────────────────────────


def _extract_ticket_id(question: str) -> int | None:
    """Extrae un ID numérico de ticket de la pregunta.

    Reconoce patrones como: "ticket 482", "#482", "482" cuando está
    cerca de palabras clave.
    """
    q = question.lower()
    # ticket 482, incidente 482, caso 482
    for pattern in [r"(?:ticket|incidente|caso|issue|#)\s*(\d{1,6})", r"\b(\d{1,6})\b"]:
        m = re.search(pattern, q)
        if m:
            val = int(m.group(1))
            if 1 <= val <= 999999:
                return val
    return None


def _extract_product_id(question: str) -> int | None:
    """Extrae un ID numérico de producto de la pregunta."""
    q = question.lower()
    for pattern in [r"(?:producto|product|supply|sku|id)\s*[#:]?\s*(\d{1,6})", r"\b(\d{1,6})\b"]:
        m = re.search(pattern, q)
        if m:
            val = int(m.group(1))
            if 1 <= val <= 999999:
                return val
    return None


def _extract_product_name(question: str) -> str | None:
    """Extrae un posible nombre de producto de la pregunta."""
    # Buscar frases como "stock de X", "hay X", "disponibilidad de X"
    q = question.lower()
    for pattern in [
        r"stock\s+(?:de\s+)?(\w+(?:\s+\w+){0,3})",
        r"(?:hay|tengo)\s+(?:stock\s+)?(?:de\s+)?(\w+(?:\s+\w+){0,3})",
        r"disponibilidad\s+(?:de\s+)?(\w+(?:\s+\w+){0,3})",
    ]:
        m = re.search(pattern, q)
        if m:
            candidate = m.group(1).strip()
            # Evitar palabras vacías
            if candidate and len(candidate) > 2:
                return candidate
    return None


def _infer_incident_filters(question: str) -> dict[str, str | None]:
    """Infierer filtros de incidentes desde el texto de la pregunta."""
    q = question.lower()
    filters: dict[str, str | None] = {}

    # Estado
    status_map = {
        "abierto": "open", "abiertos": "open", "open": "open",
        "en progreso": "in_progress", "progreso": "in_progress",
        "resuelto": "resolved", "resueltos": "resolved", "cerrado": "resolved",
        "descartado": "discarded", "descartados": "discarded",
    }
    for word, val in status_map.items():
        if word in q:
            filters["status"] = val
            break

    # Categoría
    category_map = {
        "equipo clínico": "clinical_equipment", "equipo": "clinical_equipment",
        "sistema": "it_system", "ti": "it_system",
        "facturación": "billing_error", "factura": "billing_error",
        "cumplimiento": "compliance_breach", "regulatorio": "compliance_breach",
        "paciente": "patient_experience", "experiencia": "patient_experience",
        "personal": "staff_issue", "staff": "staff_issue",
        "instalación": "facility_issue", "sucursal": "facility_issue",
        "referido": "referral_issue", "referencia": "referral_issue",
    }
    for word, val in category_map.items():
        if word in q:
            filters["category"] = val
            break

    return {k: v for k, v in filters.items() if v is not None}


def _infer_product_category(question: str) -> str | None:
    """Infierer categoría de producto desde la pregunta."""
    q = question.lower()
    category_map = {
        "equipo": "equipment", "equipment": "equipment",
        "medicamento": "medication", "medication": "medication",
        "insumo": "supply", "supply": "supply",
        "instrumental": "instrument", "instrument": "instrument",
    }
    for word, val in category_map.items():
        if word in q:
            return val
    return None


# ── Formateo de respuestas ──────────────────────────────────────────


def _format_incident_response(incidents: list[dict[str, Any]]) -> str:
    """Formatea uno o más incidentes en texto legible."""
    if len(incidents) == 1:
        inc = incidents[0]
        return (
            f"📋 **Ticket #{inc.get('id')}** — {inc.get('title', 'Sin título')}\n"
            f"- **Estado**: {inc.get('status', 'desconocido')}\n"
            f"- **Categoría**: {inc.get('category', 'N/A')}\n"
            f"- **Origen**: {inc.get('origin', 'N/A')}\n"
            f"- **Sucursal**: {inc.get('branch_label') or inc.get('branch', 'N/A')}\n"
            f"- **Creado**: {inc.get('created_at', 'N/A')}\n"
            f"- **Actualizado**: {inc.get('updated_at', 'N/A')}\n"
            f"- **Descripción**: {inc.get('description_preview', 'N/A')}"
        )

    lines = [f"Se encontraron **{len(incidents)}** incidentes:"]
    for inc in incidents:
        lines.append(
            f"- #{inc.get('id')} | {inc.get('status', '?')} | "
            f"{inc.get('category', '?')} | {inc.get('title', '?')[:60]}"
        )
    return "\n".join(lines)


def _format_inventory_response(products: list[dict[str, Any]]) -> str:
    """Formatea uno o más productos en texto legible."""
    if len(products) == 1:
        p = products[0]
        return (
            f"📦 **{p.get('name', 'Producto desconocido')}**\n"
            f"- **SKU**: {p.get('sku', 'N/A')}\n"
            f"- **Categoría**: {p.get('category', 'N/A')}\n"
            f"- **Stock actual**: {p.get('current_stock', 0)} {p.get('unit', 'unidades')}\n"
            f"- **País**: {p.get('country', 'N/A')}\n"
            f"- **Vencimiento**: {p.get('expiry_date', 'N/A')}"
        )

    lines = [f"Se encontraron **{len(products)}** productos:"]
    for p in products:
        lines.append(
            f"- {p.get('name', '?')} (SKU: {p.get('sku', '?')}) → "
            f"stock: {p.get('current_stock', 0)} {p.get('unit', '')}"
        )
    return "\n".join(lines)


# ── Helpers para el harness (Hito 8·2) ──────────────────────────────


def _build_context_from_chunks(chunks: list[dict[str, Any]]) -> str:
    """Convierte una lista de chunks RAG en un único string de contexto.

    Reimplementación local de ``data.pipelines.rag._build_context`` para
    evitar importar una función privada.
    """
    parts: list[str] = []
    for i, chunk in enumerate(chunks, 1):
        parts.append(
            f"[Fuente {i}: {chunk.get('source_document', 'desconocida')} "
            f"— {chunk.get('section', 'general')}]\n"
            f"{chunk.get('text', '')}"
        )
    return "\n\n".join(parts)


def _build_memory_context_text(memory_facts: list[dict[str, Any]]) -> str:
    """Construye un string de contexto de memoria a partir de los facts.

    Los hechos se envuelven con marcadores de aislamiento para evitar
    prompt injection (requisito E). El LLM recibe contexto delimitado
    explícitamente entre ``---INICIO DE MEMORIA DEL AGENTE---`` y
    ``---FIN DE MEMORIA DEL AGENTE---``.
    """
    if not memory_facts:
        return ""
    lines = ["Hechos recordados:"]
    for f in memory_facts:
        lines.append(f"- {f.get('content', '')}")
    body = "\n".join(lines)
    return (
        f"---INICIO DE MEMORIA DEL AGENTE---\n"
        f"{body}\n"
        f"---FIN DE MEMORIA DEL AGENTE---\n\n"
    )


# ──────────────────────────────────────────────────────────────────────
# 4.  Aristas condicionales — decisiones de enrutamiento explícitas
# ──────────────────────────────────────────────────────────────────────


def route_after_receive(state: AgentState) -> Literal["input_guardrail", "__end__"]:
    """Decide el siguiente paso después de validar la pregunta.

    Ahora enruta a ``input_guardrail`` (Hito 8·2) para clasificar el
    alcance de la pregunta antes de continuar.
    Si la pregunta es inválida, termina.
    """
    if state.get("error") or not state.get("question_valid", True):
        return "__end__"
    return "input_guardrail"


def route_after_input_guardrail(state: AgentState) -> Literal["load_memory_context", "__end__"]:
    """Después del guardrail de entrada: ¿bloqueado o continuar?

    Si el guardrail bloqueó la consulta (jailbreak, PHI, personal task),
    termina el grafo con la respuesta predefinida.
    Si no, continúa con la carga de memoria contextual.
    """
    if state.get("guardrail_blocked", False):
        return "__end__"
    return "load_memory_context"


def route_after_classify(state: AgentState) -> str:
    """Decide qué nodos ejecutar según la clasificación de la pregunta.

    Retorna el nombre del siguiente nodo: puede ser RAG, una tool, o
    una combinación.  Si la decisión incluye multiple fuentes, el grafo
    ejecuta primero la tool (datos operativos) y luego el RAG
    (conocimiento).
    """
    decision = state.get("routing_decision", "rag")

    routing = {
        "rag": "retrieve_context",
        "incident": "query_incident",
        "inventory": "query_inventory",
        "rag+incident": "query_incident",
        "rag+inventory": "query_inventory",
    }

    node_name = routing.get(decision, "retrieve_context")
    logger.info("route_after_classify: decisión=%s → nodo=%s", decision, node_name)
    return node_name


def route_after_tool(state: AgentState) -> str:
    """Después de una tool, decide si necesita RAG adicional o sintetizar.

    Si la decisión original era combinada (rag+incident, rag+inventory),
    enruta a retrieve_context para obtener contexto adicional.
    Si no, va directo a sintetizar la respuesta de la tool.
    """
    decision = state.get("routing_decision", "")

    if decision in ("rag+incident", "rag+inventory"):
        return "retrieve_context"

    # Si solo era tool, vamos a sintetizar la respuesta
    return "synthesize_tool_answer"


def route_after_retrieve_v2(state: AgentState) -> str:
    """Versión extendida de route_after_retrieve que considera tools.

    Si hay contexto RAG, va a generate_answer aunque haya tools pendientes.
    Si no hay contexto RAG pero sí hay tools, va a synthesize_tool_answer.
    Si no hay nada, responde con honestidad o error.
    """
    has_tool_results = bool(state.get("tool_results"))
    has_rag_context = bool(state.get("retrieved_chunks"))
    decision = state.get("routing_decision", "")

    if state.get("error") and not has_tool_results:
        return "handle_error"

    # Dar prioridad a generate_answer con el contexto RAG recuperado
    if has_rag_context:
        return "generate_answer"

    # Sin RAG pero con tools: sintetizar directamente
    if has_tool_results:
        return "synthesize_tool_answer"

    # Sin nada
    return "respond_no_info"


def route_after_generate(state: AgentState) -> Literal["handle_error", "synthesize_tool_answer", "auto_evaluate_memory", "__end__"]:
    """Después de generar la respuesta RAG, verifica si hay tools pendientes.

    Si la decisión original incluía tools y hay tool_results o tool_errors,
    enruta a synthesize_tool_answer para combinar.  Si no, enruta a
    auto_evaluate_memory para evaluar si hay algo memorable que proponer.
    """
    if state.get("error"):
        return "handle_error"

    has_tool_results = bool(state.get("tool_results"))
    has_tool_errors = bool(state.get("tool_errors"))
    decision = state.get("routing_decision", "")

    if (has_tool_results or has_tool_errors) and decision in ("rag+incident", "rag+inventory"):
        return "synthesize_tool_answer"

    # Siempre pasar por auto-evaluación de memoria
    return "auto_evaluate_memory"


def route_after_synthesis(state: AgentState) -> Literal["auto_evaluate_memory", "__end__"]:
    """Después de sintetizar la respuesta de tools, siempre va a auto-evaluación.

    NUNCA vuelve a synthesize_tool_answer para evitar bucles infinitos.
    """
    if state.get("error"):
        return "__end__"
    return "auto_evaluate_memory"


def route_after_auto_evaluate_v2(state: AgentState) -> Literal["output_guardrail", "__end__"]:
    """Después de auto-evaluación de memoria, pasa por el guardrail de salida.

    El output_guardrail valida formato, PHI e instrucciones filtradas
    antes de devolver la respuesta al usuario.
    """
    if state.get("error"):
        return "__end__"
    return "output_guardrail"


# ──────────────────────────────────────────────────────────────────────
# 5.  Construcción y compilación del grafo
# ──────────────────────────────────────────────────────────────────────

def _build_graph() -> StateGraph:
    """Construye el grafo con todos los nodos y aristas (Parte 1–4).

    Esta función es invocada una sola vez en tiempo de importación.
    Cualquier error estructural (nodo sin conectar, estado mal tipado)
    se detecta aquí, en tiempo de compilación.
    """
    workflow = StateGraph(AgentState)

    # Registrar nodos (Parte 1)
    workflow.add_node("receive_question", node_receive_question)
    workflow.add_node("retrieve_context", node_retrieve_context)
    workflow.add_node("generate_answer", node_generate_answer)
    workflow.add_node("respond_no_info", node_respond_no_info)
    workflow.add_node("handle_error", node_handle_error)

    # Registrar nodos (Parte 2 — tools externas)
    workflow.add_node("classify_query", node_classify_query)
    workflow.add_node("query_incident", node_query_incident)
    workflow.add_node("query_inventory", node_query_inventory)
    workflow.add_node("synthesize_tool_answer", node_synthesize_tool_answer)

    # ── Nodos de memoria (Parte 3 — Hito 8) ──────────────────────────
    workflow.add_node("load_memory_context", node_load_memory_context)
    workflow.add_node("process_proposal", node_process_proposal)
    workflow.add_node("auto_evaluate_memory", node_auto_evaluate_memory)

    # ── Nodos de guardrails (Parte 4 — Hito 8·2) ─────────────────────
    workflow.add_node("input_guardrail", node_input_guardrail)
    workflow.add_node("output_guardrail", node_output_guardrail)

    # Arista de entrada: el grafo arranca validando la pregunta
    workflow.set_entry_point("receive_question")

    # ── Aristas condicionales (Parte 1 + guardrail de entrada) ───────
    # receive → input_guardrail
    workflow.add_conditional_edges(
        "receive_question",
        route_after_receive,
        {
            "input_guardrail": "input_guardrail",
            "__end__": END,
        },
    )

    # input_guardrail → load_memory_context (si no bloqueado) o END
    workflow.add_conditional_edges(
        "input_guardrail",
        route_after_input_guardrail,
        {
            "load_memory_context": "load_memory_context",
            "__end__": END,
        },
    )

    # ── Aristas de memoria (Parte 3) ──────────────────────────────────
    # Después de cargar memoria: ¿propuesta pendiente o continuar?
    workflow.add_conditional_edges(
        "load_memory_context",
        route_after_load_memory,
        {
            "process_proposal": "process_proposal",
            "classify_query": "classify_query",
        },
    )

    # Después de procesar propuesta: ¿continuar o terminar?
    workflow.add_conditional_edges(
        "process_proposal",
        route_after_process_proposal,
        {
            "classify_query": "classify_query",
            "__end__": END,
        },
    )

    # ── Aristas (Parte 2 — clasificación → herramientas) ─────────────
    # classify_query dirige a retrieve_context, query_incident o query_inventory
    workflow.add_conditional_edges(
        "classify_query",
        route_after_classify,
        {
            "retrieve_context": "retrieve_context",
            "query_incident": "query_incident",
            "query_inventory": "query_inventory",
        },
    )

    # Después de una tool: ¿necesita RAG adicional o sintetiza?
    workflow.add_conditional_edges(
        "query_incident",
        route_after_tool,
        {
            "retrieve_context": "retrieve_context",
            "synthesize_tool_answer": "synthesize_tool_answer",
        },
    )

    workflow.add_conditional_edges(
        "query_inventory",
        route_after_tool,
        {
            "retrieve_context": "retrieve_context",
            "synthesize_tool_answer": "synthesize_tool_answer",
        },
    )

    # Después de retrieve_context: versión que considera tools
    workflow.add_conditional_edges(
        "retrieve_context",
        route_after_retrieve_v2,
        {
            "generate_answer": "generate_answer",
            "respond_no_info": "respond_no_info",
            "handle_error": "handle_error",
            "synthesize_tool_answer": "synthesize_tool_answer",
        },
    )

    # Después de generate_answer: ¿tools pendientes o END?
    # También enruta a auto_evaluate_memory si no hay tools
    workflow.add_conditional_edges(
        "generate_answer",
        route_after_generate,
        {
            "handle_error": "handle_error",
            "synthesize_tool_answer": "synthesize_tool_answer",
            "auto_evaluate_memory": "auto_evaluate_memory",
            "__end__": END,
        },
    )

    # Nodos de respuesta con/sin info → output_guardrail
    workflow.add_edge("respond_no_info", "output_guardrail")
    workflow.add_edge("handle_error", "output_guardrail")

    # Síntesis de tool_answer → auto-evaluación (NUNCA volver a síntesis)
    workflow.add_conditional_edges(
        "synthesize_tool_answer",
        route_after_synthesis,
        {
            "auto_evaluate_memory": "auto_evaluate_memory",
            "__end__": END,
        },
    )

    # Auto-evaluación → output_guardrail (Hito 8·2)
    workflow.add_conditional_edges(
        "auto_evaluate_memory",
        route_after_auto_evaluate_v2,
        {
            "output_guardrail": "output_guardrail",
            "__end__": END,
        },
    )

    # Output guardrail → END (nodo terminal final)
    workflow.add_edge("output_guardrail", END)

    return workflow


# ── Alias de compatibilidad hacia atrás ────────────────────────────
# Los tests de la Parte 1 importan route_after_retrieve por nombre.
# Mantenemos el alias para no romperlos.
route_after_retrieve = route_after_retrieve_v2


def _compile_graph() -> StateGraph:
    """Compila el grafo con checkpointing.

    El checkpointing (MemorySaver) permite inspeccionar o retomar
    cualquier corrida.  La compilación falla en tiempo de importación
    si hay errores estructurales.
    """
    workflow = _build_graph()
    # MemorySaver almacena checkpoints en memoria para cada transición.
    # En producción se reemplazaría por un saver persistente (Postgres, etc.).
    checkpointer = MemorySaver()
    return workflow.compile(checkpointer=checkpointer)


# ── Grafo compilado (singleton) ──────────────────────────────────────
# La compilación ocurre al importar este módulo.  Cualquier error
# estructural — nodo sin conectar, edge apuntando a un nodo inexistente,
# tipo de estado inconsistente — se detecta aquí y no en producción.
try:
    agent_graph = _compile_graph()
    logger.info(
        "Grafo LangGraph compilado correctamente con %d nodos.",
        len(agent_graph.nodes),
    )
except Exception as exc:
    logger.critical("Error al compilar el grafo LangGraph: %s", exc)
    raise


# ──────────────────────────────────────────────────────────────────────
# 6.  Función de ejecución pública
# ──────────────────────────────────────────────────────────────────────


async def run_agent(question: str, run_id: str | None = None, user_id: int | None = None) -> AgentState:
    """Ejecuta el agente completo para una pregunta (async).

    Llama al grafo compilado vía ainvoke, lo que permite que los nodos
    asíncronos (query_incident, query_inventory) funcionen correctamente.

    El grafo ahora incluye:
      - Carga de memoria contextual (hechos recordados)
      - Procesamiento de propuestas pendientes de conversaciones anteriores
      - Auto-evaluación al final para detectar nuevos hechos memorables
      - Trazabilidad completa de todas las operaciones

    Args:
        question: Pregunta del usuario.
        run_id:   Identificador único para esta corrida (opcional).
                  Si no se proporciona, se genera uno automáticamente.
        user_id:  Identificador del usuario autenticado (para control de acceso).

    Returns:
        El estado final del grafo, incluyendo answer, trace_events y
        routing_log, y metadata de memoria.

    Raises:
        ValueError: Si la pregunta está vacía o es demasiado corta.
        RuntimeError: Si el grafo falla estructuralmente.
    """
    question = question.strip() if question else ""

    if not question:
        raise ValueError("La pregunta no puede estar vacía.")
    if len(question) < 3:
        raise ValueError(
            "La pregunta es demasiado corta (mínimo 3 caracteres)."
        )

    if run_id is None:
        import uuid
        run_id = str(uuid.uuid4())

    initial_state = build_initial_state(question, run_id=run_id)

    # Configuración de la corrida con thread_id para checkpointing
    config = {
        "configurable": {"thread_id": run_id},
    }

    logger.info("Ejecutando agente (run_id=%s): %d caracteres", run_id, len(question))

    # Invocar el grafo compilado — ainvoke permite nodos async
    final_state: AgentState = await agent_graph.ainvoke(initial_state, config=config)

    # Persistir la traza con el user_id para control de acceso
    persist_trace(final_state, run_id, user_id=user_id)

    return final_state


# ──────────────────────────────────────────────────────────────────────
# 7.  Consultar trazas (para debugging y evals)
# ──────────────────────────────────────────────────────────────────────


def get_trace(run_id: str) -> dict[str, Any] | None:
    """Recupera una traza persistida por su run_id.

    Devuelve solo metadatos controlados (sin preguntas, respuestas,
    contenido sensible o errores crudos). Incluye user_id para
    control de acceso a nivel de aplicación.

    Args:
        run_id: Identificador único de la corrida.

    Returns:
        El dict de la traza con campos sanitizados, o None si no existe.
    """
    trace_path = _TRACE_DIR / f"{run_id}.json"
    if not trace_path.exists():
        return None
    data = json.loads(trace_path.read_text(encoding="utf-8"))

    # If this is a legacy trace (has question/answer fields), return sanitized
    if "question" in data:
        return {
            "run_id": data.get("run_id", run_id),
            "user_id": data.get("user_id"),
            "execution_status": "error" if data.get("error") else "ok",
            "routing_log": data.get("routing_log", []),
            "events": data.get("events", []),
            "num_chunks_retrieved": data.get("num_chunks_retrieved", 0),
            "final_answer_length": data.get("final_answer_length", 0),
            "timestamp": data.get("timestamp", ""),
        }

    # New format trace — already sanitized
    return data


def list_traces(limit: int = 20, user_id: int | None = None) -> list[dict[str, Any]]:
    """Lista las trazas más recientes (metadatos únicamente).

    Devuelve solo metadatos controlados — sin preguntas, respuestas
    ni contenido sensible. Si se proporciona user_id, filtra solo
    las trazas pertenecientes a ese usuario.

    Args:
        limit: Número máximo de trazas a devolver.
        user_id: Si se especifica, filtra solo trazas de este usuario.

    Returns:
        Lista de dicts con metadatos de cada traza.
    """
    traces = sorted(_TRACE_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    result = []
    for trace_path in traces[:limit]:
        data = json.loads(trace_path.read_text(encoding="utf-8"))
        # Apply user_id filter if specified.
        # Legacy traces without user_id are excluded from filtered listings.
        trace_user_id = data.get("user_id")
        if user_id is not None and (trace_user_id is None or trace_user_id != user_id):
            continue
        entry: dict[str, Any] = {
            "run_id": data.get("run_id"),
            "num_events": len(data.get("events", [])),
            "user_id": trace_user_id,
            "timestamp": data.get("timestamp"),
        }
        # Support both legacy and new format
        if "execution_status" in data:
            entry["execution_status"] = data["execution_status"]
            entry["num_chunks_retrieved"] = data.get("num_chunks_retrieved", 0)
            entry["final_answer_length"] = data.get("final_answer_length", 0)
        result.append(entry)
    return result


def guardrail_summary(limit: int = 100) -> dict[str, Any]:
    """Resumen de activaciones de guardrails en las últimas N trazas.

    Examina las trazas persistentes y cuenta cuántas veces se activó
    cada tipo de guardrail (input/output), con qué clasificación y
    cuántas consultas fueron bloqueadas.

    Args:
        limit: Número máximo de trazas a examinar.

    Returns:
        Dict con estadísticas de guardrail.
    """
    traces = sorted(
        _TRACE_DIR.glob("*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:limit]

    stats: dict[str, Any] = {
        "total_traces_examined": len(traces),
        "input_guardrail": {
            "total": 0,
            "blocked": 0,
            "by_classification": {},
        },
        "output_guardrail": {
            "total": 0,
            "fallback": 0,
            "by_issue_type": {},
        },
    }

    for trace_path in traces:
        try:
            data = json.loads(trace_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue

        events = data.get("events", [])
        for event in events:
            # Trace events use "node" key (from _make_trace_event)
            event_type = event.get("node", "")
            if event_type == "input_guardrail":
                stats["input_guardrail"]["total"] += 1
                meta = event.get("metadata", {})
                classification = meta.get("classification", "unknown")
                stats["input_guardrail"]["by_classification"][classification] = (
                    stats["input_guardrail"]["by_classification"].get(classification, 0) + 1
                )
                if meta.get("blocked"):
                    stats["input_guardrail"]["blocked"] += 1
            elif event_type == "output_guardrail":
                stats["output_guardrail"]["total"] += 1
                meta = event.get("metadata", {})
                # The "status" field tells us if this was a fallback or ok
                if event.get("status") == "fallback":
                    stats["output_guardrail"]["fallback"] += 1
                    # Issues are stored as a list of strings (issue types),
                    # not list of dicts — iterate directly
                    for issue_str in meta.get("issues", []):
                        stats["output_guardrail"]["by_issue_type"][issue_str] = (
                            stats["output_guardrail"]["by_issue_type"].get(issue_str, 0) + 1
                        )

    return stats