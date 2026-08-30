from datetime import datetime, timezone
from math import ceil
from typing import Callable
from uuid import uuid4

from app.models import (
    ApprovalRequest,
    ApprovalSensitiveActionResult,
    ApprovalStatus,
    AuditEvent,
    Batch,
    BatchPlan,
    OperationalTask,
    PermittedAction,
    Shortage,
    TaskStatus,
    WorkflowEvent,
    WorkflowStatus,
)
from app.repositories.memory import InMemoryRepository


WORKFLOW_TRANSITIONS: dict[WorkflowStatus, set[WorkflowStatus]] = {
    WorkflowStatus.CREATED: {WorkflowStatus.INGESTING, WorkflowStatus.AT_RISK, WorkflowStatus.BLOCKED},
    WorkflowStatus.INGESTING: {WorkflowStatus.ANALYZING, WorkflowStatus.AT_RISK, WorkflowStatus.BLOCKED},
    WorkflowStatus.ANALYZING: {WorkflowStatus.PLANNING, WorkflowStatus.AT_RISK, WorkflowStatus.BLOCKED},
    WorkflowStatus.PLANNING: {WorkflowStatus.AWAITING_APPROVAL, WorkflowStatus.AT_RISK, WorkflowStatus.BLOCKED},
    WorkflowStatus.AWAITING_APPROVAL: {WorkflowStatus.EXECUTING, WorkflowStatus.AT_RISK, WorkflowStatus.BLOCKED},
    WorkflowStatus.EXECUTING: {WorkflowStatus.VERIFYING, WorkflowStatus.AT_RISK, WorkflowStatus.BLOCKED},
    WorkflowStatus.VERIFYING: {WorkflowStatus.READY, WorkflowStatus.AT_RISK, WorkflowStatus.BLOCKED},
    WorkflowStatus.READY: {WorkflowStatus.READY},
    WorkflowStatus.AT_RISK: {WorkflowStatus.BLOCKED},
    WorkflowStatus.BLOCKED: set(),
}


def calculate_shortages(requirements: dict[str, int], inventory: dict[str, int]) -> list[Shortage]:
    shortages: list[Shortage] = []
    for item, required in requirements.items():
        available = max(0, inventory.get(item, 0))
        if required > available:
            shortages.append(Shortage(item=item, required=required, available=available, shortage=required - available))
    return shortages


def calculate_batch_plan(student_count: int, usable_stations: int, duration_minutes: int) -> BatchPlan:
    if student_count <= 0 or usable_stations <= 0 or duration_minutes <= 0:
        raise ValueError("student_count, usable_stations, and duration_minutes must be positive")
    batch_count = ceil(student_count / usable_stations)
    batches = [
        Batch(
            batch_number=index,
            student_count=min(usable_stations, student_count - ((index - 1) * usable_stations)),
            station_count=min(usable_stations, student_count - ((index - 1) * usable_stations)),
        )
        for index in range(1, batch_count + 1)
    ]
    return BatchPlan(batches=batches, total_duration_minutes=batch_count * duration_minutes)


def create_operational_task(repository: InMemoryRepository, task: OperationalTask) -> OperationalTask:
    existing = repository.find_by_idempotency_key(task.idempotency_key)
    if existing:
        return OperationalTask.model_validate(existing)
    task.task_id = task.task_id or str(uuid4())
    repository.set("tasks", task.task_id, task.model_dump(mode="json"))
    repository.remember_idempotency_key(task.idempotency_key, task.task_id)
    return task


def validate_workflow_transition(current_status: WorkflowStatus | str, next_status: WorkflowStatus | str) -> bool:
    current = WorkflowStatus(current_status) if isinstance(current_status, str) else current_status
    next = WorkflowStatus(next_status) if isinstance(next_status, str) else next_status
    if current == next:
        return True
    return next in WORKFLOW_TRANSITIONS.get(current, set())


