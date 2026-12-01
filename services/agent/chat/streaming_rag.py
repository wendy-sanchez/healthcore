"""Streaming RAG wrapper para el chat del Compliance Assistant.

Proporciona una función ``stream_generate_answer()`` que es una versión
streaming de ``data.pipelines.rag.generate_answer()``.

Comparte la configuración de OpenAI con la pipeline RAG existente
(``data.pipelines.rag``), pero con ``stream=True`` para emitir tokens
uno por uno.

Características:
  - Cancelación cooperativa vía ``cancel_event`` compartido (asyncio.Event).
  - Cola acotada para contrapresión (backpressure).
  - Propagación de errores como excepciones ``StreamError`` (no como tokens).
  - Limpieza garantizada de recursos en todos los caminos.
  - Hilo del proveedor bajo ``run_in_executor`` para no bloquear el event loop.

Uso:
    from services.agent.chat.streaming_rag import (
        stream_generate_answer,
        StreamError,
    )

    try:
        async for token in stream_generate_answer(
            question, chunks, cancel_event=my_event,
        ):
            await hub.publish(make_token_chunk(...))
    except StreamError:
        # Error controlado del LLM (no contaminó accumulated_answer)
    except asyncio.CancelledError:
        # Cancelación externa (task.cancel())
Usa la misma configuración de OpenAI (mismo host, modelo, api_key) que
la pipeline RAG existente, pero con ``stream=True`` para emitir tokens
uno por uno.

Uso:
    from services.agent.chat.streaming_rag import stream_generate_answer

    async for token in stream_generate_answer(question, context_str):
        await hub.publish(make_token_chunk(...))
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import queue as queue_mod
import threading
from typing import AsyncIterator

from data.pipelines.rag import GENERATION_MODEL, get_generation_client

logger = logging.getLogger(__name__)


# ── Excepción controlada para errores del streaming LLM ──────────────


class StreamError(Exception):
    """Error controlado durante la generación streaming del LLM.

    Se propaga al manager cuando el proveedor (OpenAI) falla, para que
    el mensaje de error NO aparezca como token en ``accumulated_answer``
    ni se muestre al usuario como contenido del asistente.
    """


# ── Identidad del agente (fallback cuando no hay system_role_message) ─

SYSTEM_PROMPT_TEMPLATE = """Eres el Compliance Assistant de HealthCore, un experto en compliance \
sanitario. Tu labor es asistir con políticas, procedimientos y normativas \
del sector salud aplicables a HealthCore.
import logging
from typing import AsyncIterator

from openai import OpenAI

from data.pipelines.rag import GENERATION_MODEL

logger = logging.getLogger(__name__)

# ── Constantes (misma configuración que data/pipelines/rag.py) ──────

SYSTEM_PROMPT_TEMPLATE = """Eres un asistente de soporte de HealthCore, una aseguradora de salud.
Debes responder en español, de manera clara y profesional.

Contexto de la base de conocimiento:
{context}

Pregunta del usuario:
{question}

Responde ÚNICAMENTE con la información del contexto proporcionado.
Si no encuentras la información, indícalo honestamente.
No inventes datos ni políticas."""


# ── Constantes de configuración ──────────────────────────────────────

_STREAM_TIMEOUT: int = 30          # segundos
_MAX_TOKENS: int = 2000
_QUEUE_MAXSIZE: int = 50           # cola acotada para contrapresión
_TEMPERATURE: float = 0.3


# ── Construcción de contexto ─────────────────────────────────────────


def _build_context_str(
    chunks: list[dict],
    memory_facts: list[dict] | None = None,
) -> str:
    """Construye el string de contexto a partir de los fragmentos RAG.

    Es el mismo formato que usa ``data.pipelines.rag._build_context()``.
    """
    parts: list[str] = []
    for i, chunk in enumerate(chunks, 1):
        source = chunk.get("source_document", "Desconocido")
        section = chunk.get("section", "")
        text = chunk.get("text", "")
        if section:
            parts.append(f"[Fuente {i}: {source} — {section}]\n{text}")
        else:
            parts.append(f"[Fuente {i}: {source}]\n{text}")

    if memory_facts:
        parts.append("\n--- Hechos recordados del usuario ---")
        for fact in memory_facts:
            fact_text = fact.get("fact", fact.get("text", ""))
            if fact_text:
                parts.append(f"- {fact_text}")

    return "\n\n".join(parts)


