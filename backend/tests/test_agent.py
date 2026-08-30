from fastapi.testclient import TestClient

from app.agents import AgentExecutor, DeterministicAgentExecutor, execute_agent_workflow
from app.models import TaskStatus, TaskType, WorkflowStatus
from app.repositories.memory import InMemoryRepository
from main import app


def test_agent_execution_contract_is_tracked_by_protocol():
    executor = DeterministicAgentExecutor()
    assert isinstance(executor, AgentExecutor)


def test_execute_agent_workflow_runs_deteministic_workflow_execution():
    repository = InMemoryRepository()
    workflow_id = "workflow-agent"
    repository.set(
        "workflows",
        workflow_id,
        {
            "workflow_id": workflow_id,
            "session_id": "session-agent",
            "status": WorkflowStatus.CREATED.value,
            "current_step": "inventory",
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-01-01T00:00:00+00:00",
        },
    )
    repository.set(
        "tasks",
        "task-agent",
        {
            "task_id": "task-agent",
            "workflow_id": workflow_id,
            "type": TaskType.REPAIR.value,
            "title": "Repair cart",
            "status": TaskStatus.COMPLETED.value,
            "idempotency_key": "repair:agent",
        },
    )

    result = execute_agent_workflow(repository, workflow_id)

    assert result["workflow_id"] == workflow_id
    assert result["status"] == WorkflowStatus.READY.value
    assert result["agent_executed"] is True
    assert repository.get("workflows", workflow_id)["status"] == WorkflowStatus.READY.value


def test_agent_execution_blocks_ready_until_required_tasks_are_complete():
    repository = InMemoryRepository()
    workflow_id = "workflow-agent-blocked"
    repository.set(
        "workflows",
        workflow_id,
        {
            "workflow_id": workflow_id,
            "session_id": "session-agent-blocked",
            "status": WorkflowStatus.VERIFYING.value,
            "current_step": "verification",
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-01-01T00:00:00+00:00",
        },
    )
    repository.set(
        "tasks",
        "task-agent-open",
        {
            "task_id": "task-agent-open",
            "workflow_id": workflow_id,
            "type": TaskType.REPAIR.value,
            "title": "Repair cart",
            "status": TaskStatus.OPEN.value,
            "idempotency_key": "repair:blocked",
        },
    )

    try:
        execute_agent_workflow(repository, workflow_id)
    except ValueError as exc:
        assert "required tasks" in str(exc).lower()
    else:
        assert False, "Expected agent execution to block readiness until tasks are complete"


def test_agent_execution_endpoint_records_events_and_is_repeatable():
    client = TestClient(app)
    workflow = client.post("/workflows", json={"session_id": "session-agent-repeat"}).json()
    task = client.post(
        f"/workflows/{workflow['workflow_id']}/tasks",
        json={"type": "repair", "title": "Repair cart", "idempotency_key": "repair:agent-repeat"},
    ).json()
    client.patch(f"/workflows/{workflow['workflow_id']}/tasks/{task['task_id']}/status", json={"status": "completed"})

    first = client.post(f"/workflows/{workflow['workflow_id']}/agent")
    second = client.post(f"/workflows/{workflow['workflow_id']}/agent")
    events = client.get(f"/workflows/{workflow['workflow_id']}/events")

    assert first.status_code == 200
    assert first.json()["status"] == "ready"
    assert second.status_code == 200
    assert second.json()["status"] == "ready"
    assert second.json()["agent_executed"] is False
    assert any(event["event_type"] == "agent_execution" for event in events.json())


def test_agent_execution_endpoint_rejects_invalid_transition():
    client = TestClient(app)
    workflow = client.post("/workflows", json={"session_id": "session-agent-invalid", "status": "blocked"}).json()

    response = client.post(f"/workflows/{workflow['workflow_id']}/agent")

    assert response.status_code == 200
    assert response.json()["status"] == "blocked"
    assert response.json()["agent_executed"] is False
