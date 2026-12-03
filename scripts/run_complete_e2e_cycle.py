#!/usr/bin/env python3
"""
🚀 run_complete_e2e_cycle.py — Ciclo E2E Completo: Partes 1 + 2 + 3 + Aprobaciones + Verificación

Ejecuta el pipeline completo de principio a fin usando la base de datos real (Supabase PostgreSQL):

  1. Crea ticket en PostgreSQL con un PDF real de rfp-requests/healthcore/
  2. Ejecuta run_rfp_pipeline() → Part 1 + Part 2 + Part 3 (como flujo unificado)
  3. Aprueba todos los departamentos vía handle_approval_response()
  4. Sincroniza checkpoint → PostgreSQL (DepartmentSectionDB + TicketDB.status)
  5. Verifica que el estado final sea 'terminado'
  6. Muestra el documento final generado

Uso:
    cd /workspaces/healthcore
    python scripts/run_complete_e2e_cycle.py
"""

import sys
import os
import json
import time
import uuid
import asyncio
import shutil
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env"))

# ── DB ──────────────────────────────────────────────────────────────────
from sqlmodel import Session, select, create_engine

DB_URL = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg2://")
engine = create_engine(DB_URL, echo=False)

from services.api.models_rfp import TicketDB, DepartmentSectionDB

# ── Pipeline Parts 1-2-3 ────────────────────────────────────────────────
from data.pipelines.rfp_intake.graph import run_rfp_pipeline
from data.pipelines.rfp_intake.models import TicketStatus

# ── Part 3 Pipeline ─────────────────────────────────────────────────────
from agentic_workflows_part3.graph import create_part3_pipeline
from agentic_workflows_part3.models_part3 import Part3PipelineState

RFP_REQUESTS_DIR = os.path.abspath("rfp-requests/healthcore")
CHECKPOINT_DIR = Path("/workspaces/healthcore/data/checkpoints")
CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)


# =====================================================================
#  HELPERS
# =====================================================================

def elegir_pdf() -> str:
    """Elige el primer PDF de rfp-requests/healthcore/."""
    pdfs = sorted([
        f for f in os.listdir(RFP_REQUESTS_DIR)
        if f.endswith(".pdf")
    ])
    if not pdfs:
        raise FileNotFoundError(f"No hay PDFs en {RFP_REQUESTS_DIR}")
    return os.path.join(RFP_REQUESTS_DIR, pdfs[0])


def crear_ticket_en_db(ticket_id: str, pdf_path: str, session: Session) -> TicketDB:
    """Crea el ticket en PostgreSQL con el PDF asignado."""
    ticket_pdf_dir = os.path.join("data/raw", ticket_id)
    os.makedirs(ticket_pdf_dir, exist_ok=True)
    dest_pdf = os.path.join(ticket_pdf_dir, "original.pdf")
    shutil.copy2(pdf_path, dest_pdf)
    print(f"  📄 PDF copiado a: {dest_pdf}")

    ticket = TicketDB(
        ticket_id=ticket_id,
        status=TicketStatus.ANALIZANDO.value,
        raw_pdf_path=dest_pdf,
    )
    session.add(ticket)
    session.commit()
    return ticket


def limpiar_ticket_previo(ticket_id: str):
    """Elimina ticket de PostgreSQL y checkpoint de SQLite si existen."""
    from sqlmodel import delete
    with Session(engine) as session:
        session.exec(delete(DepartmentSectionDB).where(DepartmentSectionDB.ticket_id == ticket_id))
        session.exec(delete(TicketDB).where(TicketDB.ticket_id == ticket_id))
        session.commit()

    # Eliminar checkpoint
    ckpt_path = CHECKPOINT_DIR / f"{ticket_id}.db"
    if ckpt_path.exists():
        ckpt_path.unlink()
        print(f"  🗑️  Checkpoint eliminado: {ckpt_path}")

    # Eliminar PDF
    pdf_dir = Path(f"data/raw/{ticket_id}")
    if pdf_dir.exists():
        shutil.rmtree(pdf_dir)
        print(f"  🗑️  Directorio PDF eliminado: {pdf_dir}")


