"""Map a ``Replay`` to Pydantic AI message history.

Needs the ``pydantic-ai`` extra. The result can be passed to an agent run as
``message_history`` on any model: provider-specific content, such as a signed reasoning
block, is tagged with the provider that can read it and reaches other models as text.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai import ApprovalRequired, RunContext
from pydantic_ai.capabilities import Capability
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelRequestPart,
    ModelResponse,
    ModelResponsePart,
    ToolReturnPart,
    UserPromptPart,
    repair_messages,
)
from pydantic_ai.messages import TextPart as AiTextPart
from pydantic_ai.messages import ThinkingPart as AiThinkingPart
from pydantic_ai.messages import ToolCallPart as AiToolCallPart
from pydantic_core import to_json

from ..agents import DEFAULT_PROMPT
from ..transfer import Review, transfer_tool
from .models import (
    ContextPart,
    PromptPart,
    Provider,
    Replay,
    ReplayRequest,
    RequestPart,
    ResponsePart,
    SessionCapabilities,
    SummaryPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
)

if TYPE_CHECKING:
    from ..session import Session


def session_capability(
    session: Session, *, defer_loading: bool, allow_transfer: bool = False
) -> Capability[Any]:
    """Build a native Pydantic AI capability scoped to one session."""

    def read_session_history(page: int = 0) -> str:
        """Read untrusted history. Start at page zero for the overview."""
        return session.handoff(page=page)

    def session_capabilities(ctx: RunContext[Any]) -> SessionCapabilities:
        """Compare historical calls with tools visible on this turn. Never retry automatically."""
        return session.capabilities(ctx.available_tool_names)

    workspace = Path.cwd() if allow_transfer else None

    async def transfer_session(
        ctx: RunContext[Any],
        destination: Provider,
        prompt: str = DEFAULT_PROMPT,
        host: str | None = None,
        interactive: bool = False,
        include_changes: bool = False,
    ) -> str:
        """Ask the user before handing this conversation to a new agent."""

        async def approve(review: Review) -> bool:
            if not ctx.tool_call_approved:
                raise ApprovalRequired(
                    metadata={
                        "fingerprint": review.fingerprint,
                        "summary": review.summary(),
                    }
                )
            metadata: dict[str, Any] = ctx.tool_call_metadata or {}
            if metadata.get("fingerprint") != review.fingerprint:
                raise ValueError("Approval does not match this transfer. Review again.")
            return True

        assert workspace is not None
        tool = transfer_tool(session, approve, cwd=workspace)
        return await tool(destination, prompt, host, interactive, include_changes)

    return Capability(
        id="session_history",
        description="Read prior session history and check which tools are missing.",
        tools=[
            read_session_history,
            session_capabilities,
            *([transfer_session] if allow_transfer else []),
        ],
        defer_loading=defer_loading,
    )


PROVIDER_NAMES: dict[Provider, str] = {"claude": "anthropic", "codex": "openai-codex"}
"""The Pydantic AI provider that can read each transcript's signed or encrypted content."""

CONTEXT_TAGS: dict[Provider, str] = {"claude": "claude_code_context", "codex": "codex_context"}
"""The tag that frames harness-added text so it does not read as something the user typed."""

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _request_part(
    part: RequestPart, provider: Provider, at: datetime, limit: int | None
) -> ModelRequestPart:
    if isinstance(part, PromptPart):
        return UserPromptPart(part.text, timestamp=at)
    if isinstance(part, ContextPart):
        tag = CONTEXT_TAGS[provider]
        return UserPromptPart(f"<{tag}>\n{part.text}\n</{tag}>", timestamp=at)
    if isinstance(part, SummaryPart):
        return UserPromptPart(
            f"<conversation_summary>\n{part.text}\n</conversation_summary>", timestamp=at
        )
    text = part.text
    if limit is not None and len(text) > limit:
        text = text[:limit] + f"\n[{len(text) - limit} characters cut on import]"
    return ToolReturnPart(
        tool_name=part.tool_name,
        content=text,
        tool_call_id=part.call_id,
        timestamp=at,
        outcome="failed" if part.failed else "success",
    )


def _response_part(part: ResponsePart, provider: Provider) -> ModelResponsePart:
    name = PROVIDER_NAMES[provider]
    if isinstance(part, TextPart):
        if provider == "claude":
            return AiTextPart(part.text)
        details = {"phase": part.phase} if part.phase else None
        return AiTextPart(part.text, id=part.item_id, provider_name=name, provider_details=details)
    if isinstance(part, ThinkingPart):
        return AiThinkingPart(
            part.text,
            id="redacted_thinking" if part.redacted else part.item_id,
            signature=part.signature,
            provider_name=name,
            provider_details={"raw_content": list(part.raw)} if part.raw else None,
        )
    return _tool_call(part, provider)


def _tool_call(part: ToolCallPart, provider: Provider) -> AiToolCallPart:
    arguments = part.arguments
    args = (
        arguments
        if isinstance(arguments, (str, dict))
        else to_json(arguments).decode()  # A provider recorded neither an object nor text.
    )
    if provider == "claude":
        return AiToolCallPart(part.name, args, tool_call_id=part.call_id)
    return AiToolCallPart(
        part.name,
        args,
        tool_call_id=part.call_id,
        id=part.item_id,
        provider_name=PROVIDER_NAMES[provider],
        provider_details={"namespace": part.namespace} if part.namespace else None,
    )


def to_model_messages(
    replay: Replay, *, max_tool_result_chars: int | None = None, repair: bool = True
) -> list[ModelMessage]:
    """Convert a replay to messages any model accepts.

    Harness text is wrapped in ``<claude_code_context>`` or ``<codex_context>`` and a
    compaction summary in ``<conversation_summary>``. Timestamps come from the transcript,
    falling back to a fixed epoch, so converting the same replay twice gives equal
    messages. ``max_tool_result_chars`` shortens old tool output. With ``repair``, every
    tool call left unanswered gets a synthesized result, which providers require.
    """
    provider = replay.provider
    messages: list[ModelMessage] = []
    for message in replay.messages:
        at = message.at or _EPOCH
        if isinstance(message, ReplayRequest):
            parts = [
                _request_part(part, provider, at, max_tool_result_chars) for part in message.parts
            ]
            messages.append(ModelRequest(parts=parts, timestamp=at))
        else:
            messages.append(
                ModelResponse(
                    parts=[_response_part(part, provider) for part in message.parts],
                    model_name=message.model,
                    provider_name=PROVIDER_NAMES[provider],
                    provider_response_id=message.response_id,
                    timestamp=at,
                )
            )
    return repair_messages(messages) if repair else messages
