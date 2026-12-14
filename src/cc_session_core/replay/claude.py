"""Replay a Claude Code transcript: the conversation its model last saw.

Each record links to its parent by ``parentUuid``. Rewinding starts a new branch from
an earlier record and compaction starts a new chain at its boundary, so the conversation
to continue is the chain behind the last message, not every line in the file. Parallel
tool calls fork that chain: each result hangs off its own call and only the last result
continues it. A compaction boundary also names the latest messages from before it that
Claude Code kept and sent again after the summary.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from pydantic import JsonValue, TypeAdapter, ValidationError

from ..models import (
    AssistantRecord,
    AttachmentRecord,
    CommandOrigin,
    ContentBlock,
    ConvBase,
    DocumentBlock,
    FileAttachment,
    ImageBlock,
    QueuedCommand,
    Record,
    RedactedThinkingBlock,
    SystemRecord,
    TextBlock,
    ThinkingBlock,
    ToolReferenceBlock,
    ToolResultBlock,
    ToolUseBlock,
    UnknownRecord,
    UserRecord,
)
from ._build import Turns
from .handoff import claude_request
from .models import (
    ContextPart,
    PromptPart,
    Replay,
    SummaryPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
)

SYNTHETIC_MODEL = "<synthetic>"
"""The model name on replies Claude Code wrote itself, such as API error notices."""

_EPHEMERAL = frozenset({"total_tokens_reminder", "silent_turn_reminder"})
"""Attachments that only nudged the request they came with."""

_CONVERSATION = (UserRecord, AssistantRecord, AttachmentRecord)
_BLOCKS: TypeAdapter[list[ContentBlock]] = TypeAdapter(list[ContentBlock])


# ---- links ------------------------------------------------------------------ #
def _extra(record: UnknownRecord, key: str) -> str | None:
    """A link kept on a record this package does not model, read from its lossless payload."""
    value = (record.model_extra or {}).get(key)
    return value if isinstance(value, str) else None


def _uuid(record: Record) -> str | None:
    if isinstance(record, ConvBase):
        return record.uuid
    return _extra(record, "uuid") if isinstance(record, UnknownRecord) else None


def _parent(record: Record) -> str | None:
    if isinstance(record, ConvBase):
        return record.parent_uuid
    return _extra(record, "parentUuid") if isinstance(record, UnknownRecord) else None


def _result_ids(record: Record) -> set[str]:
    if not isinstance(record, UserRecord) or isinstance(record.message.content, str):
        return set()
    return {b.tool_use_id for b in record.message.content if isinstance(b, ToolResultBlock)}


# ---- selecting what the model last saw -------------------------------------- #
def _preserved(by_id: dict[str, Record], boundary: Record | None) -> set[str]:
    """Walk a compaction's preserved tail back to its head. Empty unless the head is reached."""
    metadata = boundary.compact_metadata if isinstance(boundary, SystemRecord) else None
    segment = metadata.preserved_segment if metadata is not None else None
    if segment is None or not segment.head_uuid or not segment.tail_uuid:
        return set()
    kept: set[str] = set()
    node = by_id.get(segment.tail_uuid)
    while node is not None:
        uuid = _uuid(node)
        if uuid is None or uuid in kept:
            break
        kept.add(uuid)
        if uuid == segment.head_uuid:
            return kept
        parent = _parent(node)
        node = by_id.get(parent) if parent else None
    return set()


def _chain(records: Sequence[Record]) -> set[str]:
    """The records behind the last main-thread message. A rewind leaves other branches behind."""
    by_id: dict[str, Record] = {}
    for record in records:
        if uuid := _uuid(record):
            by_id[uuid] = record
    node: Record | None = next(
        (
            record
            for record in reversed(records)
            if isinstance(record, _CONVERSATION) and record.uuid and not record.is_sidechain
        ),
        None,
    )
    chain: set[str] = set()
    root: Record | None = None
    while node is not None:
        uuid = _uuid(node)
        if uuid is None:
            break
        root = node
        chain.add(uuid)
        by_id.pop(uuid, None)  # Visiting each record once also ends a cyclic chain.
        parent = _parent(node)
        node = by_id.pop(parent, None) if parent else None
    return chain | _preserved(by_id, root)


