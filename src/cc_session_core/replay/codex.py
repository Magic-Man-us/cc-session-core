"""Replay a Codex rollout: the conversation its model last saw.

A rollout is linear, so replay is a matter of applying what Codex did to its own history:
rollbacks drop whole turns and compactions replace what came before them.

Codex encrypts reasoning, its remote compaction summaries and messages between its agents
for OpenAI's models. Readable reasoning summaries are kept. A compaction with a readable
summary replaces the history above it, as it did for Codex's model. A compaction with an
encrypted summary cannot be read, so the history it replaced is kept instead and the
messages it carried forward, which repeat that history, are left out.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from pydantic import JsonValue
from pydantic_core import to_json

from ..codex.messages import SUMMARY_PREFIX, block_kind, block_text, is_typed, mirrored_events
from ..codex.models import (
    AgentMessageEvent,
    AgentMessageResponseItem,
    CodexRecord,
    CodexResponseItem,
    CompactedPayload,
    CompactedRecord,
    CompactionResponseItem,
    CustomToolCallOutputResponseItem,
    CustomToolCallResponseItem,
    EventMessageRecord,
    FunctionCallOutputResponseItem,
    FunctionCallResponseItem,
    InputImageContent,
    InterAgentCommunicationPayload,
    InterAgentCommunicationRecord,
    MessageResponseItem,
    OutputTextContent,
    ReasoningResponseItem,
    ResponseItemRecord,
    SessionMetaRecord,
    ThreadRolledBackEvent,
    ToolSearchCallResponseItem,
    ToolSearchOutputResponseItem,
    TurnContextRecord,
    UnknownCodexRecord,
    UserMessageEvent,
)
from ._build import Turns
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

ENCRYPTED = "[Encrypted by Codex for OpenAI's models and left out.]"
"""Stands in for content only OpenAI's models can read."""

_IMAGE = "[image omitted on import]"
_ToolOutput = FunctionCallOutputResponseItem | CustomToolCallOutputResponseItem


def _output_value(value: JsonValue) -> JsonValue:
    """Keep structured results while omitting media and opaque provider payloads."""
    if isinstance(value, list):
        return [_output_value(item) for item in value]
    if isinstance(value, dict):
        if value.get("type") in ("input_image", "output_image"):
            return _IMAGE
        if value.get("type") == "encrypted_content":
            return ENCRYPTED
        return {key: _output_value(item) for key, item in value.items()}
    return value


