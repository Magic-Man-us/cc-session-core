"""Run a portable session using the destination's own SDK."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from .replay.exports import encode, model_messages
from .replay.handoff import format_history
from .replay.models import Provider, Replay

DEFAULT_PROMPT = (
    "Continue the pending work in this project. Check the current files first. "
    "If the next step is unclear, ask me."
)


@dataclass(frozen=True)
class Continuation:
    """Filtered history, the next request and the workspace chosen by the caller."""

    history: Replay
    prompt: str
    cwd: Path
    max_chars: int

    def text(self) -> str:
        """Frame the next instruction separately from the previous conversation."""
        context = format_history(self.history, self.max_chars)
        return f"{context}\nCurrent user request:\n{self.prompt}\n"


async def _codex(task: Continuation, *, config: Any = None, **options: Any) -> str:
    try:
        from openai_codex import AsyncCodex
    except ImportError as exc:
        raise RuntimeError("Install cc-session-core[codex] to run Codex") from exc
    async with AsyncCodex(config) as client:
        thread = await client.thread_start(cwd=str(task.cwd), **options)
        result = await thread.run(task.text())
        if result.status.value != "completed":
            raise RuntimeError(f"Codex turn {result.status.value}: {result.error}")
        return result.final_response or ""


async def _claude(task: Continuation, *, options: Any = None) -> str:
    try:
        from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
    except ImportError as exc:
        raise RuntimeError("Install cc-session-core[claude] to run Claude") from exc
    settings = replace(options or ClaudeAgentOptions(), cwd=str(task.cwd))
    if settings.resume or settings.continue_conversation:
        raise ValueError("A handoff needs a fresh Claude conversation")
    result: str | None = None
    error: str | None = None
    async for event in query(prompt=task.text(), options=settings):
        if isinstance(event, ResultMessage):
            if event.is_error:
                error = event.result or str(event.errors or event.subtype)
            result = event.result or ""
    if error:
        raise RuntimeError(error)
    if result is None:
        raise RuntimeError("Claude ended without a result")
    return result


type Handler = Callable[..., Awaitable[Any]]
_AGENTS: dict[str, tuple[Provider | None, Handler]] = {
    "codex": ("claude", _codex),
    "claude": ("codex", _claude),
}


def register_agent(name: str, run: Handler, *, source: Provider | None = None) -> None:
    """Register a named async function accepting a Continuation in this process."""
    if not name.strip() or name in _AGENTS:
        raise ValueError(f"Empty or already registered agent name: {name!r}")
    _AGENTS[name] = (source, run)


def destination(name: str) -> tuple[Provider | None, Handler]:
    """Resolve the preferred source and handler for a destination."""
    if name not in _AGENTS:
        raise ValueError(f"Unknown agent {name!r}. Available: {', '.join(_AGENTS)}")
    return _AGENTS[name]


async def run(agent: Any, task: Continuation, **kwargs: Any) -> Any:
    """Accept a named destination, SDK agent instance, or custom async callable."""
    if isinstance(agent, str):
        return await destination(agent)[1](task, **kwargs)
    if hasattr(agent, "run"):
        result = await agent.run(
            task.prompt, message_history=model_messages(task.history), **kwargs
        )
        return result.output
    if callable(agent):
        return await cast(Handler, agent)(task, **kwargs)
    try:
        from agents import Agent, RunConfig, Runner
    except ImportError as exc:
        raise RuntimeError("Install cc-session-core[agents] for the OpenAI Agents SDK") from exc
    if not isinstance(agent, Agent):
        raise TypeError("Expected an SDK agent, async callable or destination name")
    items = await encode(task.history, "openai")
    items.append({"role": "user", "content": task.prompt})
    kwargs.setdefault("run_config", RunConfig(tracing_disabled=True))
    return (await Runner.run(cast("Agent[Any]", agent), items, **kwargs)).final_output
