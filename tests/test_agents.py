"""SDK integrations exercised with local models and synthetic history."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from agents import Agent as OpenAIAgent
from agents import Model, ModelResponse, Usage
from openai.types.responses import ResponseOutputMessage, ResponseOutputText
from pydantic_ai import Agent, capture_run_messages
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.test import TestModel as LocalModel

from cc_session_core import Session
from cc_session_core.interface.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "codex_rollout.jsonl"


def test_export_formats() -> None:
    """Encode a real call/result pair locally using both Pydantic AI providers."""
    s = Session.load(FIXTURE)
    responses = asyncio.run(s.export("openai"))
    messages = asyncio.run(s.export("anthropic"))
    assert responses[2]["type"] == "function_call"
    assert responses[2]["call_id"] == responses[3]["call_id"] == "call-1"
    assert messages[1]["content"][-1]["id"] == messages[2]["content"][0]["tool_use_id"]
    assert "thinking" not in json.dumps(messages)
    assert "Pax" in str(asyncio.run(s.export("pax")))


@pytest.mark.parametrize("portable_file", [False, True])
def test_custom_agents(tmp_path: Path, portable_file: bool) -> None:
    """Both real agent runners see the replay before the next instruction."""
    s = Session.load(FIXTURE)
    if portable_file:
        s = Session.load(asyncio.run(s.save(tmp_path / "handoff.ccsession")))
    with capture_run_messages() as messages:
        agent = Agent(LocalModel(custom_output_text="finished"))
        assert asyncio.run(s.transfer(agent, "next")) == "finished"
    assert "Implement the Codex parser." in str(messages)
    model = Mock(spec=Model)
    model.get_default_model_settings.return_value = None
    output = ResponseOutputMessage(
        id="msg_1",
        role="assistant",
        status="completed",
        type="message",
        content=[ResponseOutputText(type="output_text", text="OK", annotations=[])],
    )
    model.get_response = AsyncMock(
        return_value=ModelResponse(output=[output], usage=Usage(), response_id=None)
    )
    reviewer = OpenAIAgent[None](name="reviewer", model=model)
    assert asyncio.run(s.transfer(reviewer, "review")) == "OK"
    assert "Implement the Codex parser." in str(model.get_response.call_args)


def test_custom_destination_and_redaction(tmp_path: Path) -> None:
    """An async function gets filtered history while the source stays unchanged."""
    path = tmp_path / "sample.jsonl"
    path.write_text(
        FIXTURE.read_text().replace("Implement the Codex parser.", "password=private-value")
    )
    s = Session.load(path)

    async def run(prompt: str, *, message_history: list[ModelMessage]) -> str:
        return prompt + str(message_history)

    result = asyncio.run(s.continue_with(run, "check"))
    assert "private-value" not in result
    assert "[REDACTED]" in result and "check" in result
    assert "private-value" in str(s.replay)


def test_pages_and_git_discovery(tmp_path: Path) -> None:
    """Recover even the middle of a large entry without visiting a sibling checkout."""
    (tmp_path / ".git").mkdir()
    nested = tmp_path / "src"
    nested.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / ".git").mkdir()
    path = tmp_path / "conversation.jsonl"
    path.write_text(
        FIXTURE.read_text()
        .replace("/repo", str(tmp_path))
        .replace("I will inspect the repository.", "start" + "x" * 5000 + "end")
    )
    s = Session.latest(root=tmp_path, project=nested)
    assert not list(Session.discover(root=tmp_path, project=other))
    preview = s.handoff(1024)
    assert "truncated" in preview and "Implement the Codex parser." in preview
    pages = int(preview.split("through ")[1].split()[0])
    chunks = [s.handoff(1024, page=i) for i in range(1, pages + 1)]
    assert all(len(c) <= 1024 for c in chunks)
    assert "start" + "x" * 5000 + "end" in "".join(c.split("\n", 2)[2] for c in chunks)
    with pytest.raises(ValueError):
        s.handoff(1024, page=pages + 1)


def test_continue_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside an agent the current transcript selects the other SDK."""
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    call = AsyncMock(return_value="done")
    monkeypatch.setattr(Session, "continue_with", call)
    assert main(["continue", str(FIXTURE)]) == 0
    assert call.await_args is not None
    assert call.await_args.args[0] == "claude"