def update_workflow_status(repository: InMemoryRepository, workflow_id: str, status: WorkflowStatus | str) -> dict:
    workflow = repository.get("workflows", workflow_id)
    if workflow is None:
        raise KeyError(f"Workflow not found: {workflow_id}")

    current_status = WorkflowStatus(workflow["status"])
    next_status = WorkflowStatus(status) if isinstance(status, str) else status

    if next_status == WorkflowStatus.READY and not verify_required_tasks(repository, workflow_id):
        raise ValueError("Workflow cannot transition to ready until required tasks are complete")
    if not validate_workflow_transition(current_status, next_status):
        raise ValueError(f"Invalid workflow transition from {current_status.value} to {next_status.value}")

    workflow["status"] = next_status.value
    workflow["updated_at"] = datetime.now(timezone.utc).isoformat()
    repository.set("workflows", workflow_id, workflow)
    return workflow


def evaluate_workflow_readiness(repository: InMemoryRepository, workflow_id: str) -> bool:
    workflow = repository.get("workflows", workflow_id)
    if workflow is None:
        raise KeyError(f"Workflow not found: {workflow_id}")
    return verify_required_tasks(repository, workflow_id)


def record_agent_event(repository: InMemoryRepository, event: WorkflowEvent) -> WorkflowEvent:
    event.event_id = event.event_id or str(uuid4())
    repository.set("workflow_events", event.event_id, event.model_dump(mode="json"))
    return event


def verify_required_tasks(repository: InMemoryRepository, workflow_id: str) -> bool:
    tasks = [task for task in repository.list("tasks") if task.get("workflow_id") == workflow_id]
    return bool(tasks) and all(task.get("status") == TaskStatus.COMPLETED.value for task in tasks)


def request_human_approval(repository: InMemoryRepository, approval_request: ApprovalRequest) -> ApprovalRequest:
    if not approval_request.workflow_id or not approval_request.action or not approval_request.requested_by:
        raise ValueError("workflow_id, action, and requested_by are required")
    if not approval_request.reason or not approval_request.idempotency_key:
        raise ValueError("reason and idempotency_key are required")

    workflow = repository.get("workflows", approval_request.workflow_id)
    if workflow is None:
        raise KeyError(f"Workflow not found: {approval_request.workflow_id}")

    for existing in repository.list("approvals"):
        if existing.get("workflow_id") == approval_request.workflow_id and existing.get("action") == approval_request.action:
            if existing.get("idempotency_key") == approval_request.idempotency_key or existing.get("status") == ApprovalStatus.PENDING.value:
                return ApprovalRequest.model_validate(existing)

    approval_request.approval_id = approval_request.approval_id or str(uuid4())
    approval_request.created_at = approval_request.created_at or datetime.now(timezone.utc)
    approval_request.status = ApprovalStatus.PENDING
    repository.set("approvals", approval_request.approval_id, approval_request.model_dump(mode="json"))
    record_agent_event(
        repository,
        WorkflowEvent(
            workflow_id=approval_request.workflow_id,
            event_type="approval_requested",
            summary=f"Human approval requested for {approval_request.action} on workflow {approval_request.workflow_id}",
            actor=approval_request.requested_by,
            created_at=datetime.now(timezone.utc),
        ),
    )
    return approval_request


def approve_approval_request(
    repository: InMemoryRepository,
    approval_id: str,
    *,
    decision: ApprovalStatus | str,
    decided_by: str,
    decision_reason: str,
) -> ApprovalRequest:
    if not approval_id or not decided_by or not decision_reason:
        raise ValueError("approval_id, decided_by, and decision_reason are required")

    approval_document = repository.get("approvals", approval_id)
    if approval_document is None:
        raise KeyError(f"Approval not found: {approval_id}")

    approval = ApprovalRequest.model_validate(approval_document)
    approval.status = ApprovalStatus(decision) if isinstance(decision, str) else decision
    approval.approved_by = decided_by
    approval.decision_reason = decision_reason
    approval.decided_at = datetime.now(timezone.utc)
    repository.set("approvals", approval_id, approval.model_dump(mode="json"))
    record_agent_event(
        repository,
        WorkflowEvent(
            workflow_id=approval.workflow_id,
            event_type="approval_decision",
            summary=f"Approval for {approval.action} was {approval.status.value} by {decided_by}",
            actor=decided_by,
            created_at=datetime.now(timezone.utc),
        ),
    )
    return approval


