"""Delegate message conversion and provider encoding to Pydantic AI."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .models import Provider, Replay
from .portable import Format

if TYPE_CHECKING:
    from pydantic_ai.messages import ModelMessage


def pax_messages(source: Path, provider: Provider) -> list[ModelMessage]:
    """Import the full local history with Pax's own harness notes and task references."""
    try:
        from pydantic_ai_pax.runtime import claude_code_sessions, codex_sessions
    except ImportError as exc:
        raise RuntimeError("Install cc-session-core[pax] to import into Pax") from exc
    importer = claude_code_sessions if provider == "claude" else codex_sessions
    return importer.messages(source)


def model_messages(history: Replay) -> list[ModelMessage]:
    """Convert already filtered history, including Pydantic AI's tool repair."""
    try:
        from .pydantic_ai import to_model_messages
    except ImportError as exc:
        raise RuntimeError("Install cc-session-core[pydantic-ai] for structured history") from exc
    return to_model_messages(history)


async def encode(clean: Replay, fmt: Format, model: str | None = None) -> Any:
    """Encode messages locally through the public batch encoder. No batch is submitted."""
    if fmt == "replay":
        return clean
    if fmt == "pydantic_ai":
        return model_messages(clean)
    if fmt not in ("openai", "anthropic"):
        raise ValueError("Expected openai, anthropic, pydantic_ai or replay")
    try:
        from pydantic_ai.models.batch import BatchRequest

        # The SDK constructors require credentials even to serialize a request.
        # Use a throwaway value, never the user's real credentials.
        if fmt == "openai":
            from pydantic_ai.models.openai import OpenAIResponsesModel
            from pydantic_ai.providers.openai import OpenAIProvider

            target = OpenAIResponsesModel(
                model or "gpt-6.1-sol", provider=OpenAIProvider(api_key=secrets.token_urlsafe())
            )
        else:
            from pydantic_ai.models.anthropic import AnthropicModel
            from pydantic_ai.providers.anthropic import AnthropicProvider

            target = AnthropicModel(
                model or "claude-sonnet-5-5",
                provider=AnthropicProvider(api_key=secrets.token_urlsafe()),
            )
    except ImportError as exc:
        raise RuntimeError("Install cc-session-core[export] for provider encoding") from exc
    request = BatchRequest(custom_id="history", messages=model_messages(clean))
    encoded = await target.batch_encode(request)
    return json.loads(encoded.body)["input" if fmt == "openai" else "messages"]
