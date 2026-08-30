from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class Repository(Protocol):
    def get(self, collection: str, document_id: str) -> dict[str, Any] | None:
        ...

    def set(self, collection: str, document_id: str, value: dict[str, Any]) -> None:
        ...

    def list(self, collection: str):
        ...

    def find_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        ...

    def remember_idempotency_key(self, key: str, document_id: str) -> None:
        ...


__all__ = ["Repository"]
