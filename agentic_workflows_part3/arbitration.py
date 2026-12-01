"""
Arbitration node — Explicit conflict resolution per CONTEXT §7.
Routes to fixed arbiter (not LLM consensus).

This module provides `arbitrate_conflict` which enforces
MAX_APPROVAL_ITERATIONS and returns a properly-constructed
ArbitrageOutcome compatible with Part3PipelineState.
"""

from typing import Dict, Any, List, Optional
from datetime import datetime
from enum import Enum
from .models_part3 import ConflictTrigger, ArbitrageDecision, ArbitrageOutcome


class ArbitrationRule(str, Enum):
    """Deterministic rules per conflict trigger"""
    CONTEXT_PHI_REJECTION = "phi-detected-auto-reject"
    CONTEXT_BAA_MISSING_US = "baa-missing-for-us-request-changes"
    CONTEXT_DPA_MISSING_UK = "dpa-missing-for-uk-request-changes"
    CONTEXT_CAPACITY_TO_WAREHOUSE = "cap-volume-to-warehouse-capacity"


ARBITRATION_MAPPING = {
    ConflictTrigger.PHI_DETECTED: {
        "rule": ArbitrationRule.CONTEXT_PHI_REJECTION,
        "arbiter": "Claire Whitfield",
        "decision": ArbitrageDecision.REJECT,
        "explanation": "PHI detected in draft — cannot proceed. Manual review required by Compliance.",
    },
    ConflictTrigger.BAA_DPA_MISMATCH: {
        "rule": ArbitrationRule.CONTEXT_BAA_MISSING_US,
        "arbiter": "Claire Whitfield",
        "decision": ArbitrageDecision.REQUEST_CHANGES,
        "explanation": "Missing BAA/DPA for client country. Request changes before approval.",
    },
    ConflictTrigger.CAPACITY_VS_POPULATION: {
        "rule": ArbitrationRule.CONTEXT_CAPACITY_TO_WAREHOUSE,
        "arbiter": "Tom Callahan",
        "decision": ArbitrageDecision.REQUEST_CHANGES,
        "explanation": "Capacity insufficient for covered population. Request changes to scope.",
    },
}


def arbitrate_conflict(
    ticket_id: str,
    conflict: Dict[str, Any],
    iteration_count: int = 1,
    max_iterations: int = 3,
) -> ArbitrageOutcome:
    """
    Deterministic arbitration per conflict trigger.
    Enforces iteration limit — when max_iterations is reached,
    escalates to manual review (REJECT + escalate_to_manual_review).
    
    Args:
        ticket_id: RFP ticket ID
        conflict: ConflictState dict (trigger_id, affected_departments, details)
        iteration_count: Current approval iteration (1-based)
        max_iterations: Max allowed iterations (default 3; matches MAX_APPROVAL_ITERATIONS)
    
    Returns:
        ArbitrageOutcome with conflict_id, decision, rationale, arbitrated_by, next_step
    """
    trigger = conflict.get("trigger_id")
    if trigger not in ARBITRATION_MAPPING:
        raise ValueError(f"Unknown trigger: {trigger}")
    
    mapping = ARBITRATION_MAPPING[trigger]
    
    # --- Enforce iteration limit ---
    if iteration_count >= max_iterations:
        decision = ArbitrageDecision.REJECT
        next_step = "escalate_to_manual_review"
        rationale = (
            f"Max iterations ({max_iterations}) reached for {trigger.value}. "
            f"Escalating to manual review. Last arbiter: {mapping['arbiter']}."
        )
    else:
        decision = mapping["decision"]
        next_step = (
            "request_changes"
            if decision == ArbitrageDecision.REQUEST_CHANGES
            else "reject"
        )
        rationale = mapping["explanation"]
    
    return ArbitrageOutcome(
        conflict_id=trigger,
        decision=decision,
        rationale=rationale,
        arbitrated_by=mapping["arbiter"],
        arbitrated_at_utc=datetime.utcnow(),
        next_step=next_step,
    )
