"""Confirm source isolation and approval through the actual host integrations."""

import asyncio
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import ElicitResult
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults
from pydantic_ai.models.test import TestModel as LocalModel

from cc_session_core import Session
from cc_session_core.interface.mcp import server, transfer_server
from cc_session_core.transfer import Review, transfer_tool

FIXTURE = Path(__file__).parent / "fixtures" / "codex_rollout.jsonl"


def test_isolated_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bind the selected conversation even if another agent is running simultaneously."""
    first = Session.load(FIXTURE)
    path = tmp_path / "second.jsonl"
    path.write_text(FIXTURE.read_text().replace("Implement the Codex parser.", "Other project"))
    second = Session.load(path)
    first_run = AsyncMock(return_value="first")
    second_run = AsyncMock(return_value="second")
    monkeypatch.setattr(first, "transfer", first_run)
    monkeypatch.setattr(second, "transfer", second_run)

    async def approve(review: Review) -> bool:
        await asyncio.sleep(0)
        return "Other project" in review.history.model_dump_json()

    async def check() -> None:
        answers = await asyncio.gather(
            transfer_tool(first, approve)("claude"), transfer_tool(second, approve)("codex")
        )
        assert answers == ["Transfer cancelled.", "second"]

    asyncio.run(check())
    first_run.assert_not_awaited()
    second_run.assert_awaited_once()


@pytest.mark.parametrize("decision", ["accept", "decline", "cancel", "missing"])
def test_mcp_approval(
    decision: Literal["accept", "decline", "cancel", "missing"], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use real MCP elicitation. Only the bound server can request a transfer."""
    session = Session.load(FIXTURE)
    run = AsyncMock(return_value="ran")
    monkeypatch.setattr(session, "transfer", run)
    answer = ElicitResult(
        action="decline" if decision == "missing" else decision,
        content={"approve": True} if decision == "accept" else None,
    )
    callback = AsyncMock(return_value=answer)

    async def check() -> None:
        assert "transfer_session" not in {t.name for t in await server.list_tools()}
        async with create_connected_server_and_client_session(
            transfer_server(session),
            elicitation_callback=callback if decision != "missing" else None,
        ) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert set(tools) == {"read_session_history", "transfer_session"}
            assert "approve" not in tools["transfer_session"].inputSchema["properties"]
            result = await client.call_tool("transfer_session", {"destination": "claude"})
            if decision == "missing":
                assert result.isError
            else:
                assert not result.isError
                callback.assert_awaited_once()
                assert "codex_rollout" in str(callback.await_args)

    asyncio.run(check())
    assert run.await_count == (1 if decision == "accept" else 0)


@pytest.mark.parametrize("decision", ["approve", "deny", "changed"])
def test_native_approval(decision: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Native deferred calls must return the host's original approval fingerprint."""
    session = Session.load(FIXTURE)
    launch = AsyncMock(return_value="done")
    monkeypatch.setattr(session, "transfer", launch)
    agent = Agent(
        LocalModel(call_tools=["transfer_session"], custom_output_text="finished"),
        capabilities=[session.as_capability(allow_transfer=True, defer_loading=False)],
        output_type=[str, DeferredToolRequests],
    )
    request = agent.run_sync("Please transfer")
    pending = request.output
    assert isinstance(pending, DeferredToolRequests)
    launch.assert_not_awaited()
    call = pending.approvals[0]
    key = call.tool_call_id
    assert "codex_rollout" in pending.metadata[key]["summary"]
    results = DeferredToolResults(approvals={key: decision != "deny"}, metadata=pending.metadata)
    if decision == "changed":
        call.args = {"destination": "codex", "prompt": "Different instruction"}
        with pytest.raises(ValueError, match="Approval does not match"):
            agent.run_sync(message_history=request.all_messages(), deferred_tool_results=results)
    else:
        agent.run_sync(message_history=request.all_messages(), deferred_tool_results=results)
    assert launch.await_count == (1 if decision == "approve" else 0)


def test_changed_history(monkeypatch: pytest.MonkeyPatch) -> None:
    """Changing the conversation during review must invalidate consent."""
    session = Session.load(FIXTURE)
    launch = AsyncMock()
    monkeypatch.setattr(session, "transfer", launch)

    async def approve(review: Review) -> bool:
        session.replay = review.history.model_copy(update={"messages": ()})
        return True

    with pytest.raises(ValueError, match="History changed"):
        asyncio.run(transfer_tool(session, approve)("claude"))
    launch.assert_not_awaited()


def test_stdio_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A detached window rechecks the approved content before launching."""
    import sys

    from cc_session_core.interface import window

    session = Session.load(FIXTURE)
    launch = AsyncMock()
    monkeypatch.setattr("cc_session_core.interface.terminal.open_terminal", launch)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.chdir(tmp_path)

    async def open_window(review: Review) -> str:
        path = tmp_path / "handoff"
        path.write_text(review.model_dump_json())
        with pytest.raises(ValueError, match="changed"):
            await window.accept_window(path, "mismatch")
        launch.assert_not_awaited()
        await window.accept_window(path, review.fingerprint)
        assert not path.exists()
        return "opened"

    monkeypatch.setattr(window, "launch_window", open_window)
    tool = transfer_tool(session, AsyncMock(return_value=True))
    assert asyncio.run(tool("claude", interactive=True)) == "opened"
    launch.assert_awaited_once()
