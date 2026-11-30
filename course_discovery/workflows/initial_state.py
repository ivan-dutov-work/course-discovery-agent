from __future__ import annotations

from course_discovery.domain.models import ResearchRunMetrics
from course_discovery.domain.state import AgentState
from course_discovery.guardrails import redact_pii


def initial_state(query: str, user_id: str) -> AgentState:
    return {
        "user_query": redact_pii(query) or "",
        "user_id": user_id,
        "search_filters": None,
        "valid_courses": [],
        "digest": None,
        "metrics": ResearchRunMetrics(),
        "manager_feedback": None,
        "feedback_history": [],
        "rewrite_instructions": None,
        "routing_decision": None,
        "publish_status": None,
        "discard_reason": None,
        "memory_update": None,
    }
