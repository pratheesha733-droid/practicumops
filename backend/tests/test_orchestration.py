from app.models import OperationalTask, TaskStatus, TaskType, WorkflowStatus
from app.repositories.memory import InMemoryRepository
from app.orchestration import (
    DeterministicWorkflowOrchestrator,
    WorkflowOrchestrator,
    execute_workflow_orchestration,
)


def test_workflow_orchestration_contract_is_tracked_by_protocol():
    orchestrator = DeterministicWorkflowOrchestrator()
    assert isinstance(orchestrator, WorkflowOrchestrator)


def test_execute_workflow_orchestration_advances_workflow_step():
    repository = InMemoryRepository()
    workflow_id = "workflow-orchestration"
    repository.set(
        "workflows",
        workflow_id,
        {
            "workflow_id": workflow_id,
            "session_id": "session-orchestration",
            "status": WorkflowStatus.CREATED.value,
            "current_step": "inventory",
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-01-01T00:00:00+00:00",
        },
    )
    repository.set(
        "tasks",
        "task-1",
        {
            "task_id": "task-1",
            "workflow_id": workflow_id,
            "type": TaskType.REPAIR.value,
            "title": "Repair cart",
            "status": TaskStatus.COMPLETED.value,
            "idempotency_key": "repair:cart",
        },
    )

    result = execute_workflow_orchestration(repository, workflow_id)

    assert result["workflow_id"] == workflow_id
    assert result["status"] == WorkflowStatus.READY.value
    assert result["advanced"] is True
    assert repository.get("workflows", workflow_id)["status"] == WorkflowStatus.READY.value


def test_execute_workflow_orchestration_requires_completed_tasks_before_ready():
    repository = InMemoryRepository()
    workflow_id = "workflow-ready-gate"
    repository.set(
        "workflows",
        workflow_id,
        {
            "workflow_id": workflow_id,
            "session_id": "session-ready-gate",
            "status": WorkflowStatus.VERIFYING.value,
            "current_step": "verification",
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-01-01T00:00:00+00:00",
        },
    )
    repository.set(
        "tasks",
        "task-1",
        {
            "task_id": "task-1",
            "workflow_id": workflow_id,
            "type": TaskType.REPAIR.value,
            "title": "Repair cart",
            "status": TaskStatus.OPEN.value,
            "idempotency_key": "repair:cart",
        },
    )

    try:
        execute_workflow_orchestration(repository, workflow_id)
    except ValueError as exc:
        assert "ready" in str(exc).lower()
    else:
        assert False, "Expected workflow orchestration to block a ready transition until tasks are complete"
