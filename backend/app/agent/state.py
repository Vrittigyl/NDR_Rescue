from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ConversationState(str, Enum):
    OPENED = "opened"
    COLLECTING = "collecting"
    CONFIRMING = "confirming"
    WRITTEN = "written"
    CLOSED = "closed"
    OPTED_OUT = "opted_out"
    REFUSED = "refused"
    HUMAN = "human"


AgentState = ConversationState


@dataclass
class ConversationContext:
    state: ConversationState = ConversationState.OPENED
    language: str = "en"
    failure_reason: str = "unreachable"
    ambiguous_count: int = 0
    pending_action: str | None = None
    pending: dict[str, Any] = field(default_factory=dict)
    awb: str | None = None

    def open(self, failure_reason: str = "unreachable", language: str = "en") -> None:
        self.state = ConversationState.OPENED
        self.failure_reason = failure_reason
        self.language = language
        self.ambiguous_count = 0
        self.pending_action = None
        self.pending.clear()

    def close(self) -> None:
        self.state = ConversationState.CLOSED
