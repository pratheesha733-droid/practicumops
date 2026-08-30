from app.models import ApprovalRequest, ApprovalStatus, OperationalTask, TaskType
from app.repositories import Repository
from app.repositories.firestore import FirestoreRepository, build_demo_seed
from app.repositories.memory import InMemoryRepository
from app.tools.deterministic import (
    approve_approval_request,
    calculate_batch_plan,
    calculate_shortages,
    create_operational_task,
    enforce_approval_gate,
    request_human_approval,
    verify_required_tasks,
)


def test_repository_contract_is_implemented_by_in_memory_repository():
    repository = InMemoryRepository()
    assert isinstance(repository, Repository)

    repository.set("tasks", "task-1", {"workflow_id": "workflow-1", "status": "open", "idempotency_key": "task:alpha"})
    repository.remember_idempotency_key("task:alpha", "task-1")

    assert repository.get("tasks", "task-1")["status"] == "open"
    assert repository.find_by_idempotency_key("task:alpha")["workflow_id"] == "workflow-1"
    assert list(repository.list("tasks")) == [{"workflow_id": "workflow-1", "status": "open", "idempotency_key": "task:alpha"}]


def test_calculate_shortages_returns_only_missing_items():
    shortages = calculate_shortages({"stations": 10, "jumper_wires": 30}, {"stations": 8, "jumper_wires": 12})
    assert [(item.item, item.shortage) for item in shortages] == [("stations", 2), ("jumper_wires", 18)]


def test_calculate_batch_plan_for_demo_session():
    plan = calculate_batch_plan(student_count=30, usable_stations=8, duration_minutes=60)
    assert [batch.student_count for batch in plan.batches] == [8, 8, 8, 6]
    assert plan.total_duration_minutes == 240


def test_task_creation_is_idempotent():
    repository = InMemoryRepository()
    task = OperationalTask(workflow_id="workflow-1", type=TaskType.REPAIR, title="Repair supply", idempotency_key="repair:supply-1")
    first = create_operational_task(repository, task)
    second = create_operational_task(repository, task)
    assert first.task_id == second.task_id
    assert len(list(repository.list("tasks"))) == 1


def test_required_tasks_are_verified_only_when_all_complete():
    repository = InMemoryRepository()
    task = OperationalTask(workflow_id="workflow-1", type=TaskType.REFILL, title="Refill wires", idempotency_key="refill:wires")
    create_operational_task(repository, task)
    assert verify_required_tasks(repository, "workflow-1") is False


def test_demo_seed_includes_required_firestore_collections_and_demo_details():
    seed = build_demo_seed()

    required_collections = {
        "labs",
        "sessions",
        "workflows",
        "workflow_events",
        "tasks",
        "staff",
        "equipment",
        "inventory",
        "documents",
        "approvals",
    }

    assert required_collections.issubset(seed.keys())
    assert seed["labs"]["ece-lab-01"]["department"] == "Electronics and Communication Engineering"
    assert seed["sessions"]["ece-opamp-demo-01"]["experiment_name"] == "Operational amplifier experiment"
    assert seed["sessions"]["ece-opamp-demo-01"]["student_count"] == 30
    assert seed["sessions"]["ece-opamp-demo-01"]["required_stations"] == 10
    assert any(item["name"] == "jumper_wires" and item["available"] < item["required"] for item in seed["inventory"].values())
    assert len(seed["staff"]) == 2
    assert any(item["status"] == "maintenance" for item in seed["equipment"].values())
    assert any(item["status"] == "damaged" for item in seed["equipment"].values())


def test_firestore_repository_can_seed_demo_documents_without_real_credentials():
    class FakeDocument:
        def __init__(self):
            self._data = {}

        def set(self, value):
            self._data = value

        def get(self):
            class Snapshot:
                def __init__(self, data):
                    self._data = data

                def exists(self):
                    return bool(self._data)

                def to_dict(self):
                    return self._data

            return Snapshot(self._data)

    class FakeCollection:
        def __init__(self):
            self.docs = {}

        def document(self, document_id):
            if document_id not in self.docs:
                self.docs[document_id] = FakeDocument()
            return self.docs[document_id]

        def stream(self):
            return [type("Snapshot", (), {"to_dict": lambda self, value=value: value})() for value in self.docs.values()]

    class FakeClient:
        def __init__(self):
            self.collections = {}

        def collection(self, name):
            if name not in self.collections:
                self.collections[name] = FakeCollection()
            return self.collections[name]

    repository = FirestoreRepository.__new__(FirestoreRepository)
    repository.client = FakeClient()

    repository.seed_demo_data()

    assert "labs" in repository.client.collections
    assert "sessions" in repository.client.collections
    assert repository.client.collections["labs"].docs["ece-lab-01"]._data["department"] == "Electronics and Communication Engineering"
    assert repository.client.collections["sessions"].docs["ece-opamp-demo-01"]._data["experiment_name"] == "Operational amplifier experiment"


