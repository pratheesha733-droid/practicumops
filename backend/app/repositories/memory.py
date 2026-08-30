from collections.abc import Iterable
from typing import Any

from app.repositories import Repository


class InMemoryRepository(Repository):
    def __init__(self) -> None:
        self._collections: dict[str, dict[str, dict[str, Any]]] = {}
        self._idempotency: dict[str, str] = {}

    def get(self, collection: str, document_id: str) -> dict[str, Any] | None:
        return self._collections.get(collection, {}).get(document_id)

    def set(self, collection: str, document_id: str, value: dict[str, Any]) -> None:
        self._collections.setdefault(collection, {})[document_id] = value

    def list(self, collection: str) -> Iterable[dict[str, Any]]:
        return self._collections.get(collection, {}).values()

    def find_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        document_id = self._idempotency.get(key)
        return self.get("tasks", document_id) if document_id else None

    def remember_idempotency_key(self, key: str, document_id: str) -> None:
        self._idempotency[key] = document_id
