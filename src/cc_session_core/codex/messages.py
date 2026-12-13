"""Identify Codex messages recorded both as UI events and model response items."""

from collections.abc import Sequence

from ..transcript import TranscriptRecord
from .models import (
    AgentMessageEvent,
    CompactedRecord,
    EventMessageRecord,
    InputTextContent,
    MessageResponseItem,
    OutputTextContent,
    ResponseItemRecord,
    ThreadRolledBackEvent,
    TurnStartedEvent,
    UserMessageEvent,
)


def message_text(item: MessageResponseItem) -> str:
    """Collect the text blocks of one model message in order."""
    return "\n".join(
        block.text
        for block in item.content
        if isinstance(block, (InputTextContent, OutputTextContent))
    )


def mirrored_events(records: Sequence[TranscriptRecord]) -> set[int]:
    """Pair neighboring copies once, in either order, without crossing turn boundaries."""
    mirrored: set[int] = set()
    previous: tuple[str, str, bool, int] | None = None
    for index, record in enumerate(records):
        if isinstance(record, CompactedRecord) or (
            isinstance(record, EventMessageRecord)
            and isinstance(record.payload, (TurnStartedEvent, ThreadRolledBackEvent))
        ):
            previous = None
            continue
        if isinstance(record, ResponseItemRecord) and isinstance(
            record.payload, MessageResponseItem
        ):
            role, text = record.payload.role, message_text(record.payload)
        elif isinstance(record, EventMessageRecord) and isinstance(
            record.payload, (UserMessageEvent, AgentMessageEvent)
        ):
            role = "user" if isinstance(record.payload, UserMessageEvent) else "assistant"
            text = record.payload.message
        else:
            continue
        event = isinstance(record, EventMessageRecord)
        if previous and previous[:3] == (role, text, not event):
            mirrored.add(index if event else previous[3])
            previous = None
        else:
            previous = role, text, event, index
    return mirrored