def test_request_metadata_stays_local(tmp_path: Path) -> None:
    """Bookkeeping is typed but never handed off as a user instruction."""
    from cc_session_core.models import ApiRequestRecord, CostStateRecord

    path = tmp_path / "history.jsonl"
    records = [
        {"type": "api-request-route", "sessionId": "s", "credential": "private-route"},
        {"type": "user", "uuid": "u", "message": {"role": "user", "content": "Continue"}},
        {"type": "cost-state", "sessionId": "s", "totalCostUSD": 0.5},
    ]
    path.write_text("\n".join(map(json.dumps, records)))
    session = Session.load(path, strict=True)
    assert isinstance(session.records[0], ApiRequestRecord)
    assert isinstance(session.records[2], CostStateRecord)
    assert "private-route" not in session.handoff()
    assert "Continue" in session.handoff()


def test_codex_sdk_handoff(tmp_path: Path) -> None:
    """Keep the beginning and end of a long history and enforce limits before startup."""
    from unittest.mock import patch

    path = tmp_path / "long.jsonl"
    text = "first words " + "x" * 30000 + " final words"
    path.write_text(FIXTURE.read_text().replace("I will inspect the repository.", text))
    session = Session.load(path)
    with patch("openai_codex.AsyncCodex", autospec=True) as client:
        with pytest.raises(ValueError, match="Increase --max-chars"):
            asyncio.run(session.continue_with("codex", max_chars=1024))
        client.assert_not_called()
        thread = client.return_value.__aenter__.return_value.thread_start
        thread.return_value.run = AsyncMock()
        result = thread.return_value.run.return_value
        result.status.value = "completed"
        result.final_response = "finished"
        assert (
            asyncio.run(
                session.continue_with("codex", cwd=tmp_path, developer_instructions="Review only")
            )
            == "finished"
        )
        assert thread.call_args.kwargs["developer_instructions"] == "Review only"
        assert text in thread.return_value.run.call_args.args[0]


def test_claude_sdk_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude's own SDK carries custom subagent definitions and owns their execution."""
    from collections.abc import AsyncIterator

    from claude_agent_sdk import AgentDefinition, ClaudeAgentOptions, ResultMessage

    agents = {"review": AgentDefinition(description="Review", prompt="Check tests")}
    settings = ClaudeAgentOptions(agents=agents)

    async def query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[ResultMessage]:
        assert options.agents == agents and options.cwd == str(tmp_path)
        assert "Implement the Codex parser." in prompt
        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="example",
            result="reviewed",
        )

    monkeypatch.setattr("claude_agent_sdk.query", query)
    session = Session.load(FIXTURE)
    result = asyncio.run(session.continue_with("claude", options=settings, cwd=tmp_path))
    assert result == "reviewed" and settings.cwd is None


def test_nested_tool_credentials(tmp_path: Path) -> None:
    """Keep tool argument structure while masking nested secrets."""
    rows = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
    call = next(row["payload"] for row in rows if row["payload"].get("type") == "function_call")
    call["arguments"] = json.dumps(
        {
            "argv": ["deploy", "--password", "private-value"],
            "env": {"AWS_SECRET_ACCESS_KEY": "private-value"},
        }
    )
    path = tmp_path / "session.jsonl"
    path.write_text("\n".join(map(json.dumps, rows)))
    session = Session.load(path)
    assert "private-value" in str(session.replay)
    assert "private-value" not in session.handoff()
    assert "private-value" not in str(asyncio.run(session.export("pydantic_ai")))