def _parallel_results(records: Sequence[Record], chain: set[str]) -> set[str]:
    """Results off the chain that answer its parallel tool calls. The first answer wins."""
    on_chain = [record for record in records if _uuid(record) in chain]
    calls = {
        block.id
        for record in on_chain
        if isinstance(record, AssistantRecord)
        for block in record.message.content
        if isinstance(block, ToolUseBlock)
    }
    answered = {call_id for record in on_chain for call_id in _result_ids(record)}
    kept: set[str] = set()
    for record in records:
        ids = _result_ids(record)
        uuid = _uuid(record)
        if (
            ids
            and uuid
            and uuid not in chain
            and _parent(record) in chain
            and ids <= calls - answered
        ):
            kept.add(uuid)
            answered |= ids
    return kept


def _as_sent(records: list[Record]) -> list[Record]:
    """File order, except around a compaction: its summary, then the messages it preserved."""
    boundary = next(
        (
            index
            for index, record in enumerate(records)
            if isinstance(record, SystemRecord) and record.subtype == "compact_boundary"
        ),
        None,
    )
    if boundary is None:
        return records
    after = range(boundary + 1, len(records))
    marker = records[boundary]
    metadata = marker.compact_metadata if isinstance(marker, SystemRecord) else None
    segment = metadata.preserved_segment if metadata is not None else None
    anchor = segment.anchor_uuid if segment is not None else None
    summary = [i for i in after if anchor and _uuid(records[i]) == anchor]
    if not summary:
        summary = [
            i
            for i in after
            if isinstance(record := records[i], UserRecord) and record.is_compact_summary
        ][:1]
    return [
        *(records[i] for i in summary),
        *records[:boundary],
        *(records[i] for i in after if i not in summary),
    ]


def select_conversation(records: Sequence[Record]) -> list[Record]:
    """The records the model last saw, in the order Claude Code sent them."""
    chain = _chain(records)
    kept = chain | _parallel_results(records, chain)
    return _as_sent([record for record in records if _uuid(record) in kept])


# ---- rendering content ------------------------------------------------------ #
def _source_text(source: JsonValue, kind: str) -> str:
    """Inline text from an image or document source, or a marker for bytes and URLs."""
    if not isinstance(source, dict):
        return ""
    source_type = source.get("type")
    if source_type == "text":
        data = source.get("data")
        return data if isinstance(data, str) else ""
    return f"[{kind} omitted on import]" if source_type in ("base64", "url") else ""


def _render(block: ContentBlock) -> str:
    """The text one block contributes to a prompt or tool result."""
    if isinstance(block, TextBlock):
        return block.text
    if isinstance(block, ToolReferenceBlock):
        return f"Tool loaded: {block.tool_name or ''}"
    if isinstance(block, ImageBlock):
        return _source_text(block.source, "image")
    if isinstance(block, DocumentBlock):
        return _source_text(block.source, "document")
    return ""


def _text(content: str | Sequence[ContentBlock]) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(text for block in content if (text := _render(block)))


def _raw_text(content: str | list[JsonValue]) -> str:
    """Text of content this package keeps as raw JSON: a tool result or a queued prompt."""
    if isinstance(content, str):
        return content
    try:
        return _text(_BLOCKS.validate_python(content))
    except ValidationError:
        return ""


# ---- converting ------------------------------------------------------------- #
def _prompt(turns: Turns, text: str, at: datetime | None) -> None:
    if text.strip():
        turns.request(PromptPart(text=text), at)


def _context(turns: Turns, text: str, at: datetime | None) -> None:
    if text.strip():
        turns.request(ContextPart(text=text), at)


def _user(turns: Turns, record: UserRecord) -> None:
    content, at = record.message.content, record.timestamp
    if record.is_compact_summary:
        if summary := _text(content).strip():
            turns.request(SummaryPart(text=summary), at)
    elif record.is_meta:
        _context(turns, _text(content), at)
    else:
        if not isinstance(content, str):
            for block in content:
                if isinstance(block, ToolResultBlock) and (
                    name := turns.calls.get(block.tool_use_id)
                ):  # A result whose call was compacted away is dropped.
                    result = ToolResultPart(
                        call_id=block.tool_use_id,
                        tool_name=name,
                        text=_raw_text(block.content),
                        failed=bool(block.is_error),
                    )
                    turns.request(result, at)
        _prompt(turns, _text(content), at)