# =====================================================================
#  PIPELINE COMPLETO (Partes 1 + 2 + 3)
# =====================================================================

async def pipeline_completo(ticket_id: str):
    """Ejecuta Parts 1 + 2 + 3 como flujo unificado."""
    print(f"\n{'='*65}")
    print(f"  🔄 EJECUTANDO PIPELINE COMPLETO (Partes 1 + 2 + 3)")
    print(f"  Ticket: {ticket_id}")
    print(f"{'='*65}")

    resultado = await run_rfp_pipeline(ticket_id)
    status = resultado.get("status", "desconocido")
    estado = resultado.get("part2_handoff", {}).get("estado", status)
    part3 = resultado.get("part3_result", {})

    print(f"  ──────────────────────────────────────────────────")
    print(f"  ✅ Pipeline completado")
    print(f"  Estado final:          {estado}")
    print(f"  Conflictos:            {part3.get('conflicts', 'N/A')}")
    print(f"  Arbitrajes:            {part3.get('arbitrage', 'N/A')}")
    print(f"  Part 3 ejecutado:      {'Sí' if part3 else 'No'}")
    print(f"  Aprobaciones completas: {part3.get('all_approved', False)}")
    print(f"  Documento generado:    {part3.get('document_generated', False)}")
    print(f"  Departamentos:         {len(resultado.get('part2_handoff', {}).get('departments', []))}")
    print(f"{'='*65}")

    if resultado.get("error_detail"):
        print(f"\n  ⚠️  Error en pipeline: {resultado['error_detail']}")

    return resultado


# =====================================================================
#  APROBACIONES usando el MISMO checkpoint que usó el pipeline
# =====================================================================

def aprobar_departamentos(ticket_id: str):
    """Aprueba todos los departamentos vía handle_approval_response().

    Usa el checkpoint en data/checkpoints/{ticket_id}.db, que es el
    MISMO que usó create_part3_pipeline() dentro del Nodo 9.
    """
    print(f"\n{'='*65}")
    print(f"  ✅ APROBANDO DEPARTAMENTOS")
    print(f"{'='*65}")

    checkpoint_db_path = str(CHECKPOINT_DIR / f"{ticket_id}.db")
    pipeline = create_part3_pipeline(checkpoint_db_path=checkpoint_db_path)

    checkpoint = pipeline.checkpointer.get(ticket_id)
    if not checkpoint:
        print(f"  ❌ No hay checkpoint para {ticket_id} en {checkpoint_db_path}")
        return False

    state = Part3PipelineState(**checkpoint)
    interrupted = state.interrupted_departments or []

    if not interrupted:
        print(f"  ℹ️  No hay departamentos interrumpidos")
        if state.department_approvals:
            for dept_id, a in state.department_approvals.items():
                print(f"    {dept_id}: {a.approval_status.value}")
        return True

    aprobados = 0
    for dept in interrupted:
        dept_id = dept if isinstance(dept, str) else dept.get("department_id")
        if not dept_id:
            continue

        # Si ya está aprobado, saltar
        approval_state = state.department_approvals.get(dept_id)
        if approval_state and approval_state.approval_status.value == "approved":
            print(f"    ℹ️  {dept_id} ya estaba aprobado")
            aprobados += 1
            continue

        aprobador = approval_state.approver_name if approval_state else "Sistema E2E"
        email = f"{aprobador.lower().replace(' ', '.')}@healthcore.com"

        # Llamar a handle_approval_response con el dict correcto
        approval_response = {
            "approval_status": "approved",
            "approver_name": aprobador,
            "approver_email": email,
            "rejection_reason": None,
            "requested_changes": None,
        }

        pipeline.handle_approval_response(
            ticket_id=ticket_id,
            department_id=dept_id,
            approval_response=approval_response,
        )
        print(f"    ✅ {dept_id} → APROBADO por {aprobador} ({email})")
        aprobados += 1

    # Recargar estado final tras aprobaciones
    checkpoint = pipeline.checkpointer.get(ticket_id)
    if checkpoint:
        state = Part3PipelineState(**checkpoint)
        if state.all_departments_approved:
            print(f"  ✅ TODOS LOS DEPARTAMENTOS APROBADOS")
            if state.final_document:
                print(f"  📄 Documento final generado: {state.final_document.document_path}")
        else:
            print(f"  ⚠️  No todos aprobaron aún")

    print(f"{'='*65}")
    return True