# ── Mensajes ─────────────────────────────────────────────────────────


def _build_messages(
    context_str: str,
    question: str,
    system_role_message: str | None = None,
) -> list[dict]:
    """Construye la lista de mensajes para la llamada al LLM."""
    if system_role_message:
        return [
async def stream_generate_answer(
    question: str,
    chunks: list[dict],
    memory_facts: list[dict] | None = None,
    system_role_message: str | None = None,
) -> AsyncIterator[str]:
    """Genera una respuesta streaming token por token.

    Args:
        question: Pregunta del usuario.
        chunks: Fragmentos RAG recuperados (misma estructura que retrieve()).
        memory_facts: Hechos de memoria del usuario (opcional).
        system_role_message: Mensaje system alternativo (para harness).

    Yields:
        Tokens individuales (strings) a medida que el LLM los genera.
    """
    if not chunks:
        # Sin contexto, no hay streaming — devolver mensaje de no-info
        yield (
            "No encontré información relevante en la base de conocimiento "
            "para responder tu pregunta. Intenta reformularla o contacta a "
            "tu coordinador de pacientes."
        )
        return

    # ── Construir context string ─────────────────────────────────────
    context_str = _build_context_str(chunks, memory_facts)

    # ── Construir mensajes ───────────────────────────────────────────
    if system_role_message:
        messages = [
            {"role": "system", "content": system_role_message},
            {
                "role": "user",
                "content": (
                    "Contexto:\n"
                    f"{context_str}\n\n"
                    "---\n\n"
                    f"Pregunta:\n{question}\n\n"
                    "---\n\n"
                    "Responde la pregunta usando ÚNICAMENTE el contexto "
                    "proporcionado. Si no hay suficiente información, "
                    "dilo honestamente."
                ),
            },
        ]

    system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
        context=context_str,
        question=question,
    )
    return [
        {"role": "system", "content": system_prompt},
    ]


# ── BucketBlocker: cola thread-safe asíncrona acotada ────────────────
# Usa queue.Queue (thread-safe) como transporte.
# El consumidor asíncrono utiliza asyncio.Event para esperar
# notificaciones del hilo productor sin polling activo.


