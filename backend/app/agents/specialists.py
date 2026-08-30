"""Deterministic specialist agents for the Phase 5 workflow milestone."""

from __future__ import annotations

from typing import Any

from app.agents.base import AgentResult, SpecialistAgent
from app.models import OperationalTask, TaskStatus, TaskType
from app.tools.deterministic import calculate_batch_plan, create_operational_task


class RequirementAnalystAgent:
    """Analyze workflow requirements and report the required work."""

    def execute(self, repository: Any, workflow_id: str, context: dict[str, Any] | None = None) -> AgentResult:
        workflow = repository.get("workflows", workflow_id)
        if workflow is None:
            return AgentResult(
                agent_name="requirement_analyst",
                decision="Workflow not found",
                status="error",
                error_message=f"Workflow {workflow_id} not found",
            )

        tasks = [task for task in repository.list("tasks") if task.get("workflow_id") == workflow_id]
        open_tasks = [task for task in tasks if str(task.get("status", "")).lower() in {"open", "assigned", "in_progress"}]
        task_types = sorted({task.get("type") for task in open_tasks if task.get("type")})

        return AgentResult(
            agent_name="requirement_analyst",
            decision=f"Requirement analysis complete: found {len(open_tasks)} open tasks",
            status="success",
            reasoning="Analyzed workflow requirements; open tasks identified",
            details={
                "tasks_analyzed": len(tasks),
                "open_tasks": len(open_tasks),
                "task_types": task_types,
                "workflow_id": workflow_id,
            },
        )


class InventoryAnalystAgent:
    """Inspect inventory and report shortages relative to the required session setup."""

    def execute(self, repository: Any, workflow_id: str, context: dict[str, Any] | None = None) -> AgentResult:
        workflow = repository.get("workflows", workflow_id)
        if workflow is None:
            return AgentResult(
                agent_name="inventory_analyst",
                decision="Workflow not found",
                status="error",
                error_message=f"Workflow {workflow_id} not found",
            )

        inventory_items = list(repository.list("inventory"))
        shortages = [
            item for item in inventory_items if int(item.get("available", 0)) < int(item.get("required", 0))
        ]
        short_items = [
            item.get("name") or item.get("item_id") or item.get("id")
            for item in shortages
            if item.get("name") or item.get("item_id") or item.get("id")
        ]

        return AgentResult(
            agent_name="inventory_analyst",
            decision=f"Inventory analysis complete: {len(shortages)} shortages detected",
            status="success",
            reasoning="Analyzed inventory; shortages identified if any",
            details={
                "total_items": len(inventory_items),
                "shortages_count": len(shortages),
                "short_items": short_items,
                "workflow_id": workflow_id,
            },
        )


class BatchPlannerAgent:
    """Create a deterministic batch plan from session capacity and scheduling constraints."""

    def execute(self, repository: Any, workflow_id: str, context: dict[str, Any] | None = None) -> AgentResult:
        workflow = repository.get("workflows", workflow_id)
        if workflow is None:
            return AgentResult(
                agent_name="batch_planner",
                decision="Workflow not found",
                status="error",
                error_message=f"Workflow {workflow_id} not found",
            )

        session_id = workflow.get("session_id")
        session = repository.get("sessions", session_id) if session_id else None
        if session is None:
            return AgentResult(
                agent_name="batch_planner",
                decision="No session found",
                status="error",
                error_message=f"Session {session_id} not found",
            )

        student_count = int(session.get("student_count", 0))
        required_stations = int(session.get("required_stations", 0))
        batch_plan = calculate_batch_plan(student_count, required_stations, 60)

        return AgentResult(
            agent_name="batch_planner",
            decision=f"Batch planning complete: {len(batch_plan.batches)} batches planned",
            status="success",
            reasoning="Planned execution batches for the session",
            details={
                "student_count": student_count,
                "required_stations": required_stations,
                "batch_count": len(batch_plan.batches),
                "total_duration_minutes": batch_plan.total_duration_minutes,
                "workflow_id": workflow_id,
            },
        )


class TaskExecutorAgent:
    """Create and update operational tasks using the repository-backed task abstraction."""

    def execute(self, repository: Any, workflow_id: str, context: dict[str, Any] | None = None) -> AgentResult:
        workflow = repository.get("workflows", workflow_id)
        if workflow is None:
            return AgentResult(
                agent_name="task_executor",
                decision="Workflow not found",
                status="error",
                error_message=f"Workflow {workflow_id} not found",
            )

        tasks = [task for task in repository.list("tasks") if task.get("workflow_id") == workflow_id]
        open_tasks = [task for task in tasks if str(task.get("status", "")).lower() == TaskStatus.OPEN.value]
        created_task_ids: list[str] = []

        if not open_tasks:
            prep_task = OperationalTask(
                workflow_id=workflow_id,
                type=TaskType.PREPARATION,
                title="Prepare session resources",
                assignee_id="system",
                status=TaskStatus.ASSIGNED,
                idempotency_key=f"preparation:{workflow_id}:task_executor",
            )
            created_task = create_operational_task(repository, prep_task)
            created_task_ids.append(created_task.task_id)
            ready_task_ids = [created_task.task_id]
        else:
            for task in open_tasks:
                task["status"] = TaskStatus.ASSIGNED.value
                repository.set("tasks", task["task_id"], task)
            ready_task_ids = [task.get("task_id") for task in open_tasks if task.get("task_id")]

        return AgentResult(
            agent_name="task_executor",
            decision=f"Execution readiness confirmed for {len(ready_task_ids)} tasks",
            status="success",
            reasoning="Tasks are ready for execution",
            created_task_ids=created_task_ids,
            details={
                "ready_tasks": len(ready_task_ids),
                "task_ids": ready_task_ids,
                "workflow_id": workflow_id,
            },
        )


__all__ = [
    "RequirementAnalystAgent",
    "InventoryAnalystAgent",
    "BatchPlannerAgent",
    "TaskExecutorAgent",
]
