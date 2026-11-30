from __future__ import annotations

from typing import Protocol

from course_discovery.domain.models import MemoryPatch, UserMemory


class UserMemoryStore(Protocol):
    def load(self, user_id: str | None) -> UserMemory: ...

    def exists(self, run_id: str) -> bool: ...

    def save(
        self, user_id: str | None, patch: MemoryPatch, *, run_id: str | None = None
    ) -> UserMemory | None: ...