def test_request_human_approval_creates_and_records_audit_event():
    repository = InMemoryRepository()
    workflow_id = "workflow-approval"
    repository.set(
        "workflows",
        workflow_id,
        {
            "workflow_id": workflow_id,
            "session_id": "session-approval",
            "status": "scheduled",
            "current_step": "schedule_change",
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-01-01T00:00:00+00:00",
        },
    )

    approval = request_human_approval(
        repository,
        ApprovalRequest(
            workflow_id=workflow_id,
            action="schedule_change",
            requested_by="lab-supervisor",
            reason="Move experiment to a later time slot",
            idempotency_key="approval:schedule-change",
        ),
    )

    assert approval.status == ApprovalStatus.PENDING
    assert approval.approval_id is not None
    assert repository.get("approvals", approval.approval_id)["status"] == ApprovalStatus.PENDING.value
    assert any(event["event_type"] == "approval_requested" for event in repository.list("workflow_events"))


def test_duplicate_approval_requests_are_idempotent():
    repository = InMemoryRepository()
    workflow_id = "workflow-approval-duplicate"
    repository.set(
        "workflows",
        workflow_id,
        {
            "workflow_id": workflow_id,
            "session_id": "session-approval-duplicate",
            "status": "scheduled",
            "current_step": "schedule_change",
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-01-01T00:00:00+00:00",
        },
    )

    first = request_human_approval(
        repository,
        ApprovalRequest(
            workflow_id=workflow_id,
            action="schedule_change",
            requested_by="lab-supervisor",
            reason="Move experiment to a later slot",
            idempotency_key="approval:duplicate",
        ),
    )
    second = request_human_approval(
        repository,
        ApprovalRequest(
            workflow_id=workflow_id,
            action="schedule_change",
            requested_by="lab-supervisor",
            reason="Move experiment to a later slot",
            idempotency_key="approval:duplicate",
        ),
    )

    assert first.approval_id == second.approval_id
    assert len(list(repository.list("approvals"))) == 1


def test_approval_required_action_is_blocked_until_granted():
    repository = InMemoryRepository()
    workflow_id = "workflow-approval-blocked"
    repository.set(
        "workflows",
        workflow_id,
        {
            "workflow_id": workflow_id,
            "session_id": "session-approval-blocked",
            "status": "scheduled",
            "current_step": "schedule_change",
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-01-01T00:00:00+00:00",
        },
    )

    try:
        enforce_approval_gate(repository, workflow_id, "schedule_change")
    except ValueError as exc:
        assert "approval" in str(exc).lower()
    else:
        assert False, "Expected approval-required action to be blocked until approved"


def test_approved_action_proceeds_after_approval_decision():
    repository = InMemoryRepository()
    workflow_id = "workflow-approval-approved"
    repository.set(
        "workflows",
        workflow_id,
        {
            "workflow_id": workflow_id,
            "session_id": "session-approval-approved",
            "status": "scheduled",
            "current_step": "schedule_change",
            "created_at": "2024-01-01T00:00:00+00:00",
            "updated_at": "2024-01-01T00:00:00+00:00",
        },
    )

    approval = request_human_approval(
        repository,
        ApprovalRequest(
            workflow_id=workflow_id,
            action="schedule_change",
            requested_by="lab-supervisor",
            reason="Move experiment to a later time slot",
            idempotency_key="approval:granted",
        ),
    )
    approved = approve_approval_request(
        repository,
        approval.approval_id,
        decision=ApprovalStatus.APPROVED,
        decided_by="lab-manager",
        decision_reason="Approved by lab manager",
    )

    assert approved.status == ApprovalStatus.APPROVED
    assert enforce_approval_gate(repository, workflow_id, "schedule_change") is True
    assert any(event["event_type"] == "approval_decision" for event in repository.list("workflow_events"))


def test_invalid_approval_data_is_rejected():
    repository = InMemoryRepository()
    try:
        request_human_approval(
            repository,
            ApprovalRequest(
                workflow_id="",
                action="",
                requested_by="",
                reason="",
                idempotency_key="",
            ),
        )
    except ValueError:
        pass
    else:
        assert False, "Expected invalid approval request to raise ValueError"
