from __future__ import annotations

from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any, Literal

from pydantic import BaseModel, Field

WorkflowKind = Literal[
    "transaction_amount",
    "transaction_date",
    "transaction_description",
    "transaction_duplicate",
    "recurring_rule_confirm",
    "affordability_amount",
    "what_if_amount",
    "budget_amount",
    "goal_target",
    "goal_name_choice",
    "goal_contribution_amount",
    "goal_name",
    "goal_name_confirmation",
    "delete_confirmation",
]

PENDING_WORKFLOW_TTL = timedelta(minutes=20)

_CANCEL_PHRASES = frozenset({"cancel", "never mind", "nevermind", "start over"})


class PendingWorkflow(BaseModel):
    kind: WorkflowKind
    original_message: str
    month: str | None = None
    slots: dict[str, Any] = Field(default_factory=dict)
    missing_fields: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class PendingWorkflowStore:
    """Thread-safe in-memory store for short-lived conversational workflows."""

    def __init__(self, ttl: timedelta = PENDING_WORKFLOW_TTL) -> None:
        self._ttl = ttl
        self._lock = Lock()
        self._workflows: dict[str, PendingWorkflow] = {}

    def _purge_expired_locked(self, now: datetime) -> None:
        expired_ids = [
            key
            for key, workflow in self._workflows.items()
            if now - workflow.created_at > self._ttl
        ]
        for key in expired_ids:
            self._workflows.pop(key, None)

    def save(self, conversation_id: str, workflow: PendingWorkflow) -> None:
        with self._lock:
            self._purge_expired_locked(datetime.now(timezone.utc))
            self._workflows[conversation_id] = workflow

    def get(
        self,
        conversation_id: str,
        *,
        now: datetime | None = None,
    ) -> PendingWorkflow | None:
        current_time = now or datetime.now(timezone.utc)
        with self._lock:
            self._purge_expired_locked(current_time)
            return self._workflows.get(conversation_id)

    def pop(
        self,
        conversation_id: str,
        *,
        now: datetime | None = None,
    ) -> PendingWorkflow | None:
        current_time = now or datetime.now(timezone.utc)
        with self._lock:
            self._purge_expired_locked(current_time)
            return self._workflows.pop(conversation_id, None)

    def clear(self, conversation_id: str) -> bool:
        with self._lock:
            return self._workflows.pop(conversation_id, None) is not None

    def clear_all(self) -> None:
        with self._lock:
            self._workflows.clear()


def is_cancel_message(text: str) -> bool:
    """Return True when the user cancels or restarts an active workflow."""
    if not isinstance(text, str):
        return False
    normalized = text.strip().rstrip(".!").strip().lower()
    return normalized in _CANCEL_PHRASES
