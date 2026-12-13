"""Group replay parts in transcript order into alternating requests and responses."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .models import (
    ReplayMessage,
    ReplayRequest,
    ReplayResponse,
    RequestPart,
    ResponsePart,
    ToolCallPart,
)


@dataclass
class RequestTurn:
    at: datetime | None
    parts: list[RequestPart] = field(default_factory=lambda: list[RequestPart]())


@dataclass
class ResponseTurn:
    at: datetime | None
    model: str | None
    response_id: str | None
    parts: list[ResponsePart] = field(default_factory=lambda: list[ResponsePart]())


class Turns:
    """Accumulate parts. Consecutive parts of one side join the turn in progress."""

    def __init__(self) -> None:
        self.turns: list[RequestTurn | ResponseTurn] = []
        self.calls: dict[str, str] = {}

    def request(self, part: RequestPart, at: datetime | None) -> None:
        last = self.turns[-1] if self.turns else None
        if not isinstance(last, RequestTurn):
            last = RequestTurn(at=at)
            self.turns.append(last)
        last.parts.append(part)

    def respond(
        self,
        part: ResponsePart,
        at: datetime | None,
        *,
        model: str | None,
        response_id: str | None = None,
    ) -> None:
        """Join the reply in progress unless ``response_id`` says this is another one."""
        last = self.turns[-1] if self.turns else None
        if (
            not isinstance(last, ResponseTurn)
            or response_id is not None
            and last.response_id not in (None, response_id)
        ):
            last = ResponseTurn(at=at, model=model, response_id=response_id)
            self.turns.append(last)
        last.response_id = last.response_id or response_id
        last.parts.append(part)
        if isinstance(part, ToolCallPart):
            self.calls[part.call_id] = part.name

    def reset(self) -> None:
        """Forget everything so far, as a readable compaction replaces the history."""
        self.turns.clear()
        self.calls.clear()

    def messages(self) -> tuple[ReplayMessage, ...]:
        """The turns as messages, without any leading reply: history starts with a request."""
        turns = self.turns
        while turns and isinstance(turns[0], ResponseTurn):
            turns = turns[1:]
        return tuple(
            ReplayRequest(at=turn.at, parts=tuple(turn.parts))
            if isinstance(turn, RequestTurn)
            else ReplayResponse(
                at=turn.at, model=turn.model, response_id=turn.response_id, parts=tuple(turn.parts)
            )
            for turn in turns
        )
