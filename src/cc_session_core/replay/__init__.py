"""Replay a transcript as the conversation its model last saw.

``load_replay`` and ``replay_lines`` detect the provider from the transcript itself, as
``Session.load`` does. A line that fails validation is kept as the provider's unknown
carrier, so a record this package cannot type still links its neighbours together.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from pydantic import ValidationError

from ..codex.models import CODEX_RECORD_ADAPTER, CodexRecord, RolloutBase, UnknownCodexRecord
from ..models import RECORD_ADAPTER, Record, UnknownRecord
from ..transcript import TRANSCRIPT_RECORD_ADAPTER, UnknownTranscriptRecord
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


def _provider(lines: list[str]) -> Provider:
    """Codex if the first record either provider recognizes is a rollout line, else Claude."""
    for line in lines:
        try:
            record = TRANSCRIPT_RECORD_ADAPTER.validate_json(line)
        except ValidationError:
            continue
        if not isinstance(record, UnknownTranscriptRecord):
            return "codex" if isinstance(record, RolloutBase) else "claude"
    return "claude"


def replay_lines(raw: Iterable[str]) -> Replay:
    """Replay transcript text already in hand, such as lines kept by another tool."""
    lines = [line for text in raw if (line := text.strip())]
    unreadable = 0
    if _provider(lines) == "codex":
        rollout: list[CodexRecord] = []
        for line in lines:
            try:
                rollout.append(CODEX_RECORD_ADAPTER.validate_json(line))
            except ValidationError:
                try:
                    rollout.append(UnknownCodexRecord.model_validate_json(line))
                except ValidationError:
                    unreadable += 1
        return replay_codex(rollout, unreadable=unreadable)
    records: list[Record] = []
    for line in lines:
        try:
            records.append(RECORD_ADAPTER.validate_json(line))
        except ValidationError:
            try:
                records.append(UnknownRecord.model_validate_json(line))
            except ValidationError:
                unreadable += 1
    return replay_claude(records, unreadable=unreadable)


def load_replay(path: str | Path) -> Replay:
    """Replay one Claude Code or Codex ``.jsonl`` transcript."""
    with Path(path).open(encoding="utf-8", errors="replace") as handle:
        return replay_lines(handle)
