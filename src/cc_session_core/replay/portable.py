"""Portable conversation history for SDK clients and custom agents."""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import JsonValue

from .models import (
    ContextPart,
    Replay,
    ReplayMessage,
    ReplayRequest,
    ReplayResponse,
    RequestPart,
    ResponsePart,
    ThinkingPart,
    ToolCallPart,
)

Format = Literal["openai", "anthropic", "pydantic_ai", "replay"]
_KEY = (
    r"(?:api[_-]?key|secret[_-]?access[_-]?key|password|passwd|secret|"
    r"authorization|token|private[_-]?key)"
)
_SECRET = re.compile(rf"(?i){_KEY}$")
_ASSIGNMENT = re.compile(
    rf"""(?ix)((?:\b[\w-]*{_KEY}\b["']?\s*[:=]|--[\w-]*{_KEY}\s+)\s*)"""
    r"""(?:(?:bearer|basic)\s+)?(?:"(?:\\.|[^"\\])*"|'[^']*'|[^\s,;}]+)"""
)
_CREDENTIAL = re.compile(
    r"(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----"
    r"|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{12,}"
    r"|\bbearer\s+[\w./+=-]+|(?<=://)[^/\s:@]+:[^/\s@]+@"
)


def redact(text: str) -> str:
    """Mask common credentials. Free-form output can still contain sensitive data."""
    if text.lstrip().startswith(("{", "[", '"')):
        try:
            decoded: JsonValue = json.loads(text)
            cleaned = _clean(decoded)
        except RecursionError:
            return "[REDACTED]"
        except ValueError:
            pass
        else:
            return text if cleaned == decoded else json.dumps(cleaned, ensure_ascii=False)
    if "\n" in text and ("{" in text or "[" in text):
        masked = _CREDENTIAL.sub("[REDACTED]", text)
        return "\n".join(redact(line) for line in masked.split("\n"))
    return _CREDENTIAL.sub("[REDACTED]", _ASSIGNMENT.sub(r"\1[REDACTED]", text))


def _clean(value: JsonValue) -> JsonValue:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        cleaned: list[JsonValue] = []
        mask_next = False
        for item in value:
            cleaned.append("[REDACTED]" if mask_next else _clean(item))
            mask_next = (
                isinstance(item, str) and item.startswith("--") and bool(_SECRET.search(item))
            )
        return cleaned
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if _SECRET.search(key) else _clean(item)
            for key, item in value.items()
        }
    return value


def portable(replay: Replay) -> Replay:
    """Copy only portable parts, omitting harness instructions, reasoning and signatures."""
    messages: list[ReplayMessage] = []
    for message in replay.messages:
        if isinstance(message, ReplayRequest):
            requests: list[RequestPart] = [
                p.model_copy(update={"text": redact(p.text)})
                for p in message.parts
                if not isinstance(p, ContextPart)
            ]
            if requests:
                messages.append(ReplayRequest(parts=tuple(requests), at=message.at))
        else:
            responses: list[ResponsePart] = []
            for p in message.parts:
                if isinstance(p, ThinkingPart):
                    continue
                if isinstance(p, ToolCallPart):
                    responses.append(p.model_copy(update={"arguments": _clean(p.arguments)}))
                else:
                    responses.append(p.model_copy(update={"text": redact(p.text)}))
            if responses:
                messages.append(
                    ReplayResponse(parts=tuple(responses), at=message.at, model=message.model)
                )
    return Replay(
        provider=replay.provider,
        model=replay.model,
        unmodeled=replay.unmodeled,
        messages=tuple(messages),
    )
