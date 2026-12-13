"""Exercise cross-agent continuation with isolated local transcripts."""

import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import Implementation, TextContent

from cc_session_core import Session
from cc_session_core.interface.cli import main


@pytest.fixture
def histories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create different conversations in the same project for both clients."""
    monkeypatch.chdir(tmp_path)
    claude = tmp_path / ".claude" / "projects" / "example"
    codex = tmp_path / ".codex" / "sessions"
    claude.mkdir(parents=True)
    codex.mkdir(parents=True)
    monkeypatch.setattr("cc_session_core.session.DEFAULT_PROJECTS_ROOT", claude)
    monkeypatch.setattr("cc_session_core.session.DEFAULT_CODEX_SESSIONS_ROOT", codex)
    record = {
        "type": "user",
        "uuid": "u1",
        "cwd": str(tmp_path),
        "sessionId": "s1",
        "message": {"role": "user", "content": "Finish the Claude task"},
    }
    (claude / "a.jsonl").write_text(json.dumps(record))
    fixture = Path(__file__).parent / "fixtures" / "codex_rollout.jsonl"
    (codex / "b.jsonl").write_text(fixture.read_text().replace("/repo", str(tmp_path)))
    return tmp_path


@pytest.mark.parametrize("destination", ["codex", "claude"])
def test_continuation(histories: Path, destination: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both CLI spellings use the same SDK path and never cross projects."""
    call = AsyncMock(return_value="done")
    monkeypatch.setattr(Session, "continue_with", call)
    for prefix in ([], ["continue"]):
        assert main([*prefix, "--to", destination, "--prompt", "next step"]) == 0
        assert call.await_args and call.await_args.args == (destination, "next step")
    other = histories / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    with pytest.raises(SystemExit):
        main(["--to", destination])
    assert call.await_count == 2


@pytest.mark.parametrize("client_name", ["codex-mcp-client", "claude-code"])
def test_mcp_auto_selects_source(histories: Path, client_name: str) -> None:
    """A real stdio client can retrieve the other provider with zero arguments."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "cc_session_core.interface.mcp"],
        cwd=histories,
        env={
            "HOME": str(histories),
            "CLAUDE_CONFIG_DIR": str(histories / ".claude"),
            "CODEX_HOME": str(histories / ".codex"),
            "PYTHONPATH": str(Path(__file__).parents[1] / "src"),
        },
    )
    info = Implementation(name=client_name, version="1")
    # Make the receiving agent's own transcript newer than the desired history.
    own = (
        ".codex/sessions/b.jsonl" if "codex" in client_name else ".claude/projects/example/a.jsonl"
    )
    os.utime(histories / own, (2_000_000_000, 2_000_000_000))

    async def check() -> None:
        async with (
            stdio_client(params) as streams,
            ClientSession(*streams, client_info=info) as client,
        ):
            await client.initialize()
            tools = (await client.list_tools()).tools
            tool = next(t for t in tools if t.name == "handoff_session")
            assert tool.annotations and tool.annotations.readOnlyHint
            result = await client.call_tool("handoff_session", {})
            assert not result.isError
            content = result.content[0]
            assert isinstance(content, TextContent)
            assert ("Finish the Claude task" in content.text) == ("codex" in client_name)
            assert ("Implement the Codex parser." in content.text) == ("claude" in client_name)
            provider = "claude" if "codex" in client_name else "codex"
            listed = await client.call_tool("list_sessions", {"provider": provider})
            assert listed.structuredContent
            session_id = listed.structuredContent["result"][0]["id"]
            explicit = await client.call_tool("handoff_session", {"session": session_id})
            assert not explicit.isError and explicit.content == result.content

    asyncio.run(check())


def test_skip_subagent_and_context_only(histories: Path) -> None:
    """A newly spawned worker or blank thread must not displace the parent."""
    from cc_session_core import Session

    directory = histories / ".codex/sessions"
    original = directory / "b.jsonl"
    lines = original.read_text().splitlines()
    meta = json.loads(lines[0])
    meta["payload"]["agent_path"] = "/root"
    original.write_text("\n".join([json.dumps(meta), *lines[1:]]))
    meta["payload"]["source"] = {"subagent": {"thread_spawn": {}}}
    worker = directory / "worker.jsonl"
    worker.write_text("\n".join([json.dumps(meta), *lines[1:]]))
    empty = directory / "empty.jsonl"
    empty.write_text("\n".join(lines[:3]))
    os.utime(original, (1, 1))
    assert Session.latest("codex", project=histories).source == original
    assert Session.load(worker).provider == "codex"


def test_snapshot_survives_newer_session(
    histories: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Pages keep the chosen source and reject changed content and budgets."""
    from cc_session_core.interface.mcp import handoff_session

    path = histories / ".claude/projects/example/a.jsonl"
    path.write_text(path.read_text().replace("Finish the Claude task", "original " * 7000))
    overview = handoff_session("claude")
    token = overview.split("Snapshot ")[1].splitlines()[0]
    path.with_name("new.jsonl").write_text(path.read_text().replace("original", "different"))
    with pytest.raises(ValueError, match="snapshot"):
        handoff_session("claude", page=2)
    page = handoff_session("claude", page=2, snapshot=token)
    assert "original" in page and "different" not in page
    assert main(["--handoff", "--snapshot", token, "--page", "2"]) == 0
    assert capsys.readouterr().out == page
    path.write_text(path.read_text().replace("original", "modified"))
    with pytest.raises(ValueError, match="changed"):
        handoff_session("claude", page=2, snapshot=token)


