"""Minimal Google ADK bootstrap boundary for the next roadmap milestone.

This runtime boundary intentionally keeps the existing deterministic workflow
layer intact. It exposes a thin ADK-aware adapter without introducing Gemini
model calls, document extraction, or any other Phase 6 functionality.
"""

from __future__ import annotations

from typing import Any


class AdkRuntimeBoundary:
    """Thin ADK bootstrap wrapper around the existing deterministic coordinator."""

    def __init__(self, repository: Any, workflow_id: str):
        self.repository = repository
        self.workflow_id = workflow_id

    @staticmethod
    def is_available() -> bool:
        """Return True when the Google ADK runtime is installed in the environment."""
        try:
            import google.adk  # noqa: F401
        except Exception:
            return False
        return True

    def execute(self) -> dict[str, Any]:
        """Execute the existing deterministic workflow through the ADK boundary."""
        from app.agents import CoordinatorAgent

        coordinator = CoordinatorAgent(self.repository)
        decision = coordinator.execute_next_step(self.workflow_id)

        return {
            "workflow_id": self.workflow_id,
            "chosen_specialist": decision.chosen_specialist,
            "previous_status": decision.previous_status,
            "next_status": decision.next_status,
            "decision": decision.decision,
            "reasoning": decision.reasoning,
            "audit_event_id": decision.audit_event_id,
        }


def create_adk_runtime(repository: Any, workflow_id: str) -> AdkRuntimeBoundary:
    """Factory for the minimal ADK runtime boundary used by the roadmap milestone."""
    return AdkRuntimeBoundary(repository, workflow_id)


__all__ = ["AdkRuntimeBoundary", "create_adk_runtime"]
