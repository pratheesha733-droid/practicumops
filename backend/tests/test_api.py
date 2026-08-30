from fastapi.testclient import TestClient

from main import app


def test_health_endpoint():
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_endpoint():
    response = TestClient(app).get("/readiness")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_create_workflow_and_task_flow():
    client = TestClient(app)

    create_workflow = client.post("/workflows", json={"session_id": "session-123", "current_step": "inventory"})
    assert create_workflow.status_code == 200
    workflow = create_workflow.json()
    assert workflow["session_id"] == "session-123"
    assert workflow["status"] == "created"

    create_task = client.post(
        f"/workflows/{workflow['workflow_id']}/tasks",
        json={"type": "repair", "title": "Repair supply cart", "idempotency_key": "repair:supply-cart"},
    )
    assert create_task.status_code == 200
    task = create_task.json()
    assert task["workflow_id"] == workflow["workflow_id"]
    assert task["status"] == "open"

    tasks = client.get(f"/workflows/{workflow['workflow_id']}/tasks")
    assert tasks.status_code == 200
    assert len(tasks.json()) == 1


def test_workflow_status_and_task_completion_flow():
    client = TestClient(app)

    workflow_response = client.post("/workflows", json={"session_id": "session-456"})
    workflow = workflow_response.json()

    task_response = client.post(
        f"/workflows/{workflow['workflow_id']}/tasks",
        json={"type": "refill", "title": "Refill consumables", "idempotency_key": "refill:consumables"},
    )
    task = task_response.json()

    status_response = client.patch(f"/workflows/{workflow['workflow_id']}/status", json={"status": "ingesting"})
    assert status_response.status_code == 200
    assert status_response.json()["status"] == "ingesting"

    complete_response = client.patch(f"/workflows/{workflow['workflow_id']}/tasks/{task['task_id']}/status", json={"status": "completed"})
    assert complete_response.status_code == 200
    assert complete_response.json()["status"] == "completed"

    verify_response = client.get(f"/workflows/{workflow['workflow_id']}/ready")
    assert verify_response.status_code == 200
    assert verify_response.json()["ready"] is True


def test_invalid_workflow_transition_is_rejected():
    client = TestClient(app)
    workflow = client.post("/workflows", json={"session_id": "session-invalid"}).json()

    response = client.patch(f"/workflows/{workflow['workflow_id']}/status", json={"status": "ready"})
    assert response.status_code == 400
    assert "transition" in response.json()["detail"].lower()


def test_workflow_ready_is_blocked_until_required_tasks_are_complete():
    client = TestClient(app)
    workflow = client.post("/workflows", json={"session_id": "session-ready"}).json()
    client.post(f"/workflows/{workflow['workflow_id']}/tasks", json={"type": "repair", "title": "Repair cart", "idempotency_key": "repair:ready"})

    response = client.patch(f"/workflows/{workflow['workflow_id']}/status", json={"status": "ready"})
    assert response.status_code == 400
    assert "required tasks" in response.json()["detail"].lower()


def test_workflow_events_are_persisted_for_lifecycle_changes():
    client = TestClient(app)
    workflow = client.post("/workflows", json={"session_id": "session-events"}).json()

    client.patch(f"/workflows/{workflow['workflow_id']}/status", json={"status": "ingesting"})
    response = client.get(f"/workflows/{workflow['workflow_id']}/events")

    assert response.status_code == 200
    assert len(response.json()) >= 1
    assert response.json()[0]["event_type"] == "workflow_status_updated"


def test_orchestration_endpoint_executes_full_lifecycle_sequence():
    client = TestClient(app)
    workflow = client.post("/workflows", json={"session_id": "session-orchestrate-full"}).json()
    task = client.post(
        f"/workflows/{workflow['workflow_id']}/tasks",
        json={"type": "repair", "title": "Repair cart", "idempotency_key": "repair:full"},
    ).json()
    client.patch(f"/workflows/{workflow['workflow_id']}/tasks/{task['task_id']}/status", json={"status": "completed"})

    response = client.post(f"/workflows/{workflow['workflow_id']}/orchestrate")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["advanced"] is True


def test_orchestration_endpoint_blocks_ready_after_incomplete_tasks():
    client = TestClient(app)
    workflow = client.post("/workflows", json={"session_id": "session-orchestrate-blocked", "status": "verifying"}).json()

    response = client.post(f"/workflows/{workflow['workflow_id']}/orchestrate")

    assert response.status_code == 400
    assert "required tasks" in response.json()["detail"].lower()


def test_orchestration_endpoint_records_event_and_is_repeatable():
    client = TestClient(app)
    workflow = client.post("/workflows", json={"session_id": "session-orchestrate-repeat"}).json()
    task = client.post(
        f"/workflows/{workflow['workflow_id']}/tasks",
        json={"type": "repair", "title": "Repair cart", "idempotency_key": "repair:repeat"},
    ).json()
    client.patch(f"/workflows/{workflow['workflow_id']}/tasks/{task['task_id']}/status", json={"status": "completed"})

    first = client.post(f"/workflows/{workflow['workflow_id']}/orchestrate")
    second = client.post(f"/workflows/{workflow['workflow_id']}/orchestrate")
    events = client.get(f"/workflows/{workflow['workflow_id']}/events")

    assert first.status_code == 200
    assert first.json()["status"] == "ready"
    assert second.status_code == 200
    assert second.json()["status"] == "ready"
    assert second.json()["advanced"] is False
    assert any(event["event_type"] == "workflow_status_updated" for event in events.json())


def test_orchestration_endpoint_rejects_invalid_execution_path():
    client = TestClient(app)
    workflow = client.post("/workflows", json={"session_id": "session-orchestrate-invalid", "status": "blocked"}).json()

    response = client.post(f"/workflows/{workflow['workflow_id']}/orchestrate")

    assert response.status_code == 200
    assert response.json()["status"] == "blocked"
    assert response.json()["advanced"] is False


def test_missing_workflow_and_task_return_404():
    client = TestClient(app)

    missing_workflow = client.get("/workflows/does-not-exist")
    assert missing_workflow.status_code == 404

    workflow = client.post("/workflows", json={"session_id": "session-missing"}).json()
    missing_task = client.patch(f"/workflows/{workflow['workflow_id']}/tasks/does-not-exist/status", json={"status": "completed"})
    assert missing_task.status_code == 404
