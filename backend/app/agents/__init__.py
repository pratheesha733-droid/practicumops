"""ADK coordinator and specialist agents package."""

from datetime import datetime, timezone
from typing import Protocol, runtime_checkable

from app.models import WorkflowEvent, WorkflowStatus
from app.orchestration import execute_workflow_orchestration
from app.repositories import Repository
from app.tools.deterministic import record_agent_event

# Phase 5 new classes
from app.agents.base import AgentResult, CoordinatorDecision, SpecialistAgent
from app.agents.coordinator import CoordinatorAgent
from app.agents.specialists import (
    BatchPlannerAgent,
    InventoryAnalystAgent,
    RequirementAnalystAgent,
    TaskExecutorAgent,
)
from app.agents.verification import VerificationAgent

# Phase 1-4 existing classes (backward compatibility)


@runtime_checkable
class AgentExecutor(Protocol):
    def execute(self, repository: Repository, workflow_id: str) -> dict:
        ...


class DeterministicAgentExecutor:
    def execute(self, repository: Repository, workflow_id: str) -> dict:
        workflow = repository.get("workflows", workflow_id)
        if workflow is None:
            raise KeyError(f"Workflow not found: {workflow_id}")

        current_status = WorkflowStatus(workflow["status"])
        if current_status in {WorkflowStatus.READY, WorkflowStatus.BLOCKED}:
            workflow["agent_executed"] = False
            return workflow

        result = execute_workflow_orchestration(repository, workflow_id)
        result["agent_executed"] = True
        record_agent_event(
            repository,
            WorkflowEvent(
                workflow_id=workflow_id,
                event_type="agent_execution",
                summary=f"Agent executed workflow {workflow_id} and advanced to {result['status']}",
                actor="agent",
                created_at=datetime.now(timezone.utc),
            ),
        )
        return result


def execute_agent_workflow(repository: Repository, workflow_id: str) -> dict:
    executor = DeterministicAgentExecutor()
    return executor.execute(repository, workflow_id)


__all__ = [
    # Phase 5 new
    "AgentResult",
    "CoordinatorDecision",
    "SpecialistAgent",
    "CoordinatorAgent",
    "RequirementAnalystAgent",
    "InventoryAnalystAgent",
    "BatchPlannerAgent",
    "TaskExecutorAgent",
    # Phase 1-4 existing (backward compatibility)
    "AgentExecutor",
    "DeterministicAgentExecutor",
    "execute_agent_workflow",
]
