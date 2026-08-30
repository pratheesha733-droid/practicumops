"""Coordinator agent that orchestrates the workflow and delegates to specialists."""

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.agents.base import AgentResult, CoordinatorDecision
from app.agents.specialists import (
    BatchPlannerAgent,
    InventoryAnalystAgent,
    RequirementAnalystAgent,
    TaskExecutorAgent,
)
from app.agents.verification import VerificationAgent
from app.models import ApprovalStatus, ApprovalRequest, AuditEvent, WorkflowStatus
from app.repositories import Repository
from app.tools.deterministic import (
    approve_approval_request,
    get_permitted_action_registry,
    record_agent_event,
    record_audit_event,
    request_human_approval,
    update_workflow_status,
)
from app.models import WorkflowEvent


class CoordinatorAgent:
    """
    The coordinator agent owns the workflow and orchestrates specialists.

    The coordinator:
    - Loads workflow state from the repository
    - Inspects current status and task evidence
    - Chooses the next specialist deterministically
    - Calls specialists through wrapped tool interface (never direct Firestore)
    - Records all decisions in the audit trail
    - Updates workflow state only through validated mechanisms
    """

    def __init__(self, repository: Repository):
        """Initialize the coordinator with a repository."""
        self.repository = repository
        self.registry = get_permitted_action_registry()

    def execute_next_step(self, workflow_id: str) -> CoordinatorDecision:
        """
        Execute one coordinator decision cycle.

        This:
        1. Loads the workflow
        2. Inspects current state and evidence
        3. Chooses the next specialist
        4. Executes the specialist's action through tools
        5. Records the decision in audit_events
        6. Updates workflow status
        7. Returns the decision for logging

        Args:
            workflow_id: The workflow to advance

        Returns:
            CoordinatorDecision with full details of what was decided and why

        Raises:
            KeyError: If workflow not found
            ValueError: If invalid workflow state
        """
        workflow = self.repository.get("workflows", workflow_id)
        if workflow is None:
            raise KeyError(f"Workflow not found: {workflow_id}")

        current_status = WorkflowStatus(workflow["status"])

        # Terminal states - coordinator cannot act further
        if current_status in {WorkflowStatus.READY, WorkflowStatus.BLOCKED}:
            raise ValueError(f"Cannot advance workflow in terminal state: {current_status.value}")

        # Determine next specialist and decision
        next_specialist, decision_reasoning = self._choose_next_specialist(workflow_id, current_status)

        # Execute the specialist's tool
        result = self._execute_specialist_tool(workflow_id, next_specialist, workflow)

        # Determine next status based on specialist result
        next_status = self._next_workflow_status(current_status, result.status)

        # Update workflow status through validated mechanism
        if next_status != current_status:
            updated = update_workflow_status(self.repository, workflow_id, next_status)
            workflow = updated

        # Record the coordinator decision in audit trail
        decision_details = {
            "chosen_specialist": next_specialist,
            "reasoning": decision_reasoning,
            "specialist_result": {
                "agent_name": result.agent_name,
                "decision": result.decision,
                "status": result.status,
                "created_task_ids": result.created_task_ids,
            },
        }

        audit_event = AuditEvent(
            workflow_id=workflow_id,
            action_name="coordinator_decision",
            action_id=f"coordinator_step_{next_specialist}",
            actor="coordinator",
            status="executed",
            details=decision_details,
            created_at=datetime.now(timezone.utc),
        )
        recorded_audit = record_audit_event(self.repository, audit_event)

        # Also record as workflow event for backward compatibility
        record_agent_event(
            self.repository,
            WorkflowEvent(
                workflow_id=workflow_id,
                event_type="coordinator_decision",
                summary=f"Coordinator decided to use {next_specialist} specialist",
                actor="coordinator",
                created_at=datetime.now(timezone.utc),
            ),
        )

        # Return structured decision
        return CoordinatorDecision(
            workflow_id=workflow_id,
            decision=decision_reasoning,
            chosen_specialist=next_specialist,
            reasoning=decision_reasoning,
            previous_status=current_status.value,
            next_status=next_status.value,
            audit_event_id=recorded_audit.audit_id,
            created_at=datetime.now(timezone.utc),
        )

    def _choose_next_specialist(self, workflow_id: str, current_status: WorkflowStatus) -> tuple[str, str]:
        """
        Deterministically choose the next specialist based on workflow state.

        For the minimal MVP with seeded demo data, uses hardcoded rules:
        - CREATED → requirement_analyst (detect what needs to be done)
        - INGESTING → inventory_analyst (check what's available)
        - ANALYZING → batch_planner (plan execution batches)
        - PLANNING → task_executor (create and assign tasks)

        Args:
            workflow_id: The workflow being advanced
            current_status: The current workflow status

        Returns:
            Tuple of (specialist_name, reasoning_string)
        """
        specialist_map = {
            WorkflowStatus.CREATED: ("requirement_analyst", "Need to analyze requirements and detect what's required"),
            WorkflowStatus.INGESTING: ("inventory_analyst", "Need to check inventory against requirements"),
            WorkflowStatus.ANALYZING: ("batch_planner", "Need to plan execution batches based on inventory"),
            WorkflowStatus.PLANNING: ("task_executor", "Need to create tasks for execution"),
            WorkflowStatus.EXECUTING: ("verification_agent", "Need to verify required tasks are complete and determine final readiness"),
            WorkflowStatus.VERIFYING: ("verification_agent", "Need to verify final workflow readiness before marking ready"),
        }

        specialist, reasoning = specialist_map.get(
            current_status, ("unknown", "Workflow state does not map to specialist")
        )

        return specialist, reasoning

    def _execute_specialist_tool(
        self, workflow_id: str, specialist_name: str, workflow: dict[str, Any]
    ) -> AgentResult:
        """
        Execute a specialist's tool through the wrapped interface.

        Specialists are invoked through deterministic tools, which ensures:
        - Coordinator cannot access Firestore directly
        - All actions are validated and idempotent
        - Results are structured and auditable

        Args:
            workflow_id: The workflow
            specialist_name: Which specialist to invoke
            workflow: The workflow document for context

        Returns:
            AgentResult with decision and any created tasks
        """
        now = datetime.now(timezone.utc)

        # Load workflow context for specialist
        session_id = workflow.get("session_id")
        tasks = [task for task in self.repository.list("tasks") if task.get("workflow_id") == workflow_id]

        # Different tools for different specialists
        # All tools use existing deterministic functions to create/update data
        if specialist_name == "requirement_analyst":
            return RequirementAnalystAgent().execute(self.repository, workflow_id, {"workflow": workflow, "session_id": session_id, "tasks": tasks})
        elif specialist_name == "inventory_analyst":
            return InventoryAnalystAgent().execute(self.repository, workflow_id, {"workflow": workflow, "session_id": session_id, "tasks": tasks})
        elif specialist_name == "batch_planner":
            return BatchPlannerAgent().execute(self.repository, workflow_id, {"workflow": workflow, "session_id": session_id, "tasks": tasks})
        elif specialist_name == "task_executor":
            return TaskExecutorAgent().execute(self.repository, workflow_id, {"workflow": workflow, "session_id": session_id, "tasks": tasks})
        elif specialist_name == "verification_agent":
            return VerificationAgent().execute(self.repository, workflow_id, {"workflow": workflow, "session_id": session_id, "tasks": tasks})
        else:
            return AgentResult(
                agent_name=specialist_name,
                decision="Unknown specialist",
                status="error",
                error_message=f"No tool found for specialist {specialist_name}",
            )

    def _tool_requirement_analysis(
        self, workflow_id: str, session_id: str, tasks: list[dict], now: datetime
    ) -> AgentResult:
        """
        Requirement Analyst: Analyze what the experiment requires.

        For seeded demo: identifies that repair and refill tasks exist.
        """
        open_tasks = [t for t in tasks if t.get("status") == "open"]

        decision = f"Requirement analysis complete: found {len(open_tasks)} open tasks"
        reasoning_details = {
            "tasks_analyzed": len(tasks),
            "open_tasks": len(open_tasks),
            "task_types": list(set(t.get("type") for t in open_tasks)),
        }

        return AgentResult(
            agent_name="requirement_analyst",
            decision=decision,
            status="success",
            reasoning="Analyzed workflow requirements; open tasks identified",
            details=reasoning_details,
        )

    def _tool_inventory_analysis(
        self, workflow_id: str, session_id: str, tasks: list[dict], now: datetime
    ) -> AgentResult:
        """
        Inventory Analyst: Check inventory levels.

        For seeded demo: checks if refill tasks have sufficient inventory,
        recommends whether session can proceed.
        """
        inventory_items = list(self.repository.list("inventory"))
        shortages = [item for item in inventory_items if item.get("available", 0) < item.get("required", 0)]

        decision = f"Inventory analysis complete: {len(shortages)} shortages detected"
        reasoning_details = {
            "total_items": len(inventory_items),
            "shortages_count": len(shortages),
            "short_items": [s.get("name") for s in shortages],
        }

        return AgentResult(
            agent_name="inventory_analyst",
            decision=decision,
            status="success",
            reasoning="Analyzed inventory; shortages identified if any",
            details=reasoning_details,
        )

    def _tool_batch_planning(
        self, workflow_id: str, session_id: str, tasks: list[dict], now: datetime
    ) -> AgentResult:
        """
        Batch Planner: Plan execution batches.

        For seeded demo: plans batches for the experiment session.
        """
        session = self.repository.get("sessions", session_id)
        if not session:
            return AgentResult(
                agent_name="batch_planner",
                decision="No session found",
                status="error",
                error_message=f"Session {session_id} not found",
            )

        student_count = session.get("student_count", 0)
        required_stations = session.get("required_stations", 0)

        # Use existing batch planning tool
        from app.tools.deterministic import calculate_batch_plan

        if required_stations > 0 and student_count > 0:
            batch_plan = calculate_batch_plan(student_count, required_stations, 60)
            batch_count = len(batch_plan.batches)
        else:
            batch_count = 0

        decision = f"Batch planning complete: {batch_count} batches planned"
        reasoning_details = {
            "student_count": student_count,
            "required_stations": required_stations,
            "batch_count": batch_count,
        }

        return AgentResult(
            agent_name="batch_planner",
            decision=decision,
            status="success",
            reasoning="Planned execution batches for the session",
            details=reasoning_details,
        )

    def _tool_task_execution(
        self, workflow_id: str, session_id: str, tasks: list[dict], now: datetime
    ) -> AgentResult:
        """
        Task Executor: Mark tasks as ready for execution.

        For seeded demo: transitions open tasks to assigned/in_progress.
        """
        open_tasks = [t for t in tasks if t.get("status") == "open"]

        # For MVP, we don't modify tasks here; we just report readiness
        decision = f"Execution readiness confirmed for {len(open_tasks)} tasks"
        reasoning_details = {
            "ready_tasks": len(open_tasks),
            "task_ids": [t.get("task_id") for t in open_tasks[:3]],
        }

        return AgentResult(
            agent_name="task_executor",
            decision=decision,
            status="success",
            reasoning="Tasks are ready for execution",
            details=reasoning_details,
        )

    def _next_workflow_status(self, current_status: WorkflowStatus, specialist_result_status: str) -> WorkflowStatus:
        """
        Determine the next workflow status based on specialist result.

        Uses the existing workflow transitions defined in deterministic tools.

        Args:
            current_status: Current workflow status
            specialist_result_status: The specialist's result status ("success", "error", etc.)

        Returns:
            The next workflow status to transition to
        """
        from app.tools.deterministic import WORKFLOW_TRANSITIONS

        if specialist_result_status == "error":
            # If specialist encountered an error, mark at-risk
            return WorkflowStatus.AT_RISK

        if current_status == WorkflowStatus.VERIFYING:
            if specialist_result_status == "blocked":
                return WorkflowStatus.BLOCKED
            if specialist_result_status == "success":
                return WorkflowStatus.READY

        # Normal progression through the lifecycle
        next_states = WORKFLOW_TRANSITIONS.get(current_status, {current_status})
        if WorkflowStatus.INGESTING in next_states and current_status == WorkflowStatus.CREATED:
            return WorkflowStatus.INGESTING
        elif WorkflowStatus.ANALYZING in next_states and current_status == WorkflowStatus.INGESTING:
            return WorkflowStatus.ANALYZING
        elif WorkflowStatus.PLANNING in next_states and current_status == WorkflowStatus.ANALYZING:
            return WorkflowStatus.PLANNING
        elif WorkflowStatus.AWAITING_APPROVAL in next_states and current_status == WorkflowStatus.PLANNING:
            return WorkflowStatus.AWAITING_APPROVAL
        elif WorkflowStatus.EXECUTING in next_states and current_status == WorkflowStatus.AWAITING_APPROVAL:
            return WorkflowStatus.EXECUTING
        elif WorkflowStatus.VERIFYING in next_states and current_status == WorkflowStatus.EXECUTING:
            return WorkflowStatus.VERIFYING
        elif WorkflowStatus.READY in next_states and current_status == WorkflowStatus.VERIFYING:
            return WorkflowStatus.READY

        return current_status
