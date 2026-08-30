"""Base protocols and models for ADK specialist agents in the coordinator workflow."""

from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class AgentResult(BaseModel):
    """Structured result returned by a specialist agent or coordinator decision"""
    agent_name: str
    decision: str
    status: str  # "success", "pending", "blocked", "error"
    created_task_ids: list[str] = Field(default_factory=list)
    updated_workflow_status: str | None = None
    reasoning: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now())


class CoordinatorDecision(BaseModel):
    """Decision made by the coordinator agent"""
    workflow_id: str
    decision: str
    chosen_specialist: str
    reasoning: str
    previous_status: str
    next_status: str | None = None
    audit_event_id: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now())


@runtime_checkable
class SpecialistAgent(Protocol):
    """Protocol for specialist agents that the coordinator can delegate to"""

    def execute(self, repository: Any, workflow_id: str, context: dict[str, Any] | None = None) -> AgentResult:
        """
        Execute the specialist's analysis or action.

        Args:
            repository: The data repository (not accessed directly by coordinator)
            workflow_id: The workflow being analyzed
            context: Optional context from coordinator (e.g., evidence, decisions so far)

        Returns:
            AgentResult with decision, status, and any created tasks
        """
        ...