def _assistant(turns: Turns, record: AssistantRecord) -> None:
    message = record.message
    if message.model == SYNTHETIC_MODEL:
        return
    for block in message.content:
        part: TextPart | ThinkingPart | ToolCallPart
        if isinstance(block, TextBlock):
            part = TextPart(text=block.text)
        elif isinstance(block, ThinkingBlock):
            part = ThinkingPart(text=block.thinking, signature=block.signature)
        elif isinstance(block, RedactedThinkingBlock):
            part = ThinkingPart(text="", signature=block.data, redacted=True)
        elif isinstance(block, ToolUseBlock):
            part = ToolCallPart(call_id=block.id, name=block.name, arguments=block.input)
        else:
            continue
        turns.respond(part, record.timestamp, model=message.model, response_id=message.id)


def _attachment(turns: Turns, record: AttachmentRecord) -> None:
    attachment, at = record.attachment, record.timestamp
    rendered = "\n\n".join(
        item.content for item in record.rendered or [] if isinstance(item.content, str)
    )
    if isinstance(attachment, QueuedCommand):
        text = _raw_text(attachment.prompt)
        origin = attachment.origin
        peer = isinstance(origin, CommandOrigin) and origin.kind == "peer"
        if attachment.command_mode == "prompt" and not peer:
            _prompt(turns, text, at)  # Typed by the user while the model worked.
        else:
            _context(turns, rendered or text, at)
    elif attachment.type not in _EPHEMERAL:
        # An attachment with nothing rendered was the harness's own bookkeeping.
        _context(turns, rendered, at)


def _imported_handoff(records: list[Record]) -> tuple[str, str] | None:
    """Recover only the two inline files from an interactive handoff, without disk access."""
    if len(records) < 3 or not isinstance(records[0], UserRecord):
        return None
    prompt = records[0].message.content
    if not isinstance(prompt, str) or not prompt.startswith('Read @"'):
        return None
    folder = Path(prompt.split('"', 2)[1]).parent
    if not folder.name.startswith("cc-handoff-") or prompt != claude_request(folder):
        return None
    texts: list[str] = []
    for record, filename in zip(records[1:3], ("handoff.txt", "instruction.txt"), strict=True):
        if not isinstance(record, AttachmentRecord):
            return None
        attachment = record.attachment
        if not isinstance(attachment, FileAttachment) or attachment.filename != str(
            folder / filename
        ):
            return None
        content = attachment.content
        if not isinstance(content, dict) or content.get("type") != "text":
            return None
        file = content.get("file")
        if not isinstance(file, dict) or file.get("filePath") != attachment.filename:
            return None
        text = file.get("content")
        if not isinstance(text, str):
            return None
        texts.append(text)
    return texts[0], texts[1]


def replay_claude(records: Sequence[Record], *, unreadable: int = 0) -> Replay:
    """Replay parsed Claude Code records. ``unreadable`` counts lines that did not parse at all."""
    turns = Turns()
    selected = select_conversation(records)
    if imported := _imported_handoff(selected):
        first = selected[0]
        at = first.timestamp if isinstance(first, UserRecord) else None
        turns.request(SummaryPart(text=imported[0]), at)
        _prompt(turns, imported[1], at)
        selected = selected[3:]
    for record in selected:
        if isinstance(record, UserRecord):
            _user(turns, record)
        elif isinstance(record, AssistantRecord):
            _assistant(turns, record)
        elif isinstance(record, AttachmentRecord):
            _attachment(turns, record)
    return Replay(
        provider="claude",
        cwd=next((r.cwd for r in reversed(records) if isinstance(r, ConvBase) and r.cwd), None),
        model=next(
            (
                r.message.model
                for r in reversed(records)
                if isinstance(r, AssistantRecord) and r.message.model != SYNTHETIC_MODEL
            ),
            None,
        ),
        unmodeled=unreadable + sum(isinstance(r, UnknownRecord) for r in records),
        messages=turns.messages(),
    )