def _output_text(value: JsonValue) -> str:
    """Render content blocks as text and other results as complete JSON."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value:
        parts: list[str] = []
        for block in value:
            if not isinstance(block, dict):
                break
            kind, text = block.get("type"), block.get("text")
            if kind in ("input_text", "output_text", "text") and isinstance(text, str):
                parts.append(text)
            elif kind in ("input_image", "output_image", "encrypted_content"):
                parts.append(_output_text(block))
            else:
                break
        else:
            return "\n".join(parts)
    result = _output_value(value)
    return result if isinstance(result, str) else to_json(result).decode()


def _agent_text(item: AgentMessageResponseItem) -> str:
    return "".join(
        ENCRYPTED if block.type == "encrypted_content" else block.text or ""
        for block in item.content
    )


def _local_summary(item: CodexResponseItem) -> str:
    """The summary Codex wrote when it compacted the history itself, or empty for any other item."""
    if not isinstance(item, MessageResponseItem) or item.role != "user":
        return ""
    texts = [(i, text) for i, block in enumerate(item.content) if (text := block_text(block))]
    if not texts or any(is_typed(text, block_kind(item, index)) for index, text in texts):
        return ""
    summary = "\n\n".join(text for _, text in texts)
    return summary if summary.lstrip().startswith(SUMMARY_PREFIX) else ""


class _Builder:
    """Apply rollout records in order, replaying Codex's rollbacks and compactions."""

    def __init__(self) -> None:
        self.turns = Turns()
        self.encrypted_compaction = False
        # Positions in the live replay, one per user message or agent turn.
        self._starts: list[tuple[int, int]] = []

    def _request(self, part: PromptPart | ContextPart, at: datetime, *, starts_turn: bool) -> None:
        self.turns.request(part, at)
        if starts_turn:
            turns = self.turns.turns
            self._starts.append((len(turns) - 1, len(turns[-1].parts) - 1))

    def _context(self, text: str, at: datetime, *, starts_turn: bool = False) -> None:
        if text.strip():
            self._request(ContextPart(text=text), at, starts_turn=starts_turn)

    def _message(self, item: MessageResponseItem, at: datetime) -> None:
        """A user or developer message block by block: typed text stays the user's."""
        typed: list[str] = []
        starts_turn = True

        def flush() -> None:
            nonlocal starts_turn
            text = "\n".join(typed)
            if text.strip():
                self._request(PromptPart(text=text), at, starts_turn=starts_turn)
                starts_turn = False
            typed.clear()

        for index, block in enumerate(item.content):
            text = block_text(block)
            if isinstance(block, InputImageContent) and block.image_url:
                typed.append(_IMAGE)
            elif not text:
                continue
            elif item.role == "user" and is_typed(text, block_kind(item, index)):
                typed.append(text)
            else:
                flush()
                self._context(text, at)
        flush()

    def item(self, item: CodexResponseItem, at: datetime, model: str | None) -> None:
        if isinstance(item, MessageResponseItem) and item.role in ("user", "developer"):
            self._message(item, at)
        elif isinstance(item, MessageResponseItem) and item.role == "assistant":
            for block in item.content:
                if isinstance(block, OutputTextContent) and block.text:
                    part = TextPart(text=block.text, item_id=item.id, phase=item.phase)
                    self.turns.respond(part, at, model=model)
        elif isinstance(item, ReasoningResponseItem):
            summary = "\n\n".join(block.text for block in item.summary)
            raw = tuple(block.text for block in item.content or [] if block.text)
            if summary or raw or item.encrypted_content:
                thinking = ThinkingPart(
                    text=summary,
                    signature=item.encrypted_content or None,
                    item_id=item.id,
                    raw=raw,
                )
                self.turns.respond(thinking, at, model=model)
        elif isinstance(item, FunctionCallResponseItem):
            call = ToolCallPart(
                call_id=item.call_id,
                name=item.name,
                arguments=item.arguments,
                item_id=item.id,
                namespace=item.namespace,
            )
            self.turns.respond(call, at, model=model)
        elif isinstance(item, CustomToolCallResponseItem):
            # A custom call is replayed as a function call, so it carries no item ID.
            call = ToolCallPart(
                call_id=item.call_id,
                name=item.name,
                arguments={"input": item.input},
                namespace=item.namespace,
            )
            self.turns.respond(call, at, model=model)
        elif isinstance(item, ToolSearchCallResponseItem):
            if not (search_id := item.call_id or item.id):
                return
            call = ToolCallPart(call_id=search_id, name="tool_search", arguments=item.arguments)
            self.turns.respond(call, at, model=model)
        elif isinstance(item, ToolSearchOutputResponseItem):
            search_id = item.call_id or item.id
            if search_id and self.turns.calls.get(search_id) == "tool_search":
                names = [
                    name
                    for tool in item.tools
                    if isinstance(tool, dict) and isinstance(name := tool.get("name"), str)
                ]
                result = ToolResultPart(
                    call_id=search_id,
                    tool_name="tool_search",
                    text=": ".join(filter(None, (item.status, ", ".join(names)))),
                    failed=item.status == "failed",
                )
                self.turns.request(result, at)
        elif isinstance(item, _ToolOutput):
            if name := self.turns.calls.get(item.call_id):
                result = ToolResultPart(
                    call_id=item.call_id, tool_name=name, text=_output_text(item.output)
                )
                self.turns.request(result, at)
        elif isinstance(item, AgentMessageResponseItem):
            self._context(_agent_text(item), at, starts_turn=True)

    def event(self, record: EventMessageRecord, model: str | None) -> None:
        """Apply rollbacks and recover messages without a matching response item."""
        event, at = record.payload, record.timestamp
        if isinstance(event, ThreadRolledBackEvent):
            self.rollback(event.num_turns)
        elif isinstance(event, UserMessageEvent):
            if event.message.strip() and is_typed(event.message, ""):
                self._request(PromptPart(text=event.message), at, starts_turn=True)
            else:
                self._context(event.message, at)
        elif isinstance(event, AgentMessageEvent):
            self.turns.respond(TextPart(text=event.message, phase=event.phase), at, model=model)

    def communication(self, payload: InterAgentCommunicationPayload, at: datetime) -> None:
        if payload.encrypted_content:
            kind = "NEW_TASK" if payload.trigger_turn else "MESSAGE"
            header = (
                f"Message Type: {kind}\nTask name: {payload.recipient or ''}\n"
                f"Sender: {payload.author or ''}\nPayload:\n"
            )
            self._context(header + ENCRYPTED, at, starts_turn=True)
        else:
            self._context(payload.content or "", at, starts_turn=True)

    def compacted(self, payload: CompactedPayload, at: datetime, model: str | None) -> None:
        replacement = payload.replacement_history or []
        if not replacement:
            if payload.message:  # Older versions kept the readable summary alone.
                self._starts.clear()
                self.turns.reset()
                self.encrypted_compaction = False
                self.turns.request(SummaryPart(text=payload.message), at)
            return
        if any(isinstance(x, CompactionResponseItem) and x.encrypted_content for x in replacement):
            self.encrypted_compaction = True
            return
        self.encrypted_compaction = False
        self._starts.clear()
        self.turns.reset()
        kept: list[CodexResponseItem] = []
        for item in replacement:
            if summary := _local_summary(item):
                # Ahead of the messages the compaction kept.
                self.turns.request(SummaryPart(text=summary), at)
            else:
                kept.append(item)
        for item in kept:
            if isinstance(item, _ToolOutput) and item.call_id not in self.turns.calls:
                self._context(_output_text(item.output), at)  # Its call was compacted away.
            else:
                self.item(item, at, model)

    def rollback(self, count: int) -> None:
        """Drop the last ``count`` turns, each begun by a typed prompt or an agent's message.

        Context the harness added just ahead of a dropped turn goes with it, except ahead
        of the first turn, which is the session's own.
        """
        if count <= 0 or not self._starts:
            return
        cut = max(0, len(self._starts) - count)
        index, position = self._starts[cut]
        del self._starts[cut:]
        parts = self.turns.turns[index].parts
        while self._starts and position and isinstance(parts[position - 1], ContextPart):
            if self._starts[-1] == (index, position - 1):
                break
            position -= 1
        first_dropped = index + 1
        del self.turns.turns[first_dropped:]
        del parts[position:]
        if not parts:
            self.turns.turns.pop()
        self.turns.calls = {
            part.call_id: part.name
            for turn in self.turns.turns
            for part in turn.parts
            if isinstance(part, ToolCallPart)
        }


