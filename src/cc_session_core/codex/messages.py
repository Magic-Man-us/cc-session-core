"""Identify Codex messages recorded both as UI events and model response items."""

from collections.abc import Iterable, Sequence

from ..parsing.parse import ParseFailure
from ..transcript import TranscriptRecord
from .models import (
    AgentMessageEvent,
    CodexContent,
    CompactedRecord,
    EventMessageRecord,
    InputTextContent,
    MessageResponseItem,
    OutputTextContent,
    ResponseItemRecord,
    SessionMetaRecord,
    ThreadRolledBackEvent,
    TurnStartedEvent,
    UnknownContent,
    UserMessageEvent,
)

SUMMARY_PREFIX = "Another language model started to solve this problem"
"""How the summary of a compaction Codex ran itself starts."""

CONTEXT_PREFIXES = (
    "<environment_context>",
    "<user_instructions>",
    "<recommended_plugins>",
    "# AGENTS.md instructions",
    "<skill>",
    "<user_shell_command>",
    "<turn_aborted>",
    "<subagent_notification>",
    "<goal_context>",
    "<codex_internal_context",
    "<external_",
    "<agent_message_board_notification>",
    "<image_resize_notice>",
    "<user_verification_notice>",
    SUMMARY_PREFIX,
)
"""How user messages Codex adds itself start, for versions that do not tag their content."""


def block_text(block: CodexContent) -> str:
    """Return the readable text of one content block."""
    if isinstance(block, (InputTextContent, OutputTextContent)):
        return block.text
    if isinstance(block, UnknownContent):
        value = (block.model_extra or {}).get("text")
        return value if isinstance(value, str) else ""
    return ""


def block_kind(item: MessageResponseItem, index: int) -> str:
    """Codex's own tag for one block of a message, where it gave one."""
    metadata = item.internal_chat_message_metadata_passthrough
    kinds = (metadata.content_item_kinds if metadata is not None else None) or []
    kind = kinds[index] if index < len(kinds) else ""
    return kind if isinstance(kind, str) else ""


def is_typed(text: str, kind: str) -> bool:
    """Whether user text was typed, rather than context Codex added itself."""
    if kind and kind != "unknown":
        return kind.startswith("user.")
    return not text.lstrip().startswith(CONTEXT_PREFIXES)


def rollout_id(records: Iterable[TranscriptRecord | ParseFailure]) -> str | None:
    """Read the first populated Codex session ID, even after a delayed header."""
    for record in records:
        if isinstance(record, SessionMetaRecord) and (
            key := record.payload.session_id or record.payload.id
        ):
            return key
    return None


def message_text(item: MessageResponseItem, *, typed_only: bool = False) -> str:
    """Collect text in order, optionally excluding injected context."""
    return "\n".join(
        text
        for i, block in enumerate(item.content)
        if (text := block_text(block)) and (not typed_only or is_typed(text, block_kind(item, i)))
    )


def mirrored_events(records: Sequence[TranscriptRecord]) -> set[int]:
    """Pair neighboring copies once, in either order, without crossing turn boundaries."""
    mirrored: set[int] = set()
    previous: tuple[str, set[str], bool, int] | None = None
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
            role = record.payload.role
            if role not in ("user", "assistant"):
                continue
            texts = {message_text(record.payload)}
            if role == "user":
                typed = message_text(record.payload, typed_only=True)
                if not typed:
                    continue
                texts.add(typed)
        elif isinstance(record, EventMessageRecord) and isinstance(
            record.payload, (UserMessageEvent, AgentMessageEvent)
        ):
            role = "user" if isinstance(record.payload, UserMessageEvent) else "assistant"
            texts = {record.payload.message}
        else:
            continue
        event = isinstance(record, EventMessageRecord)
        if previous:
            last_role, last_texts, last_event, last_index = previous
            if last_role == role and last_event != event and texts & last_texts:
                mirrored.add(index if event else last_index)
                previous = None
                continue
        previous = role, texts, event, index
    return mirrored
