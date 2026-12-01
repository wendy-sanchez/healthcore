"""Streaming RAG wrapper para el chat del Compliance Assistant.

Proporciona una función ``stream_generate_answer()`` que es una versión
streaming de ``data.pipelines.rag.generate_answer()``.

Usa la misma configuración de OpenAI (mismo host, modelo, api_key) que
la pipeline RAG existente, pero con ``stream=True`` para emitir tokens
uno por uno.

Uso:
    from services.agent.chat.streaming_rag import stream_generate_answer

    async for token in stream_generate_answer(question, context_str):
        await hub.publish(make_token_chunk(...))
"""

from __future__ import annotations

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