@pytest.mark.parametrize(
    "example",
    [
        "Authorization: Basic EXAMPLEONLY",
        "Authorization: Bearer EXAMPLEONLY",
        "--password EXAMPLEONLY",
        '--password "abc[123]EXAMPLEONLY"',
        "Output: " + json.dumps(json.dumps({"password": "EXAMPLEONLY"})),
        "--password='EXAMPLEONLY with spaces'",
        "AWS_SECRET_ACCESS_KEY=EXAMPLEONLY",
        "OPENAI_API_KEY=EXAMPLEONLY",
        "Output:\n" + json.dumps({"data": json.dumps({"accessToken": "EXAMPLEONLY"})}),
        json.dumps({"config": [{"dbpassword": "EXAMPLEONLY"}]}),
    ],
)
def test_credentials_are_filtered(example: str) -> None:
    """Mask common credential formats before exporting text."""
    from cc_session_core.replay.portable import redact

    assert "EXAMPLEONLY" not in redact(example)
    assert redact("check password rules and token usage") == "check password rules and token usage"


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_reviewed_continuation(
    histories: Path,
    provider: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A preview binds tool checks and continuation even when discovery changes."""
    from cc_session_core.interface.mcp import session_capabilities

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    assert main(["--handoff", "--provider", provider]) == 0
    overview = capsys.readouterr().out
    assert "truncated" not in overview
    token = overview.split("Snapshot ")[1].splitlines()[0]
    selected = Session.from_snapshot(token)
    path = selected.source
    assert path
    newer = path.with_name("newer.jsonl")
    newer.write_bytes(path.read_bytes())
    os.utime(path, (1, 1))
    assert Session.latest(project=".", provider=selected.replay.provider).source == newer
    assert main(["--capabilities", "--snapshot", token]) == 0
    assert json.loads(capsys.readouterr().out) == session_capabilities(snapshot=token).model_dump(
        mode="json"
    )

    calls: list[tuple[Path | None, str]] = []

    async def run(self: Session, target: str, prompt: str, *, max_chars: int | None) -> str:
        calls.append((self.source, target))
        return "done"

    monkeypatch.setattr(Session, "continue_with", run)
    args = ["continue", "--snapshot", token]
    assert main(args) == 0
    assert calls == [(path, "claude" if provider == "codex" else "codex")]
    other = histories / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    with pytest.raises(SystemExit):
        main(args)
    monkeypatch.chdir(histories)
    with pytest.raises(ValueError, match="changed"):
        Session.from_snapshot(token, path=newer)
    path.write_text(path.read_text().replace("Finish", "Review").replace("Implement", "Review"))
    with pytest.raises(SystemExit):
        main(args)
    with pytest.raises(ValueError, match="changed"):
        session_capabilities(snapshot=token)
    assert len(calls) == 1


def test_explicit_snapshot_path(tmp_path: Path) -> None:
    """A transcript outside discovery roots can be reopened by path."""
    path = tmp_path / "outside.jsonl"
    path.write_bytes((Path(__file__).parent / "fixtures/codex_rollout.jsonl").read_bytes())
    preview = Session.load(path).handoff(1024)
    token = preview.split("Snapshot ")[1].splitlines()[0]
    assert Session.from_snapshot(token, path=path).handoff(1024) == preview
    with pytest.raises(ValueError, match="page size"):
        Session.from_snapshot(token, path=path).handoff(2048, page=1, snapshot=token)
    for invalid in ("", "invalid", token + "-"):
        with pytest.raises(ValueError):
            Session.from_snapshot(invalid, path=path)


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_mcp_list_to_handoff(
    histories: Path, provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every listed ID can select the same session for preview, checks and reports."""
    from cc_session_core.interface.mcp import (
        handoff_session,
        list_sessions,
        session_capabilities,
        session_summary,
    )

    monkeypatch.setattr(
        "cc_session_core.session.DEFAULT_CODEX_ARCHIVED_SESSIONS_ROOT", histories / "archived"
    )
    info = next(row for row in list_sessions() if row.source and f".{provider}" in row.source)
    overview = handoff_session(session=info.id)
    assert overview == handoff_session(session=info.source)
    token = overview.split("Snapshot ")[1].splitlines()[0]
    assert session_capabilities(session=info.id, snapshot=token).provider == provider
    assert session_summary(info.id).info == info
    with pytest.raises(ValueError, match="provider"):
        handoff_session(provider="codex" if provider == "claude" else "claude", session=info.id)


@pytest.mark.parametrize(
    ("flag", "target", "source"),
    [("CODEX_THREAD_ID", "codex", "claude"), ("CLAUDECODE", "claude", "codex")],
)
def test_cli_agent_discovery(
    histories: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    target: str,
    source: str,
) -> None:
    """Preview, capability report and run select the same source inside either agent."""
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.setenv(flag, "active")
    own = Session.latest(project=".", provider="codex" if target == "codex" else "claude")
    assert own.source
    os.utime(own.source, (2_000_000_000, 2_000_000_000))

    async def run(self: Session, agent: str, prompt: str, *, max_chars: int | None) -> str:
        assert agent == target and self.provider == source
        return self.handoff()

    monkeypatch.setattr(Session, "continue_with", run)
    assert main(["--handoff"]) == 0
    preview = capsys.readouterr().out
    assert main(["--capabilities"]) == 0
    assert json.loads(capsys.readouterr().out)["provider"] == source
    assert main(["continue"]) == 0
    assert capsys.readouterr().out == preview + "\n"
    assert main(["--handoff", "--provider", target]) == 0
    assert capsys.readouterr().out == own.handoff()


@pytest.mark.parametrize("indent", [None, 2])
def test_embedded_json_masking(indent: int | None) -> None:
    """Keep surrounding text and ordinary values across nested and adjacent JSON documents."""
    from cc_session_core.replay.portable import redact

    marker = "TEST-MARKER"
    data = json.dumps({"data": json.dumps({"password": marker, "rows": 42})}, indent=indent)
    second = json.dumps([{"options": ["--token", marker]}], indent=indent)
    clean = redact(f"Output: {data}\nNext: {second} done")
    assert marker not in clean and clean.count("[REDACTED]") == 2
    first, rest = clean.removeprefix("Output: ").split("\nNext: ")
    assert json.loads(json.loads(first)["data"]) == {"password": "[REDACTED]", "rows": 42}
    assert json.loads(rest.removesuffix(" done"))[0]["options"] == ["--token", "[REDACTED]"]
    assert marker not in redact('password={"opaque":"TEST-MARKER"}')
    assert marker not in redact('"password": "TEST-MARKER"')
    assert redact("Text {invalid} [1, 2] unchanged") == "Text {invalid} [1, 2] unchanged"