def replay_codex(records: Sequence[CodexRecord], *, unreadable: int = 0) -> Replay:
    """Replay parsed Codex records. ``unreadable`` counts lines that did not parse at all."""
    mirrored = mirrored_events(records)
    builder = _Builder()
    model: str | None = None
    for position, record in enumerate(records):
        at = record.timestamp
        if isinstance(record, TurnContextRecord):
            model = record.payload.model or model
        elif isinstance(record, ResponseItemRecord):
            # A copy of what Codex showed the user is never sent to its model again.
            if not (record.metadata and record.metadata.delivered_assistant_message):
                builder.item(record.payload, at, model)
        elif isinstance(record, InterAgentCommunicationRecord):
            if record.type == "inter_agent_communication" and isinstance(
                record.payload, InterAgentCommunicationPayload
            ):
                builder.communication(record.payload, at)
        elif isinstance(record, CompactedRecord):
            builder.compacted(record.payload, at, model)
        elif isinstance(record, EventMessageRecord) and position not in mirrored:
            builder.event(record, model)
    return Replay(
        provider="codex",
        cwd=next((r.payload.cwd for r in records if isinstance(r, SessionMetaRecord)), None),
        model=model,
        unmodeled=unreadable + sum(isinstance(r, UnknownCodexRecord) for r in records),
        encrypted_compaction=builder.encrypted_compaction,
        messages=builder.turns.messages(),
    )
