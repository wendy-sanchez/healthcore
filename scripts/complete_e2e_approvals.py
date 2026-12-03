#!/usr/bin/env python3
"""
🧪 complete_e2e_approvals.py — Completa el ciclo E2E aprobando los 3 departamentos
y generando el documento final.

Flujo:
  1. Toma el ticket del E2E anterior (o permite especificar ticket_id)
  2. Aprueba cada departamento vía handle_approval_response
  3. Verifica que el estado final sea 'terminado'
  4. Verifica que el documento final se haya generado

Usage:
    uv run python scripts/complete_e2e_approvals.py <ticket_id>
"""

import sys
import json
from pathlib import Path
from datetime import datetime, timezone

from dotenv import load_dotenv
load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from sqlmodel import Session, select
from services.api.database import get_sql_engine
from services.api.models_rfp import TicketDB, DepartmentSectionDB
from agentic_workflows_part3.graph import create_part3_pipeline
from agentic_workflows_part3.models_part3 import ApprovalStatus


def approve_departments(ticket_id: str):
    """Approve all interrupted departments and verify final state."""
    
    engine = get_sql_engine()
    checkpoint_dir = Path('/workspaces/healthcore/data/checkpoints')
    checkpoint_path = str(checkpoint_dir / f'{ticket_id}.db')
    
    print(f"{'='*70}")
    print(f"  COMPLETANDO CICLO E2E — Ticket: {ticket_id}")
    print(f"{'='*70}")
    
    # ── Step 1: Create pipeline and load checkpoint ─────────────────
    print(f"\n📦 Checkpoint: {checkpoint_path}")
    
    if not Path(checkpoint_path).exists():
        print(f"❌ No checkpoint found for ticket {ticket_id}")
        print(f"   Run test_full_integration_e2e.py first to create the pipeline state.")
        return False
    
    pipeline = create_part3_pipeline(checkpoint_db_path=checkpoint_path)
    
    # ── Step 2: Find which departments are interrupted ──────────────
    from agentic_workflows_part3.checkpointer import Part3SQLiteCheckpointer, CheckpointConfig
    cp = Part3SQLiteCheckpointer(CheckpointConfig(db_path=checkpoint_path))
    
    # Get all approval threads
    approvals = cp.get_approval_history(ticket_id=ticket_id)
    already_approved = {a.department_id for a in approvals if a.approval_status == ApprovalStatus.APPROVED}
    
    print(f"\n  Aprobaciones ya registradas: {already_approved}")
    
    # Check DB for department sections
    with Session(engine) as session:
        dept_sections = session.exec(
            select(DepartmentSectionDB).where(
                DepartmentSectionDB.ticket_id == ticket_id
            )
        ).all()
        
        departments_in_db = {d.department_id: d for d in dept_sections}
        
        # Also check handoff_payload from ticket
        ticket = session.exec(
            select(TicketDB).where(TicketDB.ticket_id == ticket_id)
        ).first()
    
    # Determine departments to approve
    if departments_in_db:
        all_departments = list(departments_in_db.keys())
    elif ticket and ticket.handoff_payload:
        hp = ticket.handoff_payload
        if isinstance(hp, str):
            hp = json.loads(hp)
        depts = hp.get("departments", hp.get("part2_handoff", {}).get("departments", []))
        all_departments = [d.get("department_id") for d in depts]
    else:
        all_departments = ["revenue", "clinical", "compliance"]
    
    pending = [d for d in all_departments if d not in already_approved]
    
    print(f"  Departamentos del ticket: {all_departments}")
    print(f"  Pendientes de aprobar:    {pending}")
    
    if not pending:
        print("  ✅ Todos los departamentos ya están aprobados.")
    
    # ── Step 3: Approve each pending department ─────────────────────
    approvers = {
        "revenue": {"name": "Tom Callahan", "email": "tom@healthcore.com"},
        "clinical": {"name": "Dr. Marcus Reid", "email": "marcus@healthcore.com"},
        "compliance": {"name": "Claire Whitfield", "email": "claire@healthcore.com"},
    }
    
    for dept_id in pending:
        print(f"\n  ▶️  Aprobando {dept_id}...")
        approver = approvers.get(dept_id, {"name": "System Test", "email": "test@healthcore.com"})
        
        try:
            state = pipeline.handle_approval_response(
                ticket_id=ticket_id,
                department_id=dept_id,
                approval_response={
                    "approval_status": "approved",
                    "approver_name": approver["name"],
                    "approver_email": approver["email"],
                },
            )
            print(f"     ✅ {dept_id} aprobado por {approver['name']}")
        except Exception as e:
            print(f"     ❌ {dept_id} falló: {e}")
            return False
    
    # ── Step 4: Verify final state ──────────────────────────────────
    print(f"\n{'─'*70}")
    print(f"  VERIFICACIÓN DE ESTADO FINAL")
    print(f"{'─'*70}")
    
    with Session(engine) as session:
        ticket = session.exec(
            select(TicketDB).where(TicketDB.ticket_id == ticket_id)
        ).first()
        
        if not ticket:
            print("❌ Ticket no encontrado en DB")
            return False
        
        print(f"  Estado del ticket:   {ticket.status}")
        print(f"  Documento final:     {ticket.final_document_path or 'No generado'}")
        print(f"  Part 3 completado:   {ticket.part3_completed_at or 'No'}")
        print(f"  Error:               {ticket.error_detail or 'Ninguno'}")
        
        # Check document exists
        if ticket.final_document_path:
            doc_path = Path(ticket.final_document_path)
            if doc_path.exists():
                content = doc_path.read_text()
                print(f"  Tamaño del doc:      {len(content)} caracteres")
                print(f"\n  📄 Documento preview:\n{content[:500]}...\n")
            else:
                print(f"  ⚠️  Documento path existe en DB pero archivo no en disco: {doc_path}")
        
        # Final status check
        if ticket.status == "terminado":
            print(f"\n  ✅ CICLO E2E COMPLETO — Partes 1, 2 y 3 integradas como flujo único")
            print(f"     Ticket {ticket_id} → terminado con documento final")
            return True
        elif ticket.status == "esperando_aprobacion":
            print(f"\n  ⚠️  Ticket aún en esperando_aprobacion — faltan aprobaciones")
            return False
        else:
            print(f"\n  ⚠️  Estado inesperado: {ticket.status}")
            return False


def main():
    if len(sys.argv) < 2:
        print("Uso: uv run python scripts/complete_e2e_approvals.py <ticket_id>")
        print("")
        print("Para obtener el ticket_id del último E2E, revisa la salida de:")
        print("  uv run python scripts/test_full_integration_e2e.py")
        sys.exit(1)
    
    ticket_id = sys.argv[1]
    success = approve_departments(ticket_id)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()