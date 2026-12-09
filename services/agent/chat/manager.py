"""ChatSessionManager â€” Singleton gestor de sesiones de chat.

Orquesta el ciclo de vida de cada sesión:
  - Creación y recuperación de ChatSessionState
  - Ejecución del agente LangGraph en segundo plano (`agent_graph.ainvoke`)
  - Generación completa -> validación -> transmisión
  - Publicación de tokens en el pub/sub de la sesión, únicamente
    después de su validación
  - Manejo de interrupciones (cancelación del stream y nuevo turno)

Arquitectura:
  ChatSessionManager (singleton)
    +-- sesiones: dict[session_id --> ChatSessionState]
    +-- hubs: dict[session_id --> ChatSessionPubSub]
    +-- tasks: dict[session_id --> asyncio.Task]   # generación en curso
    +-- cancel_events: dict[session_id --> asyncio.Event]  # señal de cancelación
    +-- closing_sessions: set[str]  # sesiones en proceso de cierre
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
    make_message_updated,
    make_session_snapshot,
    make_error,
)
from services.agent.chat.pubsub import ChatSessionPubSub
from services.agent.chat.streaming_rag import (
    generate_full_answer,
    StreamError,
)
from services.agent.graph import agent_graph, build_initial_state
from data.pipelines.rag import retrieve
from services.agent.guardrails import build_system_prompt
from services.agent.guardrails.output_guard import validate_output

logger = logging.getLogger(__name__)


class ChatSessionManager:
    """Singleton que gestiona todas las sesiones de chat activas.

    Métodos públicos:
      get_or_create_session(session_id, user_id) -> ChatSessionState
      subscribe(session_id, queue) -> None
      unsubscribe(session_id, queue) -> None
      handle_user_message(session_id, text) -> None
      handle_interrupt(session_id, new_input) -> None
      stop_generation_only(session_id) -> None
      get_snapshot(session_id) -> EventPayload
      close_session(session_id) -> None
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
        # Sesiones que están siendo cerradas (evita nuevas generaciones)
        self._closing_sessions: set[str] = set()

    # -------------------------------------------------------------------------
    # Sesiones
    # -------------------------------------------------------------------------

    async def get_or_create_session(
        self,
        session_id: str,
        user_id: str,
    ) -> ChatSessionState:
        """Recupera una sesión existente o la crea si no existe.

        Si la sesión ya existe, verifica que pertenezca al mismo
        ``user_id``. Si un usuario distinto intenta acceder a la misma
        sesión, lanza ``PermissionError``.
        """
        async with self._lock:
            if session_id in self._closing_sessions:
                raise RuntimeError("La sesión se está cerrando.")

            if session_id in self._sessions:
                existing = self._sessions[session_id]
                if existing.user_id != user_id:
                    logger.warning(
                        "Acceso denegado: sesión pertenece a otro usuario"
                    )
                    raise PermissionError(
                        "Esta sesión pertenece a otro usuario."
                    )
                return existing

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

    async def _get_session(self, session_id: str) -> ChatSessionState:
        """Retorna la sesión o lanza KeyError si no existe."""
        async with self._lock:
            if session_id not in self._sessions:
                raise KeyError(f"Sesión no encontrada: {session_id}")
            return self._sessions[session_id]

    async def _get_hub(self, session_id: str) -> ChatSessionPubSub:
        """Retorna el hub pub/sub de la sesión o lanza KeyError."""
        async with self._lock:
            if session_id not in self._hubs:
                raise KeyError(f"Canal pub/sub no encontrado: {session_id}")
            return self._hubs[session_id]

    # -------------------------------------------------------------------------
    # Pub/Sub
    # -------------------------------------------------------------------------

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

    # -------------------------------------------------------------------------
    # Mensajes de usuario
    # -------------------------------------------------------------------------

    async def handle_user_message(
        self,
        session_id: str,
        text: str,
    ) -> None:
        """Procesa un mensaje de usuario: lo guarda y arranca generación."""
        if not text or not text.strip():
            raise ValueError("El mensaje no puede estar vacío.")

        session = await self._get_session(session_id)

        if session_id in self._closing_sessions:
            raise RuntimeError("La sesión se está cerrando.")

        # Añadir el mensaje del usuario al historial
        session.add_message(role="user", content=text.strip(), status="completed")

        # Arrancar la generación del asistente
        await self._start_generation(session_id)

    # -------------------------------------------------------------------------
    # Interrupción
    # -------------------------------------------------------------------------

    async def _cancel_generation(self, session_id: str) -> None:
        """Señaliza y espera la cancelación de la generación en curso.

        Compartido por ``handle_interrupt`` y ``stop_generation_only``.

        NO modifica ``session.status`` ni el estado del mensaje â€” eso
        es responsabilidad del loop de generación o del caller, para
        evitar condiciones de carrera donde el handler externo y el
        task se pisen mutuamente.
        """
        # Señalizar cancelación al generador en curso
        cancel_event = self._cancel_events.get(session_id)
        if cancel_event:
            cancel_event.set()

        # Publicar evento de interrupción (solo si hay mensaje activo)
        try:
            session = await self._get_session(session_id)
            current_msg_id = session.current_message_id
            if current_msg_id:
                hub = await self._get_hub(session_id)
                await hub.publish(
                    make_generation_interrupted(session_id, current_msg_id)
                )
        except (KeyError, Exception) as exc:
            logger.warning("Error al publicar interrupción: %s", exc)

        # Cancelar la tarea asyncio (fuerza CancelledError en el generador)
        task = self._tasks.get(session_id)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def stop_generation_only(self, session_id: str) -> None:
        """Detiene la generación en curso sin arrancar un nuevo turno.

        A diferencia de ``handle_interrupt``, no añade un mensaje de
        usuario al historial ni arranca nueva generación. Ãštil para el
        botón "Stop" del frontend que solo quiere detener sin redirigir.

        El contenido parcial acumulado se preserva en el historial con
        status="interrupted".
        """
        await self._cancel_generation(session_id)

        try:
            session = await self._get_session(session_id)
        except KeyError:
            return

        session.current_message_id = None
        if session.status != "active":
            session.status = "active"

        cancel_event = self._cancel_events.get(session_id)
        if cancel_event:
            cancel_event.clear()

        logger.info("Generación detenida (stop-only)")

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

        # Marcar mensaje parcial como interrupted
        current = session.get_current_message()
        if current:
            current.status = "interrupted"

        # Resetear estado para el nuevo turno
        session.current_message_id = None
        session.status = "active"

        cancel_event = self._cancel_events.get(session_id)
        if cancel_event:
            cancel_event.clear()

        # Añadir nuevo input del usuario
        session.add_message(role="user", content=new_input, status="completed")

        # Arrancar nuevo turno
        await self._start_generation(session_id)

    # -------------------------------------------------------------------------
    # Snapshot
    # -------------------------------------------------------------------------

    async def get_snapshot(self, session_id: str) -> EventPayload:
        """Retorna el evento session_snapshot con el historial completo."""
        session = await self._get_session(session_id)
        return make_session_snapshot(session)

    # -------------------------------------------------------------------------
    # Generación (streaming)
    # -------------------------------------------------------------------------

    async def _start_generation(self, session_id: str) -> None:
        """Arranca una tarea asíncrona que ejecuta el agente.

        Para evitar condiciones de carrera, la cancelación de la tarea
        anterior se realiza FUERA del lock (no esperamos a la tarea
        cancelada dentro de ``async with self._lock``). Esto evita
        deadlocks si la tarea cancelada necesita adquirir el mismo lock.

        Además, se cancela la tarea anterior ANTES de crear la nueva,
        garantizando que nunca haya dos generaciones simultáneas para
        la misma sesión.
        """
        # Cancelar tarea previa (fuera del lock)
        old_task = self._tasks.get(session_id)
        if old_task is not None and not old_task.done():
            cancel_event = self._cancel_events.get(session_id)
            if cancel_event:
                cancel_event.set()
            old_task.cancel()
            try:
                await old_task
            except (asyncio.CancelledError, Exception):
                pass
            if cancel_event:
                cancel_event.clear()

        # Crear nueva generación
        session = await self._get_session(session_id)

        assistant_msg = session.add_message(
            role="assistant", content="", status="streaming"
        )
        session.current_message_id = assistant_msg.message_id

        task = asyncio.create_task(
            self._run_agent_stream(session_id, assistant_msg.message_id),
            name=f"chat-generation-{session_id}",
        )
        async with self._lock:
            self._tasks[session_id] = task

    def _is_still_my_message(
        self,
        session_id: str,
        owned_message_id: str,
    ) -> bool:
        """Verifica que el mensaje que posee esta generación sigue siendo
        el mensaje activo de la sesión.

        Si otra generación nos ha desplazado (``current_message_id``
        cambió), devuelve ``False`` y esta tarea debe abortar sin
        modificar el mensaje ni publicar eventos.
        """
        session = self._sessions.get(session_id)
        if session is None:
            return False
        return session.current_message_id == owned_message_id

    def _get_my_message(
        self,
        session_id: str,
        owned_message_id: str,
    ) -> ChatMessage | None:
        """Retorna el mensaje de esta generación solo si seguimos siendo
        los propietarios activos.

        Si otra generación nos ha desplazado, retorna ``None`` para
        que esta tarea no modifique el mensaje equivocado.
        """
        if not self._is_still_my_message(session_id, owned_message_id):
            return None
        session = self._sessions.get(session_id)
        if session is None:
            return None
        for m in session.messages:
            if m.message_id == owned_message_id:
                return m
        return None

    async def _run_agent_stream(
        self,
        session_id: str,
        message_id: str,
    ) -> None:
        """Ejecuta el agente: recupera contexto, genera, valida, transmite.

        Flujo de seguridad:
          1. Recupera contexto RAG y hechos de memoria.
          2. Genera la respuesta COMPLETA del LLM (sin transmitir nada).
          3. Ejecuta output guardrail sobre la respuesta completa.
          4. Si es válida -> la transmite token por token al frontend.
             Si no es válida -> usa respuesta segura de fallback.
          5. Publica generation_completed SOLO tras validación.
          6. Ejecuta el grafo LangGraph (memoria, trazas) en segundo plano.

        Cancelación:
          - Si se señaliza cancelación durante la generación, se aborta
            y se marca el mensaje como "interrupted".
          - Si se señaliza durante la transmisión, se detiene la transmisión
            y se marca como "interrupted".

        NOTA: Esta tarea usa ``message_id`` (recibido como parámetro)
        para identificar y modificar su mensaje, NO
        ``session.get_current_message()``. Esto evita que una tarea
        vieja modifique el mensaje de una tarea nueva tras una
        cancelación+reinicio rápido.
        """
        session = await self._get_session(session_id)
        hub = await self._get_hub(session_id)

        # Obtener pregunta
        user_messages = [m for m in session.messages if m.role == "user"]
        if not user_messages:
            await hub.publish(
                make_error(session_id, "No hay mensaje de usuario para procesar.")
            )
            return

        question = user_messages[-1].content
        validated_answer = ""
        cancel_event = self._cancel_events.get(session_id)
        was_cancelled = False

        # Rastro de fragmentos realmente transmitidos al frontend
        transmitted_fragments: list[str] = []

        try:
            # ==================================================================
            # FASE 1 â€” Recuperar contexto
            # ==================================================================
            chunks: list[dict] = []
            try:
                loop = asyncio.get_running_loop()
                chunks = await loop.run_in_executor(
                    None,
                    lambda: retrieve(question, k=5, min_score=0.3),
                )
            except Exception:
                logger.warning("Error en retrieve - continuando sin fragmentos")

            if not self._is_still_my_message(session_id, message_id):
                return
            if cancel_event and cancel_event.is_set():
                was_cancelled = True
                return

            # Hechos de memoria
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
                logger.warning("Memoria no disponible, continuando sin facts")

            system_instructions = build_system_prompt()

            # ==================================================================
            # FASE 2 â€” Generar respuesta COMPLETA (sin transmitir)
            # ==================================================================
            generated_answer = ""

            if chunks:
                try:
                    generated_answer = await generate_full_answer(
                        question=question,
                        chunks=chunks,
                        memory_facts=memory_facts,
                        system_role_message=system_instructions,
                        cancel_event=cancel_event,
                    )
                except StreamError:
                    generated_answer = (
                        "Lo siento, ocurrió un error al generar la respuesta. "
                        "Por favor intenta de nuevo."
                    )
                except asyncio.CancelledError:
                    was_cancelled = True
                    raise

                if not self._is_still_my_message(session_id, message_id):
                    return
                if cancel_event and cancel_event.is_set():
                    was_cancelled = True
                    my_msg = self._get_my_message(session_id, message_id)
                    if my_msg:
                        my_msg.content = ""
                        my_msg.status = "interrupted"
                    return
            else:
                generated_answer = (
                    "No encontré información relevante en la base de conocimiento "
                    "para responder tu pregunta. Intenta reformularla o contacta a "
                    "tu equipo de compliance."
                )

            # ==================================================================
            # FASE 3 â€” Validar con output guardrail (ANTES de transmitir)
            # ==================================================================
            validation = validate_output(generated_answer)

            if validation.valid:
                validated_answer = generated_answer
            else:
                validated_answer = validation.safe_response
                logger.info(
                    "Output guardrail aplicó fallback (%d issue(s))",
                    len(validation.issues),
                )

            # ==================================================================
            # FASE 4 â€” Transmitir respuesta validada al frontend
            # ==================================================================
            if not self._is_still_my_message(session_id, message_id):
                return
            if cancel_event and cancel_event.is_set():
                was_cancelled = True
                my_msg = self._get_my_message(session_id, message_id)
                if my_msg:
                    my_msg.content = ""
                    my_msg.status = "interrupted"
                return

            # Transmitir como chunks para mantener compatibilidad con frontend
            sequence = 0
            chunk_size = 20
            for i in range(0, len(validated_answer), chunk_size):
                if not self._is_still_my_message(session_id, message_id):
                    was_cancelled = True
                    break
                if cancel_event and cancel_event.is_set():
                    was_cancelled = True
                    break
                fragment = validated_answer[i : i + chunk_size]
                sequence += 1
                await hub.publish(
                    make_token_chunk(session_id, fragment, sequence, message_id)
                )
                transmitted_fragments.append(fragment)
                await asyncio.sleep(0)

            # Actualizar historial
            if was_cancelled or (cancel_event and cancel_event.is_set()):
                was_cancelled = True
                actual_content = "".join(transmitted_fragments)
                my_msg = self._get_my_message(session_id, message_id)
                if my_msg:
                    my_msg.content = actual_content
                    my_msg.status = "interrupted"
                return

            # Todo se transmitió correctamente â€” marcar como completed
            my_msg = self._get_my_message(session_id, message_id)
            if my_msg:
                my_msg.content = validated_answer
                my_msg.status = "completed"

            # Publicar completion SOLO tras validación y transmisión
            if not self._is_still_my_message(session_id, message_id):
                return
            await hub.publish(make_generation_completed(session_id, message_id))

            # ==================================================================
            # FASE 5 â€” Grafo LangGraph (memoria + trazas, en segundo plano)
            # ==================================================================
            try:
                config = {"configurable": {"thread_id": session_id}}
                initial_state = build_initial_state(
                    question,
                    run_id=session_id,
                    user_id=session.user_id,
                )
                initial_state["answer"] = validated_answer
                initial_state["retrieved_chunks"] = chunks
                await agent_graph.ainvoke(initial_state, config=config)
            except Exception:
                logger.warning(
                    "Fase 5 (grafo) falló - respuesta ya entregada"
                )

        except asyncio.CancelledError:
            actual_content = "".join(transmitted_fragments)
            my_msg = self._get_my_message(session_id, message_id)
            if my_msg:
                my_msg.content = actual_content
                my_msg.status = "interrupted"
            raise
        except Exception:
            logger.warning(
                "Error en generación - respuesta segura aplicada"
            )
            await hub.publish(
                make_error(
                    session_id,
                    "Ocurrió un error al procesar la solicitud. Intenta de nuevo.",
                )
            )
            actual_content = "".join(transmitted_fragments)
            my_msg = self._get_my_message(session_id, message_id)
            if my_msg:
                my_msg.content = actual_content
                my_msg.status = "interrupted"

    # -------------------------------------------------------------------------
    # Cierre de sesión
    # -------------------------------------------------------------------------

    async def close_session(self, session_id: str) -> None:
        """Cierra una sesión y cancela su generación en curso.

        Previene nuevas generaciones durante el cierre (señalizando
        cancel_event y marcar en closing_sessions antes de esperar la
        tarea). Después de que la tarea termina, elimina todos los
        recursos asociados bajo el lock para que ninguna operación
        concurrente pueda publicar eventos después del cierre.
        """
        # Marcar la sesión como en cierre
        cancel_event = self._cancel_events.get(session_id)
        if cancel_event:
            cancel_event.set()

        self._closing_sessions.add(session_id)

        # Esperar la tarea FUERA del lock
        task = self._tasks.get(session_id)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

        # Eliminar recursos bajo el lock
        async with self._lock:
            self._tasks.pop(session_id, None)
            self._sessions.pop(session_id, None)
            self._hubs.pop(session_id, None)
            self._cancel_events.pop(session_id, None)
            self._closing_sessions.discard(session_id)

        logger.info("Sesión cerrada")


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_instance: ChatSessionManager | None = None


def get_chat_manager() -> ChatSessionManager:
    """Factoría singleton del ChatSessionManager."""
    global _instance
    if _instance is None:
        _instance = ChatSessionManager()
    return _instance