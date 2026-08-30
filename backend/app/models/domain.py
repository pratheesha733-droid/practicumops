from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ReadinessVerdict(StrEnum):
    READY = "ready"
    AT_RISK = "at_risk"
    BLOCKED = "blocked"


class WorkflowStatus(StrEnum):
    CREATED = "created"
    INGESTING = "ingesting"
    ANALYZING = "analyzing"
    PLANNING = "planning"
    AWAITING_APPROVAL = "awaiting_approval"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    READY = "ready"
    AT_RISK = "at_risk"
    BLOCKED = "blocked"


class TaskType(StrEnum):
    REPAIR = "repair"
    REFILL = "refill"
    PREPARATION = "preparation"
    APPROVAL = "approval"


class TaskStatus(StrEnum):
    OPEN = "open"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    VERIFICATION_REQUIRED = "verification_required"
    COMPLETED = "completed"


class Lab(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    lab_id: str
    name: str
    department: str


class LaboratorySession(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    session_id: str
    lab_id: str
    experiment_name: str
    scheduled_at: datetime
    student_count: int = Field(gt=0)
    required_stations: int = Field(gt=0)
    status: str = "scheduled"


class Workflow(BaseModel):
    workflow_id: str
    session_id: str
    status: WorkflowStatus = WorkflowStatus.CREATED
    current_step: str | None = None
    readiness_verdict: ReadinessVerdict | None = None
    readiness_score: float | None = Field(default=None, ge=0, le=1)
    iteration_count: int = Field(default=0, ge=0)
    created_at: datetime
    updated_at: datetime


class OperationalTask(BaseModel):
    task_id: str | None = None
    workflow_id: str
    type: TaskType
    title: str
    assignee_id: str | None = None
    priority: str = "normal"
    status: TaskStatus = TaskStatus.OPEN
    deadline: datetime | None = None
    evidence: list[str] = Field(default_factory=list)
    idempotency_key: str


class WorkflowEvent(BaseModel):
    event_id: str | None = None
    workflow_id: str
    event_type: str
    summary: str
    actor: str = "system"
    created_at: datetime


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ApprovalRequest(BaseModel):
    approval_id: str | None = None
    workflow_id: str
    action: str
    requested_by: str
    reason: str
    idempotency_key: str
    status: ApprovalStatus = ApprovalStatus.PENDING
    created_at: datetime | None = None
    approved_by: str | None = None
    decision_reason: str | None = None
    decided_at: datetime | None = None


class Shortage(BaseModel):
    item: str
    required: int = Field(gt=0)
    available: int = Field(ge=0)
    shortage: int = Field(gt=0)


class Batch(BaseModel):
    batch_number: int = Field(gt=0)
    student_count: int = Field(gt=0)
    station_count: int = Field(gt=0)


class BatchPlan(BaseModel):
    batches: list[Batch]
    total_duration_minutes: int = Field(ge=0)


class PermittedAction(BaseModel):
    """Registry entry for an action that may require approval"""
    action_id: str
    action_name: str
    description: str
    requires_approval: bool = True
    created_at: datetime


class ApprovalSensitiveActionResult(BaseModel):
    """Consistent result structure for approval-sensitive mutations"""
    action_id: str
    action_name: str
    workflow_id: str
    status: str  # "allowed", "blocked", "approved", "pending"
    approval_id: str | None = None
    approval_status: ApprovalStatus | None = None
    execution_result: dict | None = None
    error_message: str | None = None
    audit_event_id: str | None = None
    executed_at: datetime | None = None
    idempotency_key: str


class AuditEvent(BaseModel):
    """Structured audit event for approval-sensitive mutations"""
    audit_id: str | None = None
    workflow_id: str
    action_name: str
    action_id: str
    actor: str
    status: str  # "allowed", "blocked", "approved", "rejected", "executed"
    details: dict = Field(default_factory=dict)
    created_at: datetime