def test_dynamic_session_capability() -> None:
    """Pydantic AI controls availability per run and loads history only on request."""
    from pydantic_ai import RunContext
    from pydantic_ai.capabilities import Capability
    from pydantic_ai.messages import ModelResponse as Response
    from pydantic_ai.messages import TextPart, ToolCallPart, ToolReturnPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    session = Session.load(FIXTURE)
    visible: list[set[str]] = []

    def enabled(ctx: RunContext[bool]) -> Capability[bool] | None:
        return session.as_capability() if ctx.deps else None

    def model(messages: list[ModelMessage], info: AgentInfo) -> Response:
        tools = {t.name for t in info.function_tools}
        visible.append(tools)
        if "session_capabilities" not in tools:
            assert "Implement the Codex parser." not in str(messages)
            if "load_capability" in tools:
                return Response(parts=[ToolCallPart("load_capability", {"id": "session_history"})])
            return Response(parts=[TextPart("disabled")])
        last = next(p for p in messages[-1].parts if isinstance(p, ToolReturnPart))
        if last.tool_name == "load_capability":
            return Response(parts=[ToolCallPart("session_capabilities", {})])
        if last.tool_name == "session_capabilities":
            assert last.content == session.capabilities(tools)
            return Response(parts=[ToolCallPart("read_session_history", {})])
        assert "Implement the Codex parser." in str(last.content)
        return Response(parts=[TextPart("finished")])

    def exec_command() -> None:
        """This tool must never be executed by the handoff."""
        raise AssertionError("unexpected execution")

    agent = Agent(FunctionModel(model), deps_type=bool)
    assert agent.run_sync("check", deps=False, capabilities=[enabled]).output == "disabled"
    assert visible == [set()]
    assert agent.run_sync("check", deps=True, capabilities=[enabled]).output == "finished"
    assert visible[1] == {"load_capability"}
    assert {"session_capabilities", "read_session_history"} <= visible[2]
    extra = Capability[bool](tools=[exec_command])
    assert agent.run_sync("check", deps=True, capabilities=[enabled, extra]).output == "finished"
    assert "exec_command" in visible[-1]
    assert agent.run_sync("check", deps=False, capabilities=[enabled]).output == "disabled"


def test_capability_interfaces(capsys: pytest.CaptureFixture[str]) -> None:
    """The CLI and MCP compare supplied tool names without invoking an agent."""
    from cc_session_core.interface.mcp import server, session_capabilities

    path = str(FIXTURE)
    report = session_capabilities(session=path)
    assert report.used_tools == ("exec_command",)
    assert report.pending_tools == ()
    assert report.missing_tools is None
    assert session_capabilities(session=path, available_tools=[]).missing_tools == report.used_tools
    assert main([path, "--capabilities", "--available-tool", "exec_command"]) == 0
    assert json.loads(capsys.readouterr().out)["missing_tools"] == []
    tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "session_capabilities")
    assert tool.annotations and tool.annotations.readOnlyHint
    for args in (["continue", "--capabilities"], ["--available-tool", "Read"]):
        with pytest.raises(SystemExit):
            main(args)


def test_openai_enabled_tools() -> None:
    """The OpenAI SDK resolves enabled tools for each run context."""
    from agents import RunContextWrapper, function_tool

    @function_tool(is_enabled=lambda ctx, agent: ctx.context)
    def exec_command() -> None:
        """Stand in for a tool whose availability depends on the current run."""
        raise AssertionError("unexpected execution")

    agent = OpenAIAgent[bool](name="reviewer", tools=[exec_command])
    session = Session.load(FIXTURE)
    for enabled in (True, False):
        tools = asyncio.run(agent.get_all_tools(RunContextWrapper(context=enabled)))
        report = session.capabilities(tool.name for tool in tools)
        assert report.missing_tools == (() if enabled else ("exec_command",))
