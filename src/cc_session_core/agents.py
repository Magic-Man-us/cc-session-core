"""Run a portable session using the destination's own SDK."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from .replay.exports import encode, model_messages
from .replay.handoff import format_history
from .replay.models import Replay

DEFAULT_PROMPT = (
    "Continue the pending work in this project. Check the current files first. "
    "If the next step is unclear, ask me."
)


async def _codex(prompt: str, cwd: Path, *, config: Any = None, **options: Any) -> str:
    try:
        from openai_codex import AsyncCodex
    except ImportError as exc:
        raise RuntimeError("Install cc-session-core[codex] to run Codex") from exc
    async with AsyncCodex(config) as client:
        thread = await client.thread_start(cwd=str(cwd), **options)
        result = await thread.run(prompt)
        if result.status.value != "completed":
            raise RuntimeError(f"Codex turn {result.status.value}: {result.error}")
        return result.final_response or ""


async def _claude(prompt: str, cwd: Path, *, options: Any = None) -> str:
    try:
        from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
    except ImportError as exc:
        raise RuntimeError("Install cc-session-core[claude] to run Claude") from exc
    settings = replace(options or ClaudeAgentOptions(), cwd=str(cwd))
    if settings.resume or settings.continue_conversation:
        raise ValueError("A handoff needs a fresh Claude conversation")
    result: str | None = None
    error: str | None = None
    async for event in query(prompt=prompt, options=settings):
        if isinstance(event, ResultMessage):
            if event.is_error:
                error = event.result or str(event.errors or event.subtype)
            result = event.result or ""
    if error:
        raise RuntimeError(error)
    if result is None:
        raise RuntimeError("Claude ended without a result")
    return result


def _check_budget(context: str, max_chars: int | None) -> None:
    if max_chars is not None and len(context) > max_chars:
        raise ValueError(f"History needs {len(context)} characters. Increase --max-chars.")


async def run(
    agent: Any, history: Replay, prompt: str, cwd: Path, max_chars: int | None, **kwargs: Any
) -> Any:
    """Use native SDK runners. Custom agents own their tools, state and execution."""
    if isinstance(agent, str):
        if agent not in ("claude", "codex"):
            raise ValueError("Expected 'claude', 'codex' or a configured SDK agent")
        context = format_history(history, None)
        _check_budget(context, max_chars)
        request = f"{context}\nCurrent user request:\n{prompt}\n"
        if agent == "codex":
            return await _codex(request, cwd, **kwargs)
        return await _claude(request, cwd, **kwargs)
    if max_chars is not None:
        _check_budget(history.model_dump_json(), max_chars)
    if hasattr(agent, "run"):
        result = await agent.run(prompt, message_history=model_messages(history), **kwargs)
        return result.output
    if callable(agent):
        return await cast(Any, agent)(prompt, message_history=model_messages(history), **kwargs)
    try:
        from agents import Agent, RunConfig, Runner
    except ImportError as exc:
        raise RuntimeError("Install cc-session-core[agents] for the OpenAI Agents SDK") from exc
    if not isinstance(agent, Agent):
        raise TypeError("Expected an SDK agent, async callable or destination name")
    items = await encode(history, "openai")
    items.append({"role": "user", "content": prompt})
    kwargs.setdefault("run_config", RunConfig(tracing_disabled=True))
    return (await Runner.run(cast("Agent[Any]", agent), items, **kwargs)).final_output
