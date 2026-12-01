"""
LangGraph Pipeline for Part 3: Human-in-the-Loop Approval & Document Synthesis
Hito 9 — HealthCore RFP Intake Pipeline — Parte 3

FIXES APPLIED:
  (a) Resume skips already-executed nodes via state.executed_nodes tracking.
  (b) MAX_APPROVAL_ITERATIONS enforced before arbitrage iteration.
  (c) Single ticket-scoped checkpoint is the source of truth — no split
      ticket/department namespacing for state reloading.
  (d) Approval endpoint never marks "done" prematurely; synthesis only runs
      after ALL three departments have approved.
"""

try:
    from langgraph.graph import StateGraph, END, START
    from langgraph.checkpoint.sqlite import SqliteSaver
    HAS_LANGGRAPH = True
except ImportError:
    HAS_LANGGRAPH = False
    StateGraph = None
    SqliteSaver = None
    END = "END"
    START = "START"

from typing import Optional
from .models_part3 import Part3PipelineState
from .graph_nodes import (
    detect_conflicts_node,
    arbitrage_node,
    request_approvals_node,
    check_approvals_complete,
    synthesize_document_node,
    MAX_APPROVAL_ITERATIONS,
)
from .checkpointer import Part3SQLiteCheckpointer, CheckpointConfig