class _BucketBlocker:
    """Cola thread-safe acotada para comunicación hilo ↔ asyncio.

    - ``put(token)`` se llama desde el hilo (bloquea si la cola está llena).
    - ``async_get()`` se llama desde asyncio con señalización eficiente
      vía ``loop.call_soon_threadsafe`` en lugar de polling activo.
    - ``put_sentinel()`` se llama desde el hilo para enviar centinela.

    La señalización está libre de carreras mediante un patrón de
    doble verificación (*double-check*): el notifier se limpia al
    INICIO de cada iteración de ``async_get``, y antes de entrar en
    ``wait()`` se reconfirma que la cola está vacía. Esto cierra la
    ventana entre ``clear()`` y ``get_nowait()`` donde una
    notificación del hilo productor podría perderse.
    """

    def __init__(self, maxsize: int, loop: asyncio.AbstractEventLoop) -> None:
        self._queue: queue_mod.Queue[str | None] = queue_mod.Queue(maxsize=maxsize)
        self._closed = False
        self._loop = loop
        self._state_lock = threading.Lock()
        self._closed_event = threading.Event()
        self._notifier: asyncio.Event = asyncio.Event()

    def _notify(self) -> None:
        """Callback thread-safe para setear el notifier desde cualquier hilo."""
        try:
            self._notifier.set()
        except RuntimeError:
            # Event loop ya cerrado — no podemos señalizar
            pass

    def _signal_notifier(self) -> None:
        """Señaliza al consumidor asíncrono desde el hilo productor.

        Usa ``call_soon_threadsafe`` para invocar ``_notify`` de forma
        segura desde cualquier hilo. Si el event loop ya no está activo,
        se ignora silenciosamente.
        """
        try:
            self._loop.call_soon_threadsafe(self._notify)
        except RuntimeError:
            # Event loop ya cerrado
            pass

    # -- Llamado desde el hilo productor --

    def put(self, token: str) -> None:
        """Inserta un token de forma segura respecto al cierre."""
        while True:
            with self._state_lock:
                if self._closed:
                    return

                try:
                    self._queue.put_nowait(token)
                    break
                except queue_mod.Full:
                    pass

            # Esperar fuera del lock para no bloquear close().
            if self._closed_event.wait(timeout=0.1):
                return

        self._signal_notifier()

    def put_sentinel(self) -> None:
        """Inserta el centinela de forma segura respecto al cierre."""
        while True:
            with self._state_lock:
                if self._closed:
                    return

                try:
                    self._queue.put_nowait(None)
                    break
                except queue_mod.Full:
                    pass

            if self._closed_event.wait(timeout=0.1):
                return

        self._signal_notifier()

    # -- Llamado desde el generador asíncrono --

    async def async_get(self) -> str | None:
        """Obtiene un token de forma asíncrona sin polling activo.

        Utiliza un patrón de doble verificación para eliminar la
        condición de carrera entre ``clear()`` y ``get_nowait()``:

        1. Limpia el notifier al inicio del ciclo.
        2. Intenta obtener un token de la cola.
        3. Si la cola está vacía, reconfirma antes de esperar.
        4. Si apareció un elemento entre (2) y (3), reintenta.
        5. Solo entonces espera la señal del productor.

        Esto garantiza que nunca se entre en ``wait()`` con elementos
        disponibles en la cola.
        """
        while not self._closed:
            # Limpiar al INICIO: la señal solo es necesaria para
            # despertar a wait(), no para indicar disponibilidad.
            self._notifier.clear()
            try:
                token = self._queue.get_nowait()
                return token
            except queue_mod.Empty:
                if self._closed:
                    return None
                # Doble verificación: si el productor puso elementos
                # entre clear() y get_nowait(), los capturamos aquí.
                if not self._queue.empty():
                    continue
                await self._notifier.wait()
        return None

    def close(self) -> None:
        """Cierra el bucket de forma segura e idempotente."""
        with self._state_lock:
            if self._closed:
                return

            self._closed = True
            self._closed_event.set()

        # Despertar al consumidor asíncrono.
        try:
            self._loop.call_soon_threadsafe(self._notify)
        except RuntimeError:
            pass

        # Vaciar los elementos pendientes.
        while True:
            try:
                self._queue.get_nowait()
            except queue_mod.Empty:
                break


# ── Streamer síncrono (se ejecuta en un hilo del executor) ───────────


def _run_sync_stream(
    *,
    client: object,
    messages: list[dict],
    bucket: _BucketBlocker,
    cancel_signal: threading.Event,
    error_holder: list[Exception | None],
    response_holder: list[object],
) -> None:
    """Ejecuta la llamada streaming síncrona de OpenAI en un hilo separado.

    Este hilo es el propietario principal del objeto response del
    proveedor y lo cierra en su bloque ``finally``. El lado asíncrono
    puede cerrarlo excepcionalmente durante la cancelación
    (``CancelledError`` o watcher), pero la operación es idempotente
    gracias a :func:`_close_response`.

    Args:
        client: Cliente OpenAI (síncrono).
        messages: Mensajes a enviar al LLM.
        bucket: BucketBlocker para enviar tokens al lado asíncrono.
        cancel_signal: Evento threading para señalizar cancelación al hilo.
        error_holder: Lista [None] o [Exception] para propagar errores.
        response_holder: Lista [response] o vacía para almacenar response.
    """
    response: object = None
    try:
        # Verificar cancelación ANTES de llamar al proveedor
        if cancel_signal.is_set():
            logger.info("Streaming cancelado antes de llamar al proveedor (hilo)")
            return
    else:
        system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
            context=context_str,
            question=question,
        )
        messages = [
            {"role": "system", "content": system_prompt},
        ]

    # ── Streaming LLM call ───────────────────────────────────────────
    try:
        import os

        client = OpenAI(
            api_key=os.getenv("OPENAI_API_KEY", ""),
            base_url=os.getenv("HOST", "https://openrouter.ai/api/v1"),
        )

        response = client.chat.completions.create(
            model=GENERATION_MODEL,
            messages=messages,  # type: ignore[arg-type]
            temperature=_TEMPERATURE,
            max_tokens=_MAX_TOKENS,
            stream=True,
            timeout=_STREAM_TIMEOUT,
        )
        response_holder.append(response)

        # Verificar cancelación inmediatamente después de create().
        # Si cancelaron mientras create() estaba en curso, el response
        # se acaba de recibir y debe cerrarse sin iterarlo.
        if cancel_signal.is_set():
            logger.info("Streaming cancelado tras create() (hilo)")
            return  # response cerrado en finally, centinela enviado

        for chunk in response:  # type: ignore[union-attr]
            if cancel_signal.is_set():
                logger.info("Streaming cancelado por señal (hilo)")
                break

            delta = chunk.choices[0].delta if chunk.choices else None
            if delta and delta.content:
                # bucket.put() bloquea si la cola está llena (backpressure)
                bucket.put(delta.content)
                if cancel_signal.is_set():
                    break

    except Exception:
        # Si la cancelación ya está señalizada, no propagamos error
        # (el response pudo ser cerrado forzosamente por el watcher
        # asíncrono para desbloquear al hilo; eso no es un error real)
        if not cancel_signal.is_set():
            logger.warning(
                "Error en streaming LLM (hilo síncrono) — se aplicará respuesta segura"
            )
            error_holder[0] = Exception("Error interno del proveedor LLM")
    finally:
        # El hilo cierra el response ANTES de enviar el centinela,
        # garantizando que incluso si put_sentinel falla, el response
        # queda cerrado.
        _close_response(response)
        bucket.put_sentinel()