def enforce_approval_gate(repository: InMemoryRepository, workflow_id: str, action: str) -> bool:
    if not workflow_id or not action:
        raise ValueError("workflow_id and action are required")

    approvals = [approval for approval in repository.list("approvals") if approval.get("workflow_id") == workflow_id and approval.get("action") == action]
    if not approvals:
        raise ValueError(f"Approval is required before {action} can proceed")

    latest = max(approvals, key=lambda item: item.get("decided_at") or item.get("created_at") or "")
    if latest.get("status") != ApprovalStatus.APPROVED.value:
        raise ValueError(f"Approval is required before {action} can proceed")
    return True


class PermittedActionRegistry:
    """Centralized registry for approval-required actions"""
    
    def __init__(self):
        self._permitted_actions: dict[str, PermittedAction] = {}
        self._initialize_default_actions()
    
    def _initialize_default_actions(self):
        """Initialize built-in permitted actions"""
        default_actions = [
            PermittedAction(
                action_id="workflow_execute",
                action_name="execute_workflow",
                description="Execute an operational workflow",
                requires_approval=True,
                created_at=datetime.now(timezone.utc),
            ),
            PermittedAction(
                action_id="task_complete",
                action_name="complete_task",
                description="Mark an operational task as complete",
                requires_approval=True,
                created_at=datetime.now(timezone.utc),
            ),
            PermittedAction(
                action_id="schedule_procurement",
                action_name="schedule_procurement",
                description="Schedule procurement of materials",
                requires_approval=True,
                created_at=datetime.now(timezone.utc),
            ),
            PermittedAction(
                action_id="schedule_repair",
                action_name="schedule_repair",
                description="Schedule equipment repair",
                requires_approval=True,
                created_at=datetime.now(timezone.utc),
            ),
        ]
        for action in default_actions:
            self._permitted_actions[action.action_id] = action
    
    def is_permitted(self, action_id: str) -> bool:
        """Check if an action is in the permitted registry"""
        return action_id in self._permitted_actions
    
    def requires_approval(self, action_id: str) -> bool:
        """Check if an action requires approval"""
        action = self._permitted_actions.get(action_id)
        if action is None:
            return False
        return action.requires_approval
    
    def register_action(self, action: PermittedAction) -> None:
        """Register a new permitted action"""
        self._permitted_actions[action.action_id] = action
    
    def get_action(self, action_id: str) -> PermittedAction | None:
        """Get an action by ID"""
        return self._permitted_actions.get(action_id)
    
    def list_actions(self) -> list[PermittedAction]:
        """List all permitted actions"""
        return list(self._permitted_actions.values())


# Global registry instance
_permitted_action_registry = PermittedActionRegistry()


def record_audit_event(repository: InMemoryRepository, audit_event: AuditEvent) -> AuditEvent:
    """Record a structured audit event for approval-sensitive mutations"""
    if not audit_event.workflow_id or not audit_event.action_name or not audit_event.actor:
        raise ValueError("workflow_id, action_name, and actor are required")
    
    audit_event.audit_id = audit_event.audit_id or str(uuid4())
    repository.set("audit_events", audit_event.audit_id, audit_event.model_dump(mode="json"))
    
    # Also record as a workflow event for backward compatibility
    record_agent_event(
        repository,
        WorkflowEvent(
            workflow_id=audit_event.workflow_id,
            event_type=f"audit_{audit_event.status}",
            summary=f"Audit: {audit_event.action_name} - {audit_event.status}",
            actor=audit_event.actor,
            created_at=audit_event.created_at,
        ),
    )
    
    return audit_event


