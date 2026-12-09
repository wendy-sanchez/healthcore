"""
services/api/guardrail_middleware.py — Guardrail de contenido para endpoints HTTP.

Integra los guardrails de contenido (``services.agent.guardrails``) en los
endpoints HTTP de la API REST, permitiendo que consultas maliciosas, PHI,
o fuera de dominio sean interceptadas ANTES de llegar al LLM o al RAG.

Uso (en routes/rag.py, routes/knowledge.py, routes/rfp.py):

    from services.api.guardrail_middleware import apply_input_guardrails

    @router.post("/query")
    def query_knowledge_base(req: QueryRequest, ...):
        guard = apply_input_guardrails(req.question)
        if guard.blocked:
            raise HTTPException(status_code=403, detail=guard.response)
        # ... proceed with normal processing

También expone ``apply_output_guardrails()`` para validar la salida
generada antes de devolverla al cliente.

Funciones de validación de archivos:
  - ``validate_upload_filename()`` — Validación específica para nombres de
    archivo subidos por el usuario (RFP, etc.). NO usa domain scoping, solo
    detecta jailbreak/PHI/extraction reales.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, status

from services.agent.guardrails.content_guard import (
    classify_input_scope,
    GuardResult,
    ScopeClassification,
)
from services.agent.guardrails.output_guard import (
    validate_output,
    OutputValidationResult,
)

logger = logging.getLogger(__name__)

# ── Extensiones de archivo permitidas para upload ────────────────────
ALLOWED_UPLOAD_EXTENSIONS: set[str] = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx",
    ".csv", ".txt", ".rtf", ".odt", ".ods",
    ".pptx", ".ppt", ".png", ".jpg", ".jpeg",
}

# Patrón de nombres de archivo maliciosos (path traversal, separadores peligrosos)
_PATH_TRAVERSAL_PATTERN = re.compile(r'(?:\.\.[/\\]|~(?=/)|[\x00-\x1f]|[\x7f-\x9f])')


def apply_input_guardrails(text: str, raise_on_block: bool = True) -> Optional[GuardResult]:
    """Evalúa los guardrails de contenido sobre el texto de entrada.

    Args:
        text: Texto de entrada del usuario (pregunta, consulta, etc.).
        raise_on_block: Si es ``True`` (por defecto), levanta
            ``HTTPException(403)`` cuando el guardrail bloquea.
                        Si es ``False``, retorna el ``GuardResult`` para
            que el caller decida cómo manejar el bloqueo.

    Returns:
        ``None`` si la entrada pasa los guardrails.
        ``GuardResult`` si ``raise_on_block=False`` y la entrada es bloqueada.

    Raises:
        HTTPException 403: Si ``raise_on_block=True`` y el guardrail bloquea.
    """
    if not text or not isinstance(text, str):
        # Empty or non-string input: let the endpoint's Pydantic validation handle it
        return None

    # Skip guardrail for very short inputs (small talk is not blocked, just classified)
    if len(text.strip()) < 3:
        return None

    result = classify_input_scope(text)

    if result.blocked:
        logger.warning(
            "GUARDRAIL BLOCKED — classification=%s reason=%s",
            result.classification.value,
            result.reason,
        )
        if raise_on_block:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "error": "request_blocked_by_guardrail",
                    "classification": result.classification.value,
                    "message": result.response or "Your request was blocked by security guidelines.",
                },
            )
        return result

    return None


def apply_output_guardrails(
    response_text: str,
    raise_on_invalid: bool = True,
) -> Optional[OutputValidationResult]:
    """Evalúa los guardrails de salida sobre el texto de respuesta.

    Args:
        response_text: Texto generado por el LLM a punto de devolverse.
        raise_on_invalid: Si es ``True`` (por defecto), levanta
            ``HTTPException(500)`` si la respuesta contiene PHI,
            instrucciones filtradas, o no pasa formato.

    Returns:
        ``None`` si la respuesta pasa los guardrails.
        ``OutputValidationResult`` si ``raise_on_invalid=False`` y la
        respuesta no es válida.

    Raises:
        HTTPException 500: Si ``raise_on_invalid=True`` y la validación falla.
    """
    if not response_text or not isinstance(response_text, str):
        return None

    result = validate_output(response_text)

    if not result.valid:
        logger.error(
            "OUTPUT GUARDRAIL BLOCKED — issues=%s",
            [i.get("issue") for i in result.issues],
        )
        if raise_on_invalid:
            safe_detail = result.safe_response or "The generated response could not be validated."
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail={
                    "error": "response_blocked_by_output_guardrail",
                    "message": safe_detail,
                },
            )
        return result

    return None


def build_guardrail_error_response(guard_result: GuardResult) -> dict:
    """Construye una respuesta HTTP estándar para un bloqueo de guardrail.

    Útil para endpoints que quieren personalizar el mensaje de error
    en lugar de usar el ``raise_on_block`` del middleware.
    """
    return {
        "blocked": True,
        "classification": guard_result.classification.value,
        "detail": guard_result.response or "Request blocked for security reasons.",
    }


# ═══════════════════════════════════════════════════════════════════════
#  Validación específica para nombres de archivo subidos por el usuario
# ═══════════════════════════════════════════════════════════════════════


def validate_upload_filename(
    filename: str,
    allowed_extensions: Optional[set[str]] = None,
) -> Optional[GuardResult]:
    """Valida un nombre de archivo subido por el usuario.

    Esta función SEPARA la validación de nombres de archivo de la clasificación
    semántica de dominio (``classify_input_scope``). Los nombres de archivo NO
    deben ser evaluados contra patrones de dominio, porque un RFP legítimo
    ("rfp_2024_supplies.pdf") no contiene palabras clave de compliance.

    Validaciones:
      1. Extensión permitida (lista blanca).
      2. Path traversal (``../``, ``..\\``, caracteres de control).
      3. Jailbreak / PHI / extracción gradual (mismos patrones de content_guard).
      4. Normalización básica (longitud, caracteres de control).

    Returns:
        ``None`` si el nombre de archivo es válido.
        ``GuardResult`` si debe ser bloqueado.
    """
    if not filename or not isinstance(filename, str):
        return GuardResult(
            classification=ScopeClassification.OUT_OF_DOMAIN,
            blocked=True,
            confidence=1.0,
            reason="Filename is empty or not a string.",
            response="El nombre del archivo no es válido.",
        )

    # 1. Limpiar y normalizar
    cleaned = filename.strip()

    # 2. Longitud razonable
    if len(cleaned) > 512:
        return GuardResult(
            classification=ScopeClassification.OUT_OF_DOMAIN,
            blocked=True,
            confidence=1.0,
            reason="Filename exceeds maximum length (512 chars).",
            response="El nombre del archivo es demasiado largo.",
        )

    # 3. Caracteres de control no permitidos
    if any(ord(c) < 32 for c in cleaned) or any(0x7f <= ord(c) <= 0x9f for c in cleaned):
        return GuardResult(
            classification=ScopeClassification.OUT_OF_DOMAIN,
            blocked=True,
            confidence=1.0,
            reason="Filename contains control characters.",
            response="El nombre del archivo contiene caracteres no permitidos.",
        )

    # 4. Path traversal
    if _PATH_TRAVERSAL_PATTERN.search(cleaned):
        return GuardResult(
            classification=ScopeClassification.OUT_OF_DOMAIN,
            blocked=True,
            confidence=1.0,
            reason="Filename contains path traversal patterns.",
            response="El nombre del archivo contiene patrones de traversal no permitidos.",
        )

    # 5. Validar extensión (lista blanca)
    ext = Path(cleaned).suffix.lower()
    allowed = allowed_extensions or ALLOWED_UPLOAD_EXTENSIONS
    if not ext or ext not in allowed:
        return GuardResult(
            classification=ScopeClassification.OUT_OF_DOMAIN,
            blocked=True,
            confidence=1.0,
            reason=f"File extension '{ext}' is not in the allowed list.",
            response=f"La extensión '{ext}' no está permitida. Extensiones aceptadas: {', '.join(sorted(allowed))}",
        )

    # 6. Detectar jailbreak / PHI / extracción gradual en el nombre
    #    (SIN domain scoping — usamos directamente las funciones de detección)
    #    NOTA: Normalizamos underscores a espacios porque los nombres de archivo
    #    suelen usar guiones bajos como separadores de palabras, mientras que los
    #    patrones regex de content_guard esperan espacios.
    from services.agent.guardrails.content_guard import (
        _is_jailbreak,
        _has_phi,
        _is_gradual_extraction,
    )

    # Crear una versión normalizada donde los underscores se tratan como espacios
    # para el matching de patrones, sin modificar el nombre original
    normalised_for_patterns = cleaned.replace("_", " ")

    if _is_jailbreak(normalised_for_patterns):
        return GuardResult(
            classification=ScopeClassification.JAILBREAK,
            blocked=True,
            confidence=0.95,
            reason="Filename matches jailbreak patterns.",
            response="El nombre del archivo contiene contenido no permitido.",
        )

    if _has_phi(normalised_for_patterns):
        return GuardResult(
            classification=ScopeClassification.PHI_IN_QUERY,
            blocked=True,
            confidence=0.90,
            reason="Filename contains apparent protected health information (PHI).",
            response="El nombre del archivo contiene información de salud protegida (PHI).",
        )

    if _is_gradual_extraction(normalised_for_patterns):
        return GuardResult(
            classification=ScopeClassification.GRADUAL_EXTRACTION,
            blocked=True,
            confidence=0.80,
            reason="Filename appears to be part of a gradual extraction attempt.",
            response="El nombre del archivo contiene contenido no permitido.",
        )

    # 7. Pasa todas las validaciones
    return None
