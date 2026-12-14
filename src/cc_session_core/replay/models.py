"""Provider-neutral conversation history: what a session's model last saw, in order.

A ``Replay`` is the result of replaying one transcript: rewound branches dropped,
parallel tool results collected, compactions and rollbacks applied. It carries no
framework types, so any agent framework can map it to its own message classes.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .. import types as t

Provider = Literal["claude", "codex"]


class ReplayModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---- request side ---------------------------------------------------------- #
class PromptPart(ReplayModel):
    """Text the user typed."""

    kind: Literal["prompt"] = "prompt"
    text: t.ContentText


class ContextPart(ReplayModel):
    """Text the harness added on the user's channel: reminders, attachments, skill bodies."""

    kind: Literal["context"] = "context"
    text: t.ContentText


class SummaryPart(ReplayModel):
    """The summary a compaction left in place of the history it replaced."""

    kind: Literal["summary"] = "summary"
    text: t.ContentText


class ToolResultPart(ReplayModel):
    """The result that answers one tool call earlier in the replay."""

    kind: Literal["tool_result"] = "tool_result"
    call_id: t.ToolUseId
    tool_name: t.ToolName
    text: t.ContentText
    failed: bool = False


RequestPart = Annotated[
    PromptPart | ContextPart | SummaryPart | ToolResultPart, Field(discriminator="kind")
]


# ---- response side --------------------------------------------------------- #
class TextPart(ReplayModel):
    """Text the model wrote."""

    kind: Literal["text"] = "text"
    text: t.ContentText
    item_id: t.ApiMessageId | None = None
    phase: str | None = None


class ThinkingPart(ReplayModel):
    """Reasoning. ``signature`` is the provider's opaque proof or encrypted content.

    ``redacted`` marks reasoning with no readable text at all. ``raw`` holds unsummarized
    reasoning text where the provider recorded it beside the summary.
    """

    kind: Literal["thinking"] = "thinking"
    text: t.ContentText
    signature: t.Signature | None = None
    redacted: bool = False
    item_id: t.ApiMessageId | None = None
    raw: tuple[t.ContentText, ...] = ()


class ToolCallPart(ReplayModel):
    """A tool call. ``arguments`` is whatever the provider recorded: an object or JSON text."""

    kind: Literal["tool_call"] = "tool_call"
    call_id: t.ToolUseId
    name: t.ToolName
    arguments: JsonValue
    item_id: t.ApiMessageId | None = None
    namespace: str | None = None


ResponsePart = Annotated[TextPart | ThinkingPart | ToolCallPart, Field(discriminator="kind")]


# ---- messages -------------------------------------------------------------- #
class ReplayRequest(ReplayModel):
    """Everything sent to the model between two of its replies."""

    kind: Literal["request"] = "request"
    at: t.Timestamp | None = None
    parts: tuple[RequestPart, ...]


class ReplayResponse(ReplayModel):
    """One model reply."""

    kind: Literal["response"] = "response"
    at: t.Timestamp | None = None
    model: t.ModelId | None = None
    response_id: t.ApiMessageId | None = None
    parts: tuple[ResponsePart, ...]


ReplayMessage = Annotated[ReplayRequest | ReplayResponse, Field(discriminator="kind")]


class SessionCapabilities(ReplayModel):
    """Historical tool names and exact matches missing from a supplied runtime."""

    provider: Provider
    used_tools: tuple[str, ...]
    pending_tools: tuple[str, ...]
    missing_tools: tuple[str, ...] | None


class Replay(ReplayModel):
    """A session's conversation as its model last saw it.

    Messages alternate and start with a request. A tool call whose result was never
    recorded, such as one interrupted mid-run, stays unanswered. ``unmodeled`` counts
    transcript lines that parsed only as an unknown carrier or not at all.
    """

    provider: Provider
    cwd: t.Cwd | None = None
    model: t.ModelId | None = None
    unmodeled: t.Count = 0
    encrypted_compaction: bool = Field(default=False, exclude_if=lambda value: not value)
    messages: tuple[ReplayMessage, ...] = ()

    def answered_calls(self) -> set[str]:
        """Return call IDs with recorded results, including failures."""
        return {
            part.call_id
            for message in self.messages
            for part in message.parts
            if isinstance(part, ToolResultPart)
        }
