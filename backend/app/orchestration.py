from datetime import datetime, timezone
from typing import Protocol, runtime_checkable

from app.models import WorkflowEvent, WorkflowStatus
from app.repositories import Repository
from app.tools.deterministic import record_agent_event, update_workflow_status, verify_required_tasks


@runtime_checkable
class WorkflowOrchestrator(Protocol):
    def orchestrate(self, repository: Repository, workflow_id: str) -> dict:
        ...


class DeterministicWorkflowOrchestrator:
    def orchestrate(self, repository: Repository, workflow_id: str) -> dict:
        workflow = repository.get("workflows", workflow_id)
        if workflow is None:
            raise KeyError(f"Workflow not found: {workflow_id}")

        current_status = WorkflowStatus(workflow["status"])
        if current_status in {WorkflowStatus.READY, WorkflowStatus.BLOCKED}:
            workflow["advanced"] = False
            return workflow

        advanced = False
        while True:
            next_status = self._next_status(current_status)
            if next_status == current_status:
                break

            if next_status == WorkflowStatus.READY and not verify_required_tasks(repository, workflow_id):
                raise ValueError("Workflow cannot transition to ready until required tasks are complete")

            updated = update_workflow_status(repository, workflow_id, next_status)
            advanced = True
            record_agent_event(
                repository,
                WorkflowEvent(
                    workflow_id=workflow_id,
                    event_type="workflow_status_updated",
                    summary=f"Workflow status updated to {updated['status']}",
                    actor="system",
                    created_at=datetime.now(timezone.utc),
                ),
            )
            current_status = WorkflowStatus(updated["status"])
            if current_status in {WorkflowStatus.READY, WorkflowStatus.BLOCKED}:
                break

        result = repository.get("workflows", workflow_id)
        result["advanced"] = advanced
        return result

    def _next_status(self, current_status: WorkflowStatus) -> WorkflowStatus:
        lifecycle = {
            WorkflowStatus.CREATED: WorkflowStatus.INGESTING,
            WorkflowStatus.INGESTING: WorkflowStatus.ANALYZING,
            WorkflowStatus.ANALYZING: WorkflowStatus.PLANNING,
            WorkflowStatus.PLANNING: WorkflowStatus.AWAITING_APPROVAL,
            WorkflowStatus.AWAITING_APPROVAL: WorkflowStatus.EXECUTING,
            WorkflowStatus.EXECUTING: WorkflowStatus.VERIFYING,
            WorkflowStatus.VERIFYING: WorkflowStatus.READY,
            WorkflowStatus.READY: WorkflowStatus.READY,
            WorkflowStatus.AT_RISK: WorkflowStatus.BLOCKED,
            WorkflowStatus.BLOCKED: WorkflowStatus.BLOCKED,
        }
        return lifecycle.get(current_status, current_status)


def execute_workflow_orchestration(repository: Repository, workflow_id: str) -> dict:
    orchestrator = DeterministicWorkflowOrchestrator()
    return orchestrator.orchestrate(repository, workflow_id)