def enforce_permitted_action(
    repository: InMemoryRepository,
    workflow_id: str,
    action_id: str,
    action_name: str,
    requested_by: str,
    reason: str = "Approval required for sensitive action",
    idempotency_key: str | None = None,
    mutation_fn: Callable[[InMemoryRepository], dict] | None = None,
) -> ApprovalSensitiveActionResult:
    """
    Enforce permitted-action policy with approval workflow.
    
    This function:
    1. Checks if action is in permitted registry (rejects if not)
    2. Requests approval if required
    3. Enforces approval gate
    4. Executes mutation function if provided (idempotent)
    5. Returns structured result
    6. Records audit event
    
    Args:
        repository: The data repository
        workflow_id: The workflow being acted upon
        action_id: The action identifier
        action_name: The human-readable action name
        requested_by: The actor requesting the action
        reason: Reason for the action
        idempotency_key: Key for idempotent execution
        mutation_fn: Callable that performs the mutation (receives repository)
    
    Returns:
        ApprovalSensitiveActionResult with full details
    """
    
    if not workflow_id or not action_id or not action_name:
        raise ValueError("workflow_id, action_id, and action_name are required")
    
    # Generate idempotency key if not provided
    if not idempotency_key:
        idempotency_key = f"{action_id}:{workflow_id}:{requested_by}:{datetime.now(timezone.utc).isoformat()}"
    
    # Check if workflow exists
    workflow = repository.get("workflows", workflow_id)
    if workflow is None:
        raise KeyError(f"Workflow not found: {workflow_id}")
    
    # Initialize result
    result = ApprovalSensitiveActionResult(
        action_id=action_id,
        action_name=action_name,
        workflow_id=workflow_id,
        status="blocked",
        idempotency_key=idempotency_key,
    )
    
    # Step 1: Check if action is permitted
    if not _permitted_action_registry.is_permitted(action_id):
        result.status = "blocked"
        result.error_message = f"Action {action_id} is not in the permitted-action registry"
        
        # Record rejection audit event
        audit_event = AuditEvent(
            workflow_id=workflow_id,
            action_name=action_name,
            action_id=action_id,
            actor=requested_by,
            status="blocked",
            details={"reason": "Action not permitted", "idempotency_key": idempotency_key},
            created_at=datetime.now(timezone.utc),
        )
        result.audit_event_id = record_audit_event(repository, audit_event).audit_id
        
        return result
    
    # Step 2: Check if approval is required
    if not _permitted_action_registry.requires_approval(action_id):
        # No approval needed - execute immediately
        if mutation_fn:
            # Check for idempotency
            existing_mutations = [
                m for m in repository.list("mutations")
                if m.get("idempotency_key") == idempotency_key
            ]
            if existing_mutations:
                # Return cached result
                result.status = "approved"
                result.execution_result = existing_mutations[0].get("result")
                result.executed_at = existing_mutations[0].get("executed_at")
                return result
            
            try:
                execution_result = mutation_fn(repository)
                mutation_record = {
                    "idempotency_key": idempotency_key,
                    "action_id": action_id,
                    "workflow_id": workflow_id,
                    "result": execution_result,
                    "executed_at": datetime.now(timezone.utc).isoformat(),
                }
                repository.set("mutations", str(uuid4()), mutation_record)
                
                result.status = "approved"
                result.execution_result = execution_result
                result.executed_at = datetime.now(timezone.utc)
                
                # Record success audit event
                audit_event = AuditEvent(
                    workflow_id=workflow_id,
                    action_name=action_name,
                    action_id=action_id,
                    actor=requested_by,
                    status="executed",
                    details={"idempotency_key": idempotency_key, "result": execution_result},
                    created_at=datetime.now(timezone.utc),
                )
                result.audit_event_id = record_audit_event(repository, audit_event).audit_id
                
                return result
            except Exception as e:
                result.status = "blocked"
                result.error_message = f"Mutation execution failed: {str(e)}"
                
                # Record error audit event
                audit_event = AuditEvent(
                    workflow_id=workflow_id,
                    action_name=action_name,
                    action_id=action_id,
                    actor=requested_by,
                    status="blocked",
                    details={"reason": "Mutation execution failed", "error": str(e)},
                    created_at=datetime.now(timezone.utc),
                )
                result.audit_event_id = record_audit_event(repository, audit_event).audit_id
                
                return result
        else:
            result.status = "allowed"
            return result
    
    # Step 3: Request approval
    approval_request = ApprovalRequest(
        workflow_id=workflow_id,
        action=action_id,
        requested_by=requested_by,
        reason=reason,
        idempotency_key=idempotency_key,
    )
    
    approval = request_human_approval(repository, approval_request)
    result.approval_id = approval.approval_id
    result.approval_status = approval.status
    
    # Step 4: Check if approval is granted
    if approval.status != ApprovalStatus.APPROVED:
        result.status = "pending"
        result.error_message = f"Approval pending for action {action_id}"
        
        # Record pending audit event
        audit_event = AuditEvent(
            workflow_id=workflow_id,
            action_name=action_name,
            action_id=action_id,
            actor=requested_by,
            status="pending",
            details={"approval_id": approval.approval_id, "idempotency_key": idempotency_key},
            created_at=datetime.now(timezone.utc),
        )
        result.audit_event_id = record_audit_event(repository, audit_event).audit_id
        
        return result
    
    # Step 5: Approval granted - execute mutation if provided
    if mutation_fn:
        # Check for idempotency
        existing_mutations = [
            m for m in repository.list("mutations")
            if m.get("idempotency_key") == idempotency_key
        ]
        if existing_mutations:
            # Return cached result
            result.status = "approved"
            result.execution_result = existing_mutations[0].get("result")
            result.executed_at = existing_mutations[0].get("executed_at")
            
            # Record repeated audit event
            audit_event = AuditEvent(
                workflow_id=workflow_id,
                action_name=action_name,
                action_id=action_id,
                actor=requested_by,
                status="executed",
                details={"idempotency_key": idempotency_key, "cached": True},
                created_at=datetime.now(timezone.utc),
            )
            result.audit_event_id = record_audit_event(repository, audit_event).audit_id
            
            return result
        
        try:
            execution_result = mutation_fn(repository)
            mutation_record = {
                "idempotency_key": idempotency_key,
                "action_id": action_id,
                "workflow_id": workflow_id,
                "approval_id": approval.approval_id,
                "result": execution_result,
                "executed_at": datetime.now(timezone.utc).isoformat(),
            }
            repository.set("mutations", str(uuid4()), mutation_record)
            
            result.status = "approved"
            result.execution_result = execution_result
            result.executed_at = datetime.now(timezone.utc)
            
            # Record success audit event
            audit_event = AuditEvent(
                workflow_id=workflow_id,
                action_name=action_name,
                action_id=action_id,
                actor=requested_by,
                status="executed",
                details={"approval_id": approval.approval_id, "idempotency_key": idempotency_key, "result": execution_result},
                created_at=datetime.now(timezone.utc),
            )
            result.audit_event_id = record_audit_event(repository, audit_event).audit_id
            
            return result
        except Exception as e:
            result.status = "blocked"
            result.error_message = f"Mutation execution failed: {str(e)}"
            
            # Record error audit event
            audit_event = AuditEvent(
                workflow_id=workflow_id,
                action_name=action_name,
                action_id=action_id,
                actor=requested_by,
                status="blocked",
                details={"reason": "Mutation execution failed", "error": str(e), "approval_id": approval.approval_id},
                created_at=datetime.now(timezone.utc),
            )
            result.audit_event_id = record_audit_event(repository, audit_event).audit_id
            
            return result
    else:
        # No mutation function - just return approved status
        result.status = "approved"
        
        # Record approval audit event
        audit_event = AuditEvent(
            workflow_id=workflow_id,
            action_name=action_name,
            action_id=action_id,
            actor=requested_by,
            status="approved",
            details={"approval_id": approval.approval_id, "idempotency_key": idempotency_key},
            created_at=datetime.now(timezone.utc),
        )
        result.audit_event_id = record_audit_event(repository, audit_event).audit_id
        
        return result


def get_permitted_action_registry() -> PermittedActionRegistry:
    """Get the global permitted action registry"""
    return _permitted_action_registry
