"""ChatSessionManager — Singleton gestor de sesiones de chat.

Orquesta el ciclo de vida de cada sesión:
  - Creación y recuperación de ChatSessionState
  - Ejecución del agente LangGraph en modo streaming (astream_events)
  - Publicación de tokens en el pub/sub de la sesión
  - Manejo de interrupciones (cancelación del stream y nuevo turno)

Arquitectura:
  ChatSessionManager (singleton)
    ├── sesiones: dict[session_id → ChatSessionState]
    ├── hubs: dict[session_id → ChatSessionPubSub]
    ├── tasks: dict[session_id → asyncio.Task]  # generación en curso
    └── cancel_events: dict[session_id → asyncio.Event]  # señal de cancelación
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from services.agent.chat.models import (
    ChatMessage,
    ChatSessionState,
    EventPayload,
    make_token_chunk,
    make_generation_completed,
    make_generation_interrupted,
    make_session_snapshot,
    make_error,
)
from services.agent.chat.pubsub import ChatSessionPubSub
from services.agent.chat.streaming_rag import stream_generate_answer
from services.agent.graph import agent_graph, build_initial_state
from data.pipelines.rag import retrieve
from services.agent.guardrails import build_system_prompt

logger = logging.getLogger(__name__)


class ChatSessionManager:
    """Singleton que gestiona todas las sesiones de chat activas.

    Métodos públicos:
      get_or_create_session(session_id, user_id) → ChatSessionState
      subscribe(session_id, queue) → None
      unsubscribe(session_id, queue) → None
      handle_user_message(session_id, text) → None
      handle_interrupt(session_id, new_input) → None
      get_snapshot(session_id) → EventPayload
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        # Estado persistente de las sesiones (en memoria)
        self._sessions: dict[str, ChatSessionState] = {}
        # Hubs pub/sub por sesión
        self._hubs: dict[str, ChatSessionPubSub] = {}
        # Tareas de generación en curso por sesión
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # Señal de cancelación por sesión
        self._cancel_events: dict[str, asyncio.Event] = {}

    # ── Sesiones ─────────────────────────────────────────────────────

    async def get_or_create_session(
        self,
        session_id: str,
        user_id: str,
    ) -> ChatSessionState:
        """Recupera una sesión existente o crea una nueva."""
        async with self._lock:
            if session_id not in self._sessions:
                self._sessions[session_id] = ChatSessionState(
                    session_id=session_id,
                    user_id=user_id,
                )
                self._hubs[session_id] = ChatSessionPubSub(session_id)
                self._cancel_events[session_id] = asyncio.Event()
                logger.info(
                    "Sesión creada: session_id=%s user_id=%s",
                    session_id,
                    user_id,
                )
            return self._sessions[session_id]

    # ── Pub/Sub ──────────────────────────────────────────────────────

    async def subscribe(
        self,
        session_id: str,
        queue: asyncio.Queue[str],
    ) -> None:
        """Suscribe una cola (WebSocket) al canal pub/sub de la sesión."""
        hub = await self._get_hub(session_id)
        await hub.subscribe(queue)

    async def unsubscribe(
        self,
        session_id: str,
        queue: asyncio.Queue[str],
    ) -> None:
        """Elimina una cola (WebSocket) del canal pub/sub de la sesión."""
        hub = await self._get_hub(session_id)
        await hub.unsubscribe(queue)

    async def _get_hub(self, session_id: str) -> ChatSessionPubSub:
        """Retorna el hub pub/sub de la sesión (lo crea si no existe)."""
        async with self._lock:
            if session_id not in self._hubs:
                self._hubs[session_id] = ChatSessionPubSub(session_id)
            return self._hubs[session_id]

    # ── Mensajes de usuario ──────────────────────────────────────────

    async def handle_user_message(
        self,
        session_id: str,
        text: str,
    ) -> None:
        """Procesa un mensaje de usuario: lo guarda y arranca generación."""
        session = await self._get_session(session_id)

        # Añadir el mensaje del usuario al historial
        session.add_message(role="user", content=text, status="completed")

        # Arrancar la generación del asistente
        await self._start_generation(session_id)

    # ── Interrupción ─────────────────────────────────────────────────

    async def _cancel_generation(self, session_id: str) -> None:
        """Señaliza y espera la cancelación de la generación en curso.

        Compartido por ``handle_interrupt`` y ``stop_generation_only``.
        """
        session = await self._get_session(session_id)

        # Señalizar cancelación
        cancel_event = self._cancel_events.get(session_id)
        if cancel_event:
            cancel_event.set()

        # Publicar evento de interrupción
        current_msg_id = session.current_message_id
        if current_msg_id:
            hub = await self._get_hub(session_id)
            await hub.publish(
                make_generation_interrupted(session_id, current_msg_id)
            )

        # Cancelar la tarea asyncio (fuerza CancelledError en el generador)
        task = self._tasks.get(session_id)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        session.status = "interrupted"

        # Marcar mensaje parcial como interrupted
        current = session.get_current_message()
        if current:
            current.status = "interrupted"

    async def stop_generation_only(self, session_id: str) -> None:
        """Detiene la generación en curso sin arrancar un nuevo turno.

        A diferencia de ``handle_interrupt``, no añade un mensaje de
        usuario al historial ni arranca nueva generación. Útil para el
        botón "Stop" del frontend que solo quiere detener sin redirigir.

        El contenido parcial acumulado se preserva en el historial con
        status="interrupted".
        """
        await self._cancel_generation(session_id)

        session = await self._get_session(session_id)
        session.current_message_id = None
        session.status = "active"

        cancel_event = self._cancel_events.get(session_id)
        if cancel_event:
            cancel_event.clear()

        logger.info("Generación detenida (stop-only) para sesión %s", session_id)

    async def handle_interrupt(
        self,
        session_id: str,
        new_input: str,
    ) -> None:
        """Interrumpe la generación en curso y arranca un nuevo turno.

        A diferencia de ``stop_generation_only``, esta versión añade el
        nuevo input del usuario al historial y arranca una nueva
        generación (interrupción con redirección).

        Flujo:
          1. Señalizar cancelación (asyncio.Event).
          2. Publicar generation_interrupted.
          3. Marcar el mensaje parcial como "interrupted".
          4. Añadir el nuevo input del usuario al historial.
          5. Esperar a que la tarea anterior termine.
          6. Arrancar nuevo turno de generación.
        """
        session = await self._get_session(session_id)

        await self._cancel_generation(session_id)

        # Resetear estado de cancelación para el nuevo turno
        session.current_message_id = None
        session.status = "active"

        cancel_event = self._cancel_events.get(session_id)
        if cancel_event:
            cancel_event.clear()

        # Añadir nuevo input del usuario
        session.add_message(role="user", content=new_input, status="completed")

        # Arrancar nuevo turno
        await self._start_generation(session_id)

    # ── Snapshot ─────────────────────────────────────────────────────

    async def get_snapshot(self, session_id: str) -> EventPayload:
        """Retorna el evento session_snapshot con el historial completo."""
        session = await self._get_session(session_id)
        return make_session_snapshot(session)

    # ── Generación (streaming) ───────────────────────────────────────

    async def _start_generation(self, session_id: str) -> None:
        """Arranca una tarea asíncrona que ejecuta el agente en modo streaming."""
        session = await self._get_session(session_id)

        # Crear mensaje del asistente (inicialmente vacío, status="streaming")
        assistant_msg = session.add_message(role="assistant", content="", status="streaming")
        session.current_message_id = assistant_msg.message_id

        # Crear tarea asyncio para la generación
        task = asyncio.create_task(
            self._run_agent_stream(session_id, assistant_msg.message_id)
        )
        async with self._lock:
            # Cancelar tarea previa si existe
            old_task = self._tasks.get(session_id)
            if old_task and not old_task.done():
                old_task.cancel()
                try:
                    await old_task
                except asyncio.CancelledError:
                    pass
            self._tasks[session_id] = task

    async def _run_agent_stream(
        self,
        session_id: str,
        message_id: str,
    ) -> None:
        """Ejecuta el agente en dos fases y publica tokens en streaming real.

        Fase 1 — Stream real:
          Recupera contexto RAG y llama al LLM con ``stream=True`` para
          emitir tokens uno por uno vía pub/sub. Esto da al usuario la
          experiencia de ver la respuesta mientras se genera.

        Fase 2 — Grafo completo:
          Ejecuta ``agent_graph.ainvoke()`` para procesar memoria
          (auto-evaluación, propuestas) y guardrails de salida. La
          respuesta del grafo no se re-emite (ya se mostró en Fase 1).

        El thread_id se iguala al session_id para permitir rehidratación
        del checkpoint al reconectar (BRIEFING Parte 2 §3).

        Soporta cancelación vía ``asyncio.CancelledError`` (interrupción).
        """
        session = await self._get_session(session_id)
        hub = await self._get_hub(session_id)

        # ── Obtener pregunta ─────────────────────────────────────────
        user_messages = [m for m in session.messages if m.role == "user"]
        if not user_messages:
            await hub.publish(make_error(session_id, "No hay mensaje de usuario para procesar."))
            return

        question = user_messages[-1].content

        sequence = 0
        accumulated_answer = ""

        try:
            # ══════════════════════════════════════════════════════════
            # FASE 1 — Streaming real token a token
            # ══════════════════════════════════════════════════════════
            # Recuperamos contexto RAG directamente (igual que haría
            # node_retrieve_context en el grafo) y luego llamamos al LLM
            # con stream=True para emitir tokens en vivo.
            # ══════════════════════════════════════════════════════════

            # 1a. Recuperar fragmentos RAG
            chunks: list[dict] = []
            try:
                chunks = retrieve(question, k=5, min_score=0.3)
            except Exception as exc:
                logger.warning("Error en retrieve para streaming: %s", exc)

            # 1b. Obtener hechos de memoria para enriquecer el streaming
            memory_facts: list[dict] = []
            try:
                from services.agent.memory.store import get_all_facts
                facts = get_all_facts(user_id=session.user_id)
                if facts:
                    memory_facts = [
                        {"fact": f.get("fact", f.get("text", ""))}
                        for f in facts
                        if f.get("fact", f.get("text", ""))
                    ]
            except Exception:
                pass

            # 1c. Build system prompt (mismo que node_generate_answer)
            system_instructions = build_system_prompt()

            # 1d. Stream tokens
            cancel_event = self._cancel_events.get(session_id)
            async for token in stream_generate_answer(
                question=question,
                chunks=chunks,
                memory_facts=memory_facts,
                system_role_message=system_instructions,
            ):
                # Verificar cancelación (interrupción del usuario)
                if cancel_event and cancel_event.is_set():
                    logger.info("Streaming cancelado para sesión %s", session_id)
                    break

                if token:
                    sequence += 1
                    accumulated_answer += token
                    await hub.publish(
                        make_token_chunk(session_id, token, sequence, message_id)
                    )
                    await asyncio.sleep(0)  # yield control

            # Si nos interrumpieron, no continuar a Fase 2
            if cancel_event and cancel_event.is_set():
                # Marcar como interrumpido (el interrupt handler ya hizo
                # esto, pero por si acaso)
                session_msg = session.get_current_message()
                if session_msg:
                    session_msg.content = accumulated_answer
                    session_msg.status = "interrupted"
                return

            # Actualizar el mensaje en historial con la respuesta completa
            session_msg = session.get_current_message()
            if session_msg:
                session_msg.content = accumulated_answer
                session_msg.status = "completed"

            # ── Publicar completion ──────────────────────────────────
            await hub.publish(make_generation_completed(session_id, message_id))
            logger.info(
                "Streaming completado: session=%s msg=%s tokens=%d",
                session_id,
                message_id,
                sequence,
            )

            # ══════════════════════════════════════════════════════════
            # FASE 2 — Grafo completo (memoria + guardrails)
            # ══════════════════════════════════════════════════════════
            # Ejecutamos el grafo completo para que procese memoria
            # (auto-evaluación, propuestas) y guardrails de salida.
            # La respuesta del grafo NO se muestra al usuario (ya se
            # emitió en Fase 1), pero necesitamos que el grafo corra
            # para mantener el checkpoint y las trazas.
            # ══════════════════════════════════════════════════════════
            try:
                # Pasar la respuesta ya stremeada para que el grafo NO
                # regenere desde cero. El nodo generate_answer usará
                # este valor como respuesta final si ya existe.
                config = {"configurable": {"thread_id": session_id}}
                initial_state = build_initial_state(question, run_id=session_id)
                initial_state["answer"] = accumulated_answer
                # Pasar los chunks ya recuperados para evitar
                # una segunda llamada a retrieve() dentro del grafo.
                initial_state["retrieved_chunks"] = chunks
                final_state = await agent_graph.ainvoke(initial_state, config=config)

                # La respuesta del grafo ya no se sobreescribe sobre
                # la del stream — el usuario vio la respuesta stremeada
                # y esa es la que queda. El grafo solo corre para
                # memoria (auto-evaluación, propuestas) y guardrails.
                graph_answer = final_state.get("answer", "")
                if graph_answer and graph_answer != accumulated_answer:
                    logger.debug(
                        "Fase 2 generó respuesta distinta (graph=%d chars) "
                        "pero se preserva la del stream (%d chars) "
                        "para la sesión %s",
                        len(graph_answer),
                        len(accumulated_answer),
                        session_id,
                    )
            except Exception as exc:
                # La Fase 2 es complementaria — si falla, el streaming
                # ya se mostró al usuario, no bloqueamos
                logger.warning(
                    "Fase 2 (grafo completo) falló para sesión %s: %s",
                    session_id,
                    exc,
                )

        except asyncio.CancelledError:
            logger.info("Generación cancelada por interrupt: session=%s", session_id)
            session_msg = session.get_current_message()
            if session_msg:
                session_msg.content = accumulated_answer
                session_msg.status = "interrupted"
            raise
        except Exception as exc:
            logger.error("Error en generación streaming: %s", exc, exc_info=True)
            await hub.publish(make_error(session_id, f"Error del agente: {exc}"))
            session_msg = session.get_current_message()
            if session_msg:
                session_msg.content = accumulated_answer
                session_msg.status = "interrupted"

    # ── Helpers internos ─────────────────────────────────────────────

    async def _get_session(self, session_id: str) -> ChatSessionState:
        """Retorna la sesión o lanza KeyError si no existe."""
        async with self._lock:
            if session_id not in self._sessions:
                raise KeyError(f"Sesión no encontrada: {session_id}")
            return self._sessions[session_id]

    async def close_session(self, session_id: str) -> None:
        """Cierra una sesión y cancela su generación en curso."""
        async with self._lock:
            task = self._tasks.pop(session_id, None)
            if task and not task.done():
                task.cancel()
            self._sessions.pop(session_id, None)
            self._hubs.pop(session_id, None)
            self._cancel_events.pop(session_id, None)
            logger.info("Sesión cerrada: %s", session_id)


# ── Singleton ────────────────────────────────────────────────────────

_instance: ChatSessionManager | None = None


def get_chat_manager() -> ChatSessionManager:
    """Factoría singleton del ChatSessionManager."""
    global _instance
    if _instance is None:
        _instance = ChatSessionManager()
    return _instance