def _close_response(response: object) -> None:
    """Cierra el objeto response del proveedor si tiene método close().

    Es seguro llamarlo múltiples veces; las llamadas adicionales son
    no operativas o capturan la excepción silenciosamente.
    """
    if response is not None and hasattr(response, "close"):
        try:
            response.close()
        except Exception:
            # No propagamos — es limpieza, y la segunda llamada sobre
            # un recurso ya cerrado no debe cascar el flujo principal
            pass


# ── Función pública ──────────────────────────────────────────────────


async def stream_generate_answer(
    question: str,
    chunks: list[dict],
    memory_facts: list[dict] | None = None,
    system_role_message: str | None = None,
    cancel_event: asyncio.Event | None = None,
) -> AsyncIterator[str]:
    """Genera una respuesta streaming token por token.

    Args:
        question: Pregunta del usuario.
        chunks: Fragmentos RAG recuperados (misma estructura que retrieve()).
        memory_facts: Hechos de memoria del usuario (opcional).
        system_role_message: Mensaje system alternativo (para harness).
        cancel_event: Evento asíncrono; cuando se setea, la generación se
            cancela cooperativamente.

    Yields:
        Tokens individuales (strings) a medida que el LLM los genera.

    Raises:
        StreamError: Si el proveedor LLM falla durante la generación.
        asyncio.CancelledError: Si la tarea fue cancelada externamente.
    """
    if not chunks:
        yield (
            "No encontré información relevante en la base de conocimiento "
            "para responder tu pregunta. Intenta reformularla o contacta a "
            "tu equipo de compliance."
        )
        return

    # ── Construir mensajes ───────────────────────────────────────────
    context_str = _build_context_str(chunks, memory_facts)
    messages = _build_messages(context_str, question, system_role_message)

    # ── Recursos ─────────────────────────────────────────────────────
    client = get_generation_client()
    loop = asyncio.get_running_loop()

    # Señal de cancelación para el hilo (threading.Event)
    cancel_signal = threading.Event()

    # BucketBlocker — cola thread-safe acotada para contrapresión
    bucket: _BucketBlocker = _BucketBlocker(maxsize=_QUEUE_MAXSIZE, loop=loop)

    # Contenedores para datos compartidos entre hilo y async generator
    error_holder: list[Exception | None] = [None]
    response_holder: list[object] = []

    executor_future: concurrent.futures.Future | None = None

    # ── Vigilante asíncrono ─────────────────────────────────────────
    # Cuando el cancel_event se setea, propaga la señal al hilo y,
    # si el hilo ya registró el response del proveedor, lo cierra
    # para desbloquear una operación bloqueada en el provider.
    cancel_watcher: asyncio.Task | None = None

    async def _watch_cancel() -> None:
        """Espera el evento de cancelación, señaliza al hilo y fuerza
        el cierre del response del proveedor para desbloquearlo."""
        await cancel_event.wait()  # type: ignore[union-attr]
        cancel_signal.set()
        # Cerrar response para desbloquear al hilo si está bloqueado
        # en la lectura del stream del proveedor.
        if response_holder:
            _close_response(response_holder[-1])

    if cancel_event is not None:
        cancel_watcher = asyncio.ensure_future(_watch_cancel())

    try:
        # ── Verificar cancelación temprana ──────────────────────────
        # Si el cancel_event ya está seteado antes de lanzar el hilo,
        # señalizamos cancel_signal directamente (el watcher asíncrono
        # aún no ha tenido oportunidad de ejecutarse).
        if cancel_event is not None and cancel_event.is_set():
            cancel_signal.set()

        # ── Lanzar el streaming síncrono en un hilo ──────────────────
        executor_future = loop.run_in_executor(
            None,
            lambda: _run_sync_stream(
                client=client,
                messages=messages,
                bucket=bucket,
                cancel_signal=cancel_signal,
                error_holder=error_holder,
                response_holder=response_holder,
            ),
        )

        # ── Consumir tokens del bucket ──────────────────────────────
        while True:
            token = await bucket.async_get()
            if token is None:
                break
            yield token

        # ── Propagar error si ocurrió ───────────────────────────────
        if error_holder[0] is not None:
            raise StreamError("Error en streaming LLM — respuesta segura aplicada") from error_holder[0]

    except asyncio.CancelledError:
        logger.info("Streaming cancelado (CancelledError)")
        cancel_signal.set()
        # Cerrar response si el hilo ya lo registró antes de que
        # la cancelación se propagara (el finally del hilo también
        # lo cerrará, pero _close_response es idempotente).
        if response_holder:
            _close_response(response_holder[-1])
        _cancel_executor_future(executor_future)
        bucket.close()
        raise

    finally:
        # ── Señalizar al hilo que debe detenerse ────────────────────
        cancel_signal.set()

        # ── Limpieza garantizada ────────────────────────────────────
        if cancel_watcher is not None and not cancel_watcher.done():
            cancel_watcher.cancel()

        if executor_future is not None and not executor_future.done():
            executor_future.cancel()

        bucket.close()
        # NOTA: El response del proveedor NO se cierra desde el lado
        # asíncrono. El hilo (``_run_sync_stream``) es el único
        # propietario del response y lo cierra en su bloque ``finally``.


# ── Generación completa (no streaming) ──────────────────────────────
# Esta función recolecta todos los tokens del LLM en una sola cadena
# y la devuelve. No emite nada al frontend — el manager puede validar
# primero y transmitir después.


async def generate_full_answer(
    question: str,
    chunks: list[dict],
    memory_facts: list[dict] | None = None,
    system_role_message: str | None = None,
    cancel_event: asyncio.Event | None = None,
) -> str:
    """Genera la respuesta completa del LLM y la devuelve como string.

    A diferencia de ``stream_generate_answer``, esta función recolecta
    todos los tokens en memoria y retorna la respuesta completa. Esto
    permite al manager validar la respuesta con output guardrails ANTES
    de transmitirla al frontend.

    Args:
        question: Pregunta del usuario.
        chunks: Fragmentos RAG recuperados.
        memory_facts: Hechos de memoria del usuario (opcional).
        system_role_message: Mensaje system alternativo (para harness).
        cancel_event: Evento asíncrono de cancelación.

    Returns:
        La respuesta completa del LLM como string.

    Raises:
        StreamError: Si el proveedor LLM falla.
        asyncio.CancelledError: Si la tarea fue cancelada externamente.
    """
    collected: list[str] = []
    async for token in stream_generate_answer(
        question=question,
        chunks=chunks,
        memory_facts=memory_facts,
        system_role_message=system_role_message,
        cancel_event=cancel_event,
    ):
        collected.append(token)
    return "".join(collected)


# ── Helpers de limpieza ──────────────────────────────────────────────


def _cancel_executor_future(
    future: concurrent.futures.Future | None,
) -> None:
    """Cancela el future del executor si está pendiente."""
    if future is not None and not future.done():
        future.cancel()
            temperature=0.3,
            max_tokens=2000,
            stream=True,
            timeout=30,  # 30s timeout para evitar cuelgues
        )

        for chunk in response:
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta and delta.content:
                yield delta.content
            await asyncio.sleep(0)  # yield control

    except Exception as exc:
        logger.error("Error en streaming LLM: %s", exc)
        yield f"\n\n[Error al generar la respuesta: {exc}]"


# Importar asyncio para await en el bucle
import asyncio  # noqa: E402 (import after function)
