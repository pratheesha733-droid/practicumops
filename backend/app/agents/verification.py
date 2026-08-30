"""Deterministic verification agent for the Phase 5 workflow milestone."""

from __future__ import annotations

from typing import Any

from app.agents.base import AgentResult
from app.models import ReadinessVerdict, WorkflowStatus
from app.tools.deterministic import evaluate_workflow_readiness, verify_required_tasks


class VerificationAgent:
    """Verify readiness based on required task completion and existing deterministic rules."""

    def execute(self, repository: Any, workflow_id: str, context: dict[str, Any] | None = None) -> AgentResult:
        workflow = repository.get("workflows", workflow_id)
        if workflow is None:
            return AgentResult(
                agent_name="verification_agent",
                decision="Workflow not found",
                status="error",
                error_message=f"Workflow {workflow_id} not found",
            )

        if not workflow_id:
            return AgentResult(
                agent_name="verification_agent",
                decision="Invalid workflow identifier",
                status="error",
                error_message="workflow_id is required",
            )

        requirements_met = verify_required_tasks(repository, workflow_id)
        ready = evaluate_workflow_readiness(repository, workflow_id)

        if not requirements_met:
            return AgentResult(
                agent_name="verification_agent",
                decision="Verification blocked: required tasks are not complete",
                status="blocked",
                reasoning="Required tasks must be complete before workflow can be marked ready",
                details={
                    "workflow_id": workflow_id,
                    "required_tasks_complete": False,
                    "readiness_verdict": ReadinessVerdict.BLOCKED.value,
                    "ready": False,
                },
            )

        verdict = ReadinessVerdict.READY if ready else ReadinessVerdict.AT_RISK
        if workflow.get("status") == WorkflowStatus.BLOCKED.value:
            verdict = ReadinessVerdict.BLOCKED

        return AgentResult(
            agent_name="verification_agent",
            decision=f"Verification complete: workflow readiness verdict is {verdict.value}",
            status="success",
            reasoning="Verified required tasks and recalculated readiness using existing deterministic rules",
            details={
                "workflow_id": workflow_id,
                "required_tasks_complete": requirements_met,
                "readiness_verdict": verdict.value,
                "ready": ready,
            },
        )


__all__ = ["VerificationAgent"]
