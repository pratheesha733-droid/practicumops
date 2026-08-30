from collections.abc import Iterable
from typing import Any

from google.cloud import firestore

from app.repositories import Repository


def build_demo_seed() -> dict[str, dict[str, dict[str, Any]]]:
    return {
        "labs": {
            "ece-lab-01": {
                "lab_id": "ece-lab-01",
                "name": "Electronics & Communication Engineering Laboratory",
                "department": "Electronics and Communication Engineering",
                "capacity": 10,
                "status": "active",
            }
        },
        "sessions": {
            "ece-opamp-demo-01": {
                "session_id": "ece-opamp-demo-01",
                "lab_id": "ece-lab-01",
                "experiment_name": "Operational amplifier experiment",
                "scheduled_at": "2026-09-01T09:00:00+00:00",
                "student_count": 30,
                "required_stations": 10,
                "available_stations": 10,
                "status": "scheduled",
                "readiness": "at_risk",
            }
        },
        "workflows": {
            "wf-ece-opamp-demo-01": {
                "workflow_id": "wf-ece-opamp-demo-01",
                "session_id": "ece-opamp-demo-01",
                "status": "created",
                "current_step": "inventory",
                "readiness_verdict": "at_risk",
                "readiness_score": 0.5,
                "iteration_count": 0,
                "created_at": "2026-09-01T08:30:00+00:00",
                "updated_at": "2026-09-01T08:30:00+00:00",
            }
        },
        "workflow_events": {
            "evt-ece-opamp-demo-01-001": {
                "event_id": "evt-ece-opamp-demo-01-001",
                "workflow_id": "wf-ece-opamp-demo-01",
                "event_type": "workflow_created",
                "summary": "Operational amplifier lab session created",
                "actor": "system",
                "created_at": "2026-09-01T08:30:00+00:00",
            }
        },
        "tasks": {
            "task-ece-01": {
                "task_id": "task-ece-01",
                "workflow_id": "wf-ece-opamp-demo-01",
                "type": "repair",
                "title": "Repair oscilloscope bench station",
                "assignee_id": "staff-001",
                "priority": "high",
                "status": "open",
                "deadline": "2026-09-01T08:45:00+00:00",
                "evidence": ["oscilloscope under maintenance"],
                "idempotency_key": "repair:oscilloscope:ece-opamp-demo-01",
            },
            "task-ece-02": {
                "task_id": "task-ece-02",
                "workflow_id": "wf-ece-opamp-demo-01",
                "type": "repair",
                "title": "Replace damaged power supply",
                "assignee_id": "staff-002",
                "priority": "high",
                "status": "open",
                "deadline": "2026-09-01T08:50:00+00:00",
                "evidence": ["damaged power supply"],
                "idempotency_key": "repair:power-supply:ece-opamp-demo-01",
            },
            "task-ece-03": {
                "task_id": "task-ece-03",
                "workflow_id": "wf-ece-opamp-demo-01",
                "type": "refill",
                "title": "Restock jumper wires",
                "assignee_id": "staff-001",
                "priority": "normal",
                "status": "open",
                "deadline": "2026-09-01T08:55:00+00:00",
                "evidence": ["insufficient jumper-wire inventory"],
                "idempotency_key": "refill:jumper-wires:ece-opamp-demo-01",
            },
        },
        "staff": {
            "staff-001": {
                "staff_id": "staff-001",
                "name": "Asha Nair",
                "role": "Laboratory Assistant",
                "department": "Electronics and Communication Engineering",
                "status": "available",
            },
            "staff-002": {
                "staff_id": "staff-002",
                "name": "Rohan Kumar",
                "role": "Laboratory Assistant",
                "department": "Electronics and Communication Engineering",
                "status": "available",
            },
        },
        "equipment": {
            "equipment-oscilloscope-01": {
                "equipment_id": "equipment-oscilloscope-01",
                "name": "Oscilloscope",
                "category": "measurement",
                "location": "bench-04",
                "status": "maintenance",
                "assigned_to": "staff-001",
            },
            "equipment-power-supply-01": {
                "equipment_id": "equipment-power-supply-01",
                "name": "Power Supply",
                "category": "power",
                "location": "bench-02",
                "status": "damaged",
                "assigned_to": "staff-002",
            },
            "equipment-breadboard-01": {
                "equipment_id": "equipment-breadboard-01",
                "name": "Breadboard Kit",
                "category": "prototype",
                "location": "bench-01",
                "status": "ready",
                "assigned_to": "staff-001",
            },
        },
        "inventory": {
            "jumper_wires": {
                "item_id": "jumper_wires",
                "name": "jumper_wires",
                "required": 30,
                "available": 12,
                "shortage": 18,
                "unit": "set",
                "status": "insufficient",
            },
            "resistors": {
                "item_id": "resistors",
                "name": "resistors",
                "required": 30,
                "available": 30,
                "shortage": 0,
                "unit": "pack",
                "status": "sufficient",
            },
        },
        "documents": {
            "document-opamp-sop": {
                "document_id": "document-opamp-sop",
                "title": "Operational amplifier experiment SOP",
                "category": "procedure",
                "status": "approved",
                "owner": "staff-001",
            }
        },
        "approvals": {
            "approval-opamp-demo-01": {
                "approval_id": "approval-opamp-demo-01",
                "session_id": "ece-opamp-demo-01",
                "approver": "staff-002",
                "status": "pending",
                "requested_at": "2026-09-01T08:35:00+00:00",
            }
        },
    }


class FirestoreRepository(Repository):
    """Small Firestore gateway; domain tools remain independent of the SDK."""

    def __init__(self, project: str | None = None, database: str = "(default)") -> None:
        self.client = firestore.Client(project=project, database=database)

    def get(self, collection: str, document_id: str) -> dict[str, Any] | None:
        snapshot = self.client.collection(collection).document(document_id).get()
        return snapshot.to_dict() if snapshot.exists else None

    def set(self, collection: str, document_id: str, value: dict[str, Any]) -> None:
        self.client.collection(collection).document(document_id).set(value)

    def list(self, collection: str) -> Iterable[dict[str, Any]]:
        return [document.to_dict() for document in self.client.collection(collection).stream()]

    def find_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        snapshot = self.client.collection("idempotency_keys").document(key).get()
        if not snapshot.exists:
            return None
        document_id = snapshot.to_dict().get("document_id")
        return self.get("tasks", document_id) if document_id else None

    def remember_idempotency_key(self, key: str, document_id: str) -> None:
        self.client.collection("idempotency_keys").document(key).set({"document_id": document_id})

    def seed_demo_data(self) -> dict[str, dict[str, dict[str, Any]]]:
        seed = build_demo_seed()
        for collection_name, documents in seed.items():
            for document_id, payload in documents.items():
                self.set(collection_name, document_id, payload)
        return seed
