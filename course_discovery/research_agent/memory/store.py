from __future__ import annotations

from course_discovery.domain.models import MemoryPatch, UserMemory
from course_discovery.research_agent.memory import repository


class PostgresUserMemoryStore:
    def load(self, user_id: str | None) -> UserMemory:
        return repository.load_user_memory(user_id)

    def exists(self, run_id: str) -> bool:
        return repository.memory_update_exists(run_id)

    def save(
        self, user_id: str | None, patch: MemoryPatch, *, run_id: str | None = None
    ) -> UserMemory | None:
        return repository.save_user_memory(user_id, patch, run_id=run_id)
