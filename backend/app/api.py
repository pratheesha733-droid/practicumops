import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.agents import execute_agent_workflow
from app.core.settings import get_settings
from app.models import OperationalTask, TaskStatus, TaskType, Workflow, WorkflowEvent, WorkflowStatus
from app.orchestration import execute_workflow_orchestration
from app.repositories.memory import InMemoryRepository
from app.tools.deterministic import (
    create_operational_task,
    enforce_permitted_action,
    evaluate_workflow_readiness,
    record_agent_event,
    update_workflow_status,
)

logger = logging.getLogger("practicumops")


class WorkflowCreateRequest(BaseModel):
    session_id: str
    current_step: str | None = None
    status: WorkflowStatus | None = None


class WorkflowStatusUpdateRequest(BaseModel):
    status: WorkflowStatus


class TaskCreateRequest(BaseModel):
    type: TaskType
    title: str
    assignee_id: str | None = None
    priority: str = "normal"
    deadline: datetime | None = None
    evidence: list[str] = Field(default_factory=list)
    idempotency_key: str


class TaskStatusUpdateRequest(BaseModel):
    status: TaskStatus


class ApprovalSensitiveActionRequest(BaseModel):
    action_id: str
    action_name: str
    reason: str = "Approval required for sensitive action"
    requested_by: str
    idempotency_key: str | None = None


def create_app() -> FastAPI:
    settings = get_settings()
    repository = InMemoryRepository()

    def get_workflow_or_404(workflow_id: str) -> dict:
        workflow = repository.get("workflows", workflow_id)
        if workflow is None:
            raise HTTPException(status_code=404, detail="Workflow not found")
        return workflow

    def get_task_or_404(workflow_id: str, task_id: str) -> dict:
        task = repository.get("tasks", task_id)
        if task is None or task.get("workflow_id") != workflow_id:
            raise HTTPException(status_code=404, detail="Task not found")
        return task

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        logging.basicConfig(level=logging.INFO)
        yield

    application = FastAPI(title=settings.app_name, lifespan=lifespan)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.frontend_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Content-Type", "X-Request-ID"],
    )

    @application.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID", str(uuid4()))
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    @application.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):
        request_id = request.headers.get("X-Request-ID", "unknown")
        logger.exception("Unhandled request error", extra={"request_id": request_id})
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "request_id": request_id},
        )

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/readiness")
    async def readiness() -> dict[str, str]:
        return {"status": "ready", "environment": settings.environment}

    @application.post("/workflows")
    async def create_workflow(payload: WorkflowCreateRequest) -> dict:
        now = datetime.now(timezone.utc)
        workflow_id = str(uuid4())
        workflow = Workflow(
            workflow_id=workflow_id,
            session_id=payload.session_id,
            status=payload.status or WorkflowStatus.CREATED,
            current_step=payload.current_step,
            created_at=now,
            updated_at=now,
        )
        repository.set("workflows", workflow_id, workflow.model_dump(mode="json"))
        record_agent_event(
            repository,
            WorkflowEvent(
                workflow_id=workflow_id,
                event_type="workflow_created",
                summary=f"Workflow {workflow_id} created for session {payload.session_id}",
                actor="system",
                created_at=now,
            ),
        )
        return workflow.model_dump(mode="json")

    @application.get("/workflows/{workflow_id}")
    async def get_workflow(workflow_id: str) -> dict:
        workflow = get_workflow_or_404(workflow_id)
        return workflow

    @application.post("/workflows/{workflow_id}/orchestrate")
    async def orchestrate_workflow(workflow_id: str) -> dict:
        get_workflow_or_404(workflow_id)
        try:
            workflow = execute_workflow_orchestration(repository, workflow_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return workflow

    @application.post("/workflows/{workflow_id}/agent")
    async def execute_agent(workflow_id: str) -> dict:
        get_workflow_or_404(workflow_id)
        try:
            workflow = execute_agent_workflow(repository, workflow_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return workflow

    @application.patch("/workflows/{workflow_id}/status")
    async def update_workflow_status_endpoint(workflow_id: str, payload: WorkflowStatusUpdateRequest) -> dict:
        get_workflow_or_404(workflow_id)
        try:
            workflow = update_workflow_status(repository, workflow_id, payload.status)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        record_agent_event(
            repository,
            WorkflowEvent(
                workflow_id=workflow_id,
                event_type="workflow_status_updated",
                summary=f"Workflow status updated to {payload.status.value}",
                actor="system",
                created_at=datetime.now(timezone.utc),
            ),
        )
        return workflow

    @application.post("/workflows/{workflow_id}/tasks")
    async def create_task(workflow_id: str, payload: TaskCreateRequest) -> dict:
        get_workflow_or_404(workflow_id)
        task = OperationalTask(
            workflow_id=workflow_id,
            type=payload.type,
            title=payload.title,
            assignee_id=payload.assignee_id,
            priority=payload.priority,
            status=TaskStatus.OPEN,
            deadline=payload.deadline,
            evidence=payload.evidence,
            idempotency_key=payload.idempotency_key,
        )
        created_task = create_operational_task(repository, task)
        return created_task.model_dump(mode="json")

    @application.get("/workflows/{workflow_id}/tasks")
    async def list_tasks(workflow_id: str) -> list[dict]:
        get_workflow_or_404(workflow_id)
        return [task for task in repository.list("tasks") if task.get("workflow_id") == workflow_id]

    @application.patch("/workflows/{workflow_id}/tasks/{task_id}/status")
    async def update_task_status(workflow_id: str, task_id: str, payload: TaskStatusUpdateRequest) -> dict:
        task = get_task_or_404(workflow_id, task_id)
        task["status"] = payload.status.value
        repository.set("tasks", task_id, task)

        if payload.status == TaskStatus.COMPLETED:
            record_agent_event(
                repository,
                WorkflowEvent(
                    workflow_id=workflow_id,
                    event_type="task_completed",
                    summary=f"Task {task_id} completed",
                    actor="system",
                    created_at=datetime.now(timezone.utc),
                ),
            )

        return task

    @application.get("/workflows/{workflow_id}/events")
    async def list_workflow_events(workflow_id: str) -> list[dict]:
        get_workflow_or_404(workflow_id)
        events = [event for event in repository.list("workflow_events") if event.get("workflow_id") == workflow_id]
        return sorted(events, key=lambda event: event.get("created_at", ""), reverse=True)

    @application.get("/workflows/{workflow_id}/ready")
    async def workflow_ready(workflow_id: str) -> dict[str, bool]:
        get_workflow_or_404(workflow_id)
        return {"ready": evaluate_workflow_readiness(repository, workflow_id)}

    @application.post("/workflows/{workflow_id}/actions/approve")
    async def execute_approval_sensitive_action(
        workflow_id: str, payload: ApprovalSensitiveActionRequest
    ) -> dict:
        get_workflow_or_404(workflow_id)
        try:
            result = enforce_permitted_action(
                repository,
                workflow_id=workflow_id,
                action_id=payload.action_id,
                action_name=payload.action_name,
                requested_by=payload.requested_by,
                reason=payload.reason,
                idempotency_key=payload.idempotency_key,
            )
            return result.model_dump(mode="json")
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.get("/workflows/{workflow_id}/audit-events")
    async def list_audit_events(workflow_id: str) -> list[dict]:
        get_workflow_or_404(workflow_id)
        events = [event for event in repository.list("audit_events") if event.get("workflow_id") == workflow_id]
        return sorted(events, key=lambda event: event.get("created_at", ""), reverse=True)

    return application