# =====================================================================
#  SINCRONIZACIÓN A POSTGRESQL
# =====================================================================

def sincronizar_a_postgresql(ticket_id: str):
    """Sincroniza el checkpoint de Part 3 a PostgreSQL."""
    print(f"\n{'='*65}")
    print(f"  💾 SINCRONIZANDO CHECKPOINT → POSTGRESQL")
    print(f"{'='*65}")

    checkpoint_db_path = str(CHECKPOINT_DIR / f"{ticket_id}.db")
    pipeline = create_part3_pipeline(checkpoint_db_path=checkpoint_db_path)
    checkpoint = pipeline.checkpointer.get(ticket_id)

    if not checkpoint:
        print(f"  ⚠️  No hay checkpoint para sincronizar")
        return False

    state = Part3PipelineState(**checkpoint)

    with Session(engine) as session:
        # 1. DepartmentSectionDB
        sections = session.exec(
            select(DepartmentSectionDB).where(DepartmentSectionDB.ticket_id == ticket_id)
        ).all()
        dept_map = {s.department_id: s for s in sections}
        updated = 0

        for dept_id, approval in state.department_approvals.items():
            if dept_id in dept_map:
                sec = dept_map[dept_id]
                sec.approval_status = approval.approval_status.value
                sec.approver = approval.approver_name
                # Asegurar timezone-aware
                approved_at = approval.approved_at_utc
                if approved_at and approved_at.tzinfo is None:
                    approved_at = approved_at.replace(tzinfo=timezone.utc)
                sec.approved_at = approved_at
                updated += 1
            else:
                print(f"    ⚠️  {dept_id} no encontrado en PostgreSQL")

        # 2. TicketDB
        ticket = session.exec(
            select(TicketDB).where(TicketDB.ticket_id == ticket_id)
        ).first()

        if ticket:
            if state.all_departments_approved and state.final_document:
                ticket.status = TicketStatus.TERMINADO.value
                ticket.final_document_path = state.final_document.document_path
                generated_at = state.final_document.generated_at_utc
                if generated_at and generated_at.tzinfo is None:
                    generated_at = generated_at.replace(tzinfo=timezone.utc)
                ticket.part3_completed_at = generated_at
            elif state.department_approvals:
                approved_count = sum(
                    1 for a in state.department_approvals.values()
                    if a.approval_status.value == "approved"
                )
                if approved_count > 0:
                    ticket.status = TicketStatus.PARCIALMENTE_APROBADO.value
                else:
                    ticket.status = TicketStatus.ESPERANDO_APROBACION.value
            else:
                ticket.status = TicketStatus.ESPERANDO_APROBACION.value

        session.commit()
        print(f"    ✅ {updated} departamentos sincronizados")
        print(f"    ✅ Ticket → {ticket.status if ticket else '?'}")
        print(f"{'='*65}")
        return True


# =====================================================================
#  VERIFICACIÓN FINAL
# =====================================================================

