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
from pydantic_ai.models.test import TestModel as LocalModel

from cc_session_core import Continuation, Session, register_agent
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


def test_custom_agents() -> None:
    """Both real agent runners see the replay before the next instruction."""
    s = Session.load(FIXTURE)
    with capture_run_messages() as messages:
        agent = Agent(LocalModel(custom_output_text="finished"))
        assert asyncio.run(s.continue_with(agent, "next")) == "finished"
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
    assert asyncio.run(s.continue_with(reviewer, "review")) == "OK"
    assert "Implement the Codex parser." in str(model.get_response.call_args)


def test_custom_destination_and_redaction(tmp_path: Path) -> None:
    """A registered adapter gets filtered history while the source stays unchanged."""
    path = tmp_path / "sample.jsonl"
    path.write_text(
        FIXTURE.read_text().replace("Implement the Codex parser.", "password=private-value")
    )
    s = Session.load(path)

    async def run(task: Continuation) -> str:
        return task.text()

    register_agent("local-test", run)
    result = asyncio.run(s.continue_with("local-test", "check"))
    assert "private-value" not in result
    assert "[REDACTED]" in result and "check" in result
    assert "private-value" in str(s.replay)
    with pytest.raises(ValueError, match="already registered"):
        register_agent("local-test", run)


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
