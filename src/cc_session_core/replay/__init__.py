"""Replay a transcript as the conversation its model last saw.

``load_replay`` and ``replay_lines`` detect the provider from the transcript itself, as
``Session.load`` does. A line that fails validation is kept as the provider's unknown
carrier, so a record this package cannot type still links its neighbours together.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from contextlib import suppress
from pathlib import Path

from pydantic import ValidationError

from ..codex.models import CodexRecord, RolloutBase
from ..models import Record, UnknownRecord
from ..parsing.parse import ParseFailure, transcript_lines
from ..transcript import TranscriptRecord, UnknownTranscriptRecord
from .claude import replay_claude, select_conversation
from .codex import replay_codex
from .models import (
    ContextPart,
    PromptPart,
    Provider,
    Replay,
    ReplayMessage,
    ReplayRequest,
    ReplayResponse,
    RequestPart,
    ResponsePart,
    SummaryPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
)

__all__ = [
    "ContextPart",
    "PromptPart",
    "Provider",
    "Replay",
    "ReplayMessage",
    "ReplayRequest",
    "ReplayResponse",
    "RequestPart",
    "ResponsePart",
    "SummaryPart",
    "TextPart",
    "ThinkingPart",
    "ToolCallPart",
    "ToolResultPart",
    "load_replay",
    "replay_claude",
    "replay_codex",
    "replay_lines",
    "select_conversation",
]


def provider_of(item: TranscriptRecord | ParseFailure) -> Provider | None:
    """Identify a recognized transcript record without guessing on a malformed line."""
    if isinstance(item, (ParseFailure, UnknownTranscriptRecord)):
        return None
    return "codex" if isinstance(item, RolloutBase) else "claude"


def replay_parsed(items: Sequence[TranscriptRecord | ParseFailure], provider: Provider) -> Replay:
    """Reconstruct history from the same records used to build the session views."""
    if provider == "codex":
        rollout: list[CodexRecord] = [item for item in items if isinstance(item, RolloutBase)]
        return replay_codex(rollout, unreadable=len(items) - len(rollout))
    records: list[Record] = []
    for item in items:
        if isinstance(item, ParseFailure):
            with suppress(ValidationError):
                records.append(UnknownRecord.model_validate_json(item.raw))
        elif not isinstance(item, RolloutBase):
            records.append(item)
    return replay_claude(records, unreadable=len(items) - len(records))


def replay_lines(raw: Iterable[str]) -> Replay:
    """Replay transcript text already in hand, such as lines kept by another tool."""
    items = list(transcript_lines(raw, "<transcript>"))
    for item in items:
        if provider := provider_of(item):
            return replay_parsed(items, provider)
    return replay_parsed(items, "claude")


def load_replay(path: str | Path) -> Replay:
    """Replay one Claude Code or Codex ``.jsonl`` transcript."""
    with Path(path).open(encoding="utf-8", errors="replace") as handle:
        return replay_lines(handle)