def verificar_resultado_final(ticket_id: str):
    """Verifica el estado final del ticket en PostgreSQL y checkpoint."""
    print(f"\n{'='*65}")
    print(f"  📊 VERIFICACIÓN FINAL")
    print(f"{'='*65}")

    with Session(engine) as session:
        ticket = session.exec(
            select(TicketDB).where(TicketDB.ticket_id == ticket_id)
        ).first()

        if not ticket:
            print(f"  ❌ Ticket no encontrado en BD")
            return False

        print(f"  Ticket:       {ticket.ticket_id}")
        print(f"  Estado:       {ticket.status}")
        print(f"  Doc path:     {ticket.final_document_path or 'N/A'}")
        print(f"  Part 3 time:  {ticket.part3_completed_at or 'N/A'}")
        print(f"  Error:        {ticket.error_detail or 'Ninguno'}")

        sections = session.exec(
            select(DepartmentSectionDB).where(DepartmentSectionDB.ticket_id == ticket_id)
        ).all()

        print(f"\n  Departamentos ({len(sections)}):")
        for s in sections:
            icon = "✅" if s.approval_status == "approved" else "⏳"
            print(f"    {icon} {s.department_id:15s} {s.approval_status or 'pendiente':20s} {s.approver or '-'}")

        # Verificar documento en checkpoint
        checkpoint_db_path = str(CHECKPOINT_DIR / f"{ticket_id}.db")
        pipeline = create_part3_pipeline(checkpoint_db_path=checkpoint_db_path)
        checkpoint = pipeline.checkpointer.get(ticket_id)

        if checkpoint:
            state = Part3PipelineState(**checkpoint)
            if state.final_document:
                print(f"\n  📄 Documento Final en checkpoint:")
                print(f"     Path:  {state.final_document.document_path}")
                print(f"     Secs:  {len(state.final_document.sections)}")
                print(f"     Compl: {state.final_document.is_complete}")
                for sec in state.final_document.sections:
                    preview = sec.content[:80].replace("\n", " ").strip()
                    print(f"     → {sec.department_id}: {len(sec.content)} chars")
                    print(f"       \"{preview}...\"")
        else:
            print(f"\n  ⚠️  No hay checkpoint en {checkpoint_db_path}")
            
        # Verificar si el archivo de documento existe físicamente
        if ticket.final_document_path and os.path.exists(ticket.final_document_path):
            print(f"\n  ✅ Archivo de documento EXISTE en disco: {ticket.final_document_path}")
        elif ticket.final_document_path:
            print(f"\n  ⚠️  Archivo de documento NO existe en disco: {ticket.final_document_path}")

        ok = ticket.status == TicketStatus.TERMINADO.value
        print(f"\n  {'─'*60}")
        if ok:
            print(f"  ✅ VEREDICTO: CICLO E2E COMPLETO — Partes 1, 2 y 3 unificados")
        else:
            print(f"  ❌ VEREDICTO: Ticket no está en terminado (estado: {ticket.status})")
        print(f"{'='*65}")
        return ok


# =====================================================================
#  MAIN
# =====================================================================

def main():
    ticket_id = f"e2e-full-{uuid.uuid4().hex[:8]}"
    pdf_path = elegir_pdf()

    print(f"\n{'★'*65}")
    print(f"  🚀 CICLO E2E COMPLETO — Partes 1 + 2 + 3 + Aprobaciones")
    print(f"  Ticket: {ticket_id}")
    print(f"  PDF:    {pdf_path}")
    print(f"  DB:     Supabase PostgreSQL")
    print(f"  Checkpoint: {CHECKPOINT_DIR / f'{ticket_id}.db'}")
    print(f"{'★'*65}")

    t0 = time.time()

    # 1. Crear ticket con PDF
    with Session(engine) as session:
        crear_ticket_en_db(ticket_id, pdf_path, session)
        print(f"  📝 Ticket creado en BD con PDF asignado")

    # 2. Pipeline completo (Parts 1 + 2 + 3)
    resultado = asyncio.run(pipeline_completo(ticket_id))

    estado = resultado.get("status", "desconocido")
    part3 = resultado.get("part3_result", {})

    # 3. Si el pipeline espera aprobaciones, las procesamos
    if part3.get("conflicts", 0) > 0 or estado == TicketStatus.ESPERANDO_APROBACION.value:
        ok_aprobaciones = aprobar_departamentos(ticket_id)
        if ok_aprobaciones:
            sincronizar_a_postgresql(ticket_id)
    else:
        print(f"  ℹ️  Pipeline no requiere aprobaciones (estado={estado})")
        # Aún así sincronizar si hay algún resultado
        if part3:
            sincronizar_a_postgresql(ticket_id)

    # 4. Verificación final
    exito = verificar_resultado_final(ticket_id)

    t_total = time.time() - t0
    print(f"\n  ⏱️  Tiempo total: {t_total:.1f}s")

    if exito:
        print(f"  🎉 CICLO COMPLETO EXITOSO")
    else:
        print(f"  ❌ El ciclo no completó correctamente")
        sys.exit(1)


if __name__ == "__main__":
    main()