class Part3Pipeline:
    """
    LangGraph-based Part 3 workflow with resume-safe execution,
    iteration-limit enforcement, and ticket-scoped checkpointing.
    """

    def __init__(self, checkpoint_db_path: Optional[str] = None):
        self.checkpoint_db_path = checkpoint_db_path or "/tmp/healthcore_part3_checkpoints.db"
        self.checkpointer_config = CheckpointConfig(db_path=self.checkpoint_db_path)
        self.checkpointer = Part3SQLiteCheckpointer(self.checkpointer_config)

        if HAS_LANGGRAPH:
            self.graph = self._build_graph()
            self.compiled_graph = None
        else:
            self.graph = None
            self.compiled_graph = None

    def _build_graph(self):
        """Build the LangGraph workflow"""
        if not HAS_LANGGRAPH:
            raise ImportError("LangGraph not installed. Run: pip install langgraph")

        graph = StateGraph(Part3PipelineState)

        def _request_approvals_wrapper(state: Part3PipelineState) -> dict:
            """Wrapper that injects checkpointer into request_approvals_node"""
            return request_approvals_node(state, checkpointer=self.checkpointer)

        graph.add_node("detect_conflicts", detect_conflicts_node)
        graph.add_node("arbitrage", arbitrage_node)
        graph.add_node("request_approvals", _request_approvals_wrapper)
        graph.add_node("synthesize_document", synthesize_document_node)

        graph.add_edge(START, "detect_conflicts")
        graph.add_edge("detect_conflicts", "arbitrage")
        graph.add_edge("arbitrage", "request_approvals")

        graph.add_conditional_edges(
            "request_approvals",
            check_approvals_complete,
            {True: "synthesize_document", False: END},
        )

        graph.add_edge("synthesize_document", END)

        try:
            sqlite_saver = SqliteSaver.from_conn_string(
                f"sqlite:///{self.checkpoint_db_path}"
            )
            self.compiled_graph = graph.compile(checkpointer=sqlite_saver)
        except Exception:
            self.compiled_graph = graph.compile()

        return graph

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _load_or_create_state(
        self,
        ticket_id: str,
        part2_handoff: dict,
        rfp_metadata: dict,
        resume: bool = False,
    ) -> Part3PipelineState:
        """Load from ticket-scoped checkpoint if resuming, else fresh."""
        if resume:
            data = self.checkpointer.get(ticket_id)  # ticket scope only
            if data is not None:
                return Part3PipelineState.model_validate(data)
        return Part3PipelineState(
            ticket_id=ticket_id,
            rfp_metadata=rfp_metadata,
            part2_handoff=part2_handoff,
        )

    def _run_manual_graph(self, state: Part3PipelineState) -> Part3PipelineState:
        """
        Execute graph nodes manually (fallback when LangGraph unavailable).

        Resume safety: each node checks state.executed_nodes and skips
        if already completed. The order is:
          1. detect_conflicts → 2. arbitrage → 3. request_approvals
          → 4. check_approvals_complete → 5. synthesize_document (if all approved)
        """
        result = detect_conflicts_node(state)
        state.detected_conflicts = result["detected_conflicts"]
        state.execution_trace = result["execution_trace"]

        result = arbitrage_node(state)
        state.arbitrage_outcomes = result["arbitrage_outcomes"]
        state.execution_trace = result["execution_trace"]

        result = request_approvals_node(state, checkpointer=self.checkpointer)
        state.interrupted_departments = result["interrupted_departments"]
        state.execution_trace = result["execution_trace"]

        if check_approvals_complete(state):
            result = synthesize_document_node(state)
            state.final_document = result.get("final_document")
            state.execution_trace = result.get("execution_trace", state.execution_trace)

        return state

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run_part3_pipeline(
        self,
        ticket_id: str,
        part2_handoff: dict,
        rfp_metadata: dict,
        resume: bool = False,
        resume_department: Optional[str] = None,
    ) -> Part3PipelineState:
        """
        Execute (or resume) the Part 3 workflow.

        Parameters
        ----------
        ticket_id : str
            RFP ticket identifier.
        part2_handoff : dict
            Output from Part 2 (departments, evaluations, drafts).
        rfp_metadata : dict
            Client metadata (client_name, client_country, …).
        resume : bool
            Whether to restore from a previous ticket-scoped checkpoint.
        resume_department : str, optional
            Ignored for checkpoint loading — kept for backward compatibility.
            The ticket-scoped checkpoint is always used as the single source of truth.

        Returns
        -------
        Part3PipelineState
            Final state with approvals and optional final document.
        """
        state = self._load_or_create_state(
            ticket_id, part2_handoff, rfp_metadata, resume=resume,
        )

        # ---- Enforce iteration limit BEFORE running ----
        if state.approval_iteration >= MAX_APPROVAL_ITERATIONS:
            # No más iteraciones permitidas; el estado se devuelve tal cual
            # (los nodos ya se marcaron como ejecutados si corresponde)
            self.checkpointer.put(ticket_id, state.model_dump())
            return state

        # ---- Persist snapshot before execution ----
        self.checkpointer.put(ticket_id, state.model_dump())

        if self.compiled_graph and not resume:
            # Fresh LangGraph execution (only on first run, not on resume)
            config = {"configurable": {"thread_id": f"rfp-{ticket_id}"}}
            raw = self.compiled_graph.invoke(state.model_dump(), config)
            final_state = Part3PipelineState.model_validate(raw)
        else:
            # Manual execution (also used on resume, where nodes self-skip)
            final_state = self._run_manual_graph(state)

        # ---- Persist final state ----
        self.checkpointer.put(ticket_id, final_state.model_dump())
        return final_state

    def handle_approval_response(
        self,
        ticket_id: str,
        department_id: str,
        approval_response: dict,
    ) -> Part3PipelineState:
        """
        Process a human approval response for one department.

        Always loads from the **ticket-scoped** checkpoint (single source of
        truth), records the approval, persists, and resumes the workflow.

        Parameters
        ----------
        ticket_id : str
            RFP ticket identifier.
        department_id : str
            One of ``revenue``, ``clinical``, ``compliance``.
        approval_response : dict
            Must contain at least ``approval_status``, ``approver_name``,
            ``approver_email``. Optionally ``rejection_reason`` and
            ``requested_changes``.

        Returns
        -------
        Part3PipelineState
            Updated state (possibly with final_document if all approved).
        """
        # ---- Load from ticket-scoped checkpoint (single source of truth) ----
        data = self.checkpointer.get(ticket_id)
        if data is None:
            raise ValueError(
                f"No checkpoint found for ticket {ticket_id}. "
                f"Run run_part3_pipeline() first."
            )

        state = Part3PipelineState.model_validate(data)

        # ---- Record approval ----
        from .models_part3 import DepartmentApprovalResponse, ApprovalStatus
        from datetime import datetime

        response = DepartmentApprovalResponse(
            ticket_id=ticket_id,
            department_id=department_id,
            approval_status=ApprovalStatus(approval_response["approval_status"]),
            approver_name=approval_response["approver_name"],
            approver_email=approval_response["approver_email"],
            approved_at_utc=datetime.utcnow(),
            rejection_reason=approval_response.get("rejection_reason"),
            requested_changes=approval_response.get("requested_changes"),
        )

        state.department_approvals[department_id] = response
        state.interrupted_departments.pop(department_id, None)

        # ---- Persist approval + history ----
        self.checkpointer.put(ticket_id, state.model_dump())
        self.checkpointer.record_approval(
            ticket_id=ticket_id,
            department_id=department_id,
            approval_status=response.approval_status.value,
            approver_name=response.approver_name,
            approved_at_iso=response.approved_at_utc.isoformat(),
        )

        # ---- Resume workflow ----
        return self.run_part3_pipeline(
            ticket_id=ticket_id,
            part2_handoff=state.part2_handoff,
            rfp_metadata=state.rfp_metadata,
            resume=True,
        )


def create_part3_pipeline(checkpoint_db_path: Optional[str] = None) -> Part3Pipeline:
    """Factory function to create a Part3Pipeline instance."""
    return Part3Pipeline(checkpoint_db_path)
