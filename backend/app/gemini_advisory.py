"""Minimal Gemini advisory integration for the deterministic workflow.

The Gemini layer is intentionally advisory only. It may read workflow context to
produce reasoning or recommendations, but it cannot mutate repository state or
bypass the existing deterministic approval gates.
"""

from __future__ import annotations

import json
import os
from typing import Any


class GeminiAdvisoryAgent:
    """Read-only advisory layer that wraps the existing deterministic workflow."""

    def __init__(self, repository: Any, workflow_id: str, model: str | None = None):
        self.repository = repository
        self.workflow_id = workflow_id
        self.model_name = model or "gemini-3.5-flash"

    def _collect_context(self) -> dict[str, Any]:
        workflow = self.repository.get("workflows", self.workflow_id)
        tasks = [task for task in self.repository.list("tasks") if task.get("workflow_id") == self.workflow_id]
        inventory = list(self.repository.list("inventory"))

        return {
            "workflow_id": self.workflow_id,
            "workflow_status": workflow.get("status") if workflow else None,
            "task_count": len(tasks),
            "task_types": sorted({task.get("type") for task in tasks if task.get("type")}),
            "tasks": [
                {
                    "task_id": task.get("task_id"),
                    "type": task.get("type"),
                    "status": task.get("status"),
                }
                for task in tasks
            ],
            "inventory_count": len(inventory),
            "inventory_shortages": [
                {
                    "name": item.get("name") or item.get("item_id") or item.get("id"),
                    "available": item.get("available"),
                    "required": item.get("required"),
                }
                for item in inventory
                if int(item.get("available", 0)) < int(item.get("required", 0))
            ],
        }

    def _fallback_advice(self) -> dict[str, Any]:
        context = self._collect_context()
        workflow = self.repository.get("workflows", self.workflow_id)
        status = workflow.get("status") if workflow else "unknown"

        recommendation = (
            "Use the existing deterministic coordinator and approval gates. "
            "The advisory layer should only suggest reasoning, not mutate workflow state."
        )
        return {
            "workflow_id": self.workflow_id,
            "status": "fallback",
            "recommendation": recommendation,
            "reasoning": (
                f"Workflow {self.workflow_id} is currently in status {status}. "
                f"Task count: {context['task_count']}; shortages: {len(context['inventory_shortages'])}. "
                "No mutation is proposed from the advisory layer."
            ),
            "model": self.model_name,
            "readonly": True,
            "direct_firestore_access": False,
            "guardrails": [
                "No direct repository mutations",
                "No direct Firestore access",
                "Approval gates remain authoritative",
            ],
        }

    def _build_prompt(self, context: dict[str, Any]) -> str:
        return (
            "You are a safety-aware advisory layer for PracticumOps. "
            "You may provide reasoning only. You must never mutate workflow state, write to Firestore, "
            "or bypass approval gates. Use the deterministic coordinator and mutation tools as the source of truth. "
            f"Context: {json.dumps(context, sort_keys=True)}"
        )

    def _call_model(self, context: dict[str, Any]) -> dict[str, Any]:
        api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
        if not api_key:
            return self._fallback_advice()

        try:
            from google import genai

            client = genai.Client(api_key=api_key)
            response = client.models.generate_content(
                model=self.model_name,
                contents=self._build_prompt(context),
            )
            text = getattr(response, "text", None) or str(response)
            payload = {
                "workflow_id": self.workflow_id,
                "status": "ready",
                "recommendation": text.strip()[:400] if text else "Review workflow with deterministic coordinator.",
                "reasoning": "Gemini advisory response generated from workflow context.",
                "model": self.model_name,
                "readonly": True,
                "direct_firestore_access": False,
                "guardrails": [
                    "No direct repository mutations",
                    "No direct Firestore access",
                    "Approval gates remain authoritative",
                ],
            }
            return payload
        except Exception:
            return self._fallback_advice()

    def advice(self) -> dict[str, Any]:
        """Return a read-only advisory recommendation based on current workflow state."""
        context = self._collect_context()
        try:
            return self._call_model(context)
        except Exception:
            return self._fallback_advice()


__all__ = ["GeminiAdvisoryAgent"]
