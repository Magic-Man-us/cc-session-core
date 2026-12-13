"""Provider-neutral session discovery and conversation views."""

import os
from pathlib import Path
from unittest.mock import patch

import pytest

import cc_session_core.session as loaders
from cc_session_core import Session

ROLLOUT = Path(__file__).parent / "fixtures" / "codex_rollout.jsonl"


def test_codex_messages() -> None:
    """Hide reasoning, tool events and synthetic accounting records."""
    session = Session.load(ROLLOUT)
    assert session.model == "gpt-5.6-sol"
    assert [(m.role, m.text) for m in session.messages] == [
        ("user", "Implement the Codex parser."),
        ("assistant", "I will inspect the repository."),
        ("assistant", "Implemented and validated."),
    ]
    assert session.tools[0].result == "README.md\npyproject.toml"
    assert session.usage.total_tokens == session.cost_summary().total_tokens


def test_discover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Use modification times and defer parsing older sessions."""
    projects = tmp_path / "projects"
    projects.mkdir()
    old = projects / "a.jsonl"
    old.write_text('bad\n{"type":"ai-title","aiTitle":"Old","sessionId":"s1"}\n')
    os.utime(old, (1, 1))
    active = tmp_path / "sessions"
    active.mkdir()
    new = active / "b.jsonl"
    new.write_bytes(ROLLOUT.read_bytes())
    os.utime(new, (2, 2))
    archive = tmp_path / "archived_sessions"
    archive.mkdir()
    archived = archive / "c.jsonl"
    archived.write_bytes(ROLLOUT.read_bytes())
    (active / "empty.jsonl").touch()
    (active / "other.jsonl").write_text('{"type":"unrelated"}\n')
    monkeypatch.setattr(loaders, "DEFAULT_PROJECTS_ROOT", projects)
    monkeypatch.setattr(loaders, "DEFAULT_CODEX_SESSIONS_ROOT", active)
    monkeypatch.setattr(loaders, "DEFAULT_CODEX_ARCHIVED_SESSIONS_ROOT", archive)
    subagents = projects / "subagents"
    subagents.mkdir()
    (subagents / "agent.jsonl").write_bytes(old.read_bytes())
    os.utime(archived, (3, 3))
    os.utime(subagents / "agent.jsonl", (4, 4))
    assert Session.latest(strict=True).source == new
    assert Session.latest(provider="claude").source == old
    assert Session.latest(provider="codex", include_archived=True).source == archived
    assert [s.source for s in Session.discover()] == [new, old]
    assert [s.source for s in Session.discover(root=tmp_path)] == [
        subagents / "agent.jsonl",
        archived,
        new,
        old,
    ]
    with pytest.raises(ValueError, match="a.jsonl:1:"):
        Session.latest(provider="claude", strict=True)


def test_no_matches(tmp_path: Path) -> None:
    """An empty search is iterable and latest explains how to open a file."""
    assert list(Session.discover(root=tmp_path)) == []
    with pytest.raises(FileNotFoundError, match="Session.load"):
        Session.latest(root=tmp_path)


def test_project_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI and MCP choose the latest session in the requested working directory."""
    import json

    from cc_session_core.interface.cli import main
    from cc_session_core.interface.mcp import handoff_session

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(loaders, "DEFAULT_PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr(loaders, "DEFAULT_CODEX_SESSIONS_ROOT", tmp_path / "codex")
    for time, cwd, prompt in [(1, tmp_path, "continue here"), (2, tmp_path / "other", "unrelated")]:
        path = tmp_path / f"{time}.jsonl"
        path.write_text(
            json.dumps(
                {
                    "type": "user",
                    "uuid": "u1",
                    "sessionId": "s1",
                    "cwd": str(cwd),
                    "message": {"role": "user", "content": prompt},
                }
            )
        )
        os.utime(path, (time, time))
    assert main(["--handoff"]) == 0
    output = capsys.readouterr().out
    assert "continue here" in output and "unrelated" not in output
    assert handoff_session(provider="claude", project=str(tmp_path)) == output
    with pytest.raises(FileNotFoundError):
        handoff_session(project=str(tmp_path / "missing"))
    assert "Implement the Codex parser." in handoff_session(session=str(ROLLOUT))


@pytest.mark.parametrize("args", [[], ["--json"], ["--investigate"], ["--export", "text"]])
def test_cli_reads_selected_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    """Discovery and reporting share one read of the selected conversation."""
    from cc_session_core.interface.cli import main

    path = tmp_path / "session.jsonl"
    path.write_text(ROLLOUT.read_text().replace("/repo", str(tmp_path)))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(loaders, "DEFAULT_CODEX_SESSIONS_ROOT", tmp_path)
    monkeypatch.setattr(loaders, "DEFAULT_PROJECTS_ROOT", tmp_path / "missing")
    with patch.object(Path, "open", autospec=True, side_effect=Path.open) as opened:
        assert main(args) == 0
    assert sum(call.args[0] == path for call in opened.call_args_list) == 1


def test_session_id_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject ambiguous prefixes and literal glob characters across provider roots."""
    from cc_session_core import resolve_session_file

    projects, codex, archive = (tmp_path / name for name in ("projects", "codex", "archive"))
    for root in (projects, codex, archive):
        root.mkdir()
    monkeypatch.setattr(loaders, "DEFAULT_PROJECTS_ROOT", projects)
    monkeypatch.setattr(loaders, "DEFAULT_CODEX_SESSIONS_ROOT", codex)
    monkeypatch.setattr(loaders, "DEFAULT_CODEX_ARCHIVED_SESSIONS_ROOT", archive)
    short = projects / "019c.jsonl"
    short.touch()
    rollout = codex / "rollout-2026-07-25T14-00-00-019c0000-0000-7000-8000-000000000001.jsonl"
    rollout.write_bytes(ROLLOUT.read_bytes())
    assert resolve_session_file("019c") == short
    assert resolve_session_file("019c0") == rollout
    for invalid in ("", "*", "019?", "2026-07", "0000-7000", "../019c"):
        assert resolve_session_file(invalid) is None
    with pytest.raises(ValueError, match="Ambiguous"):
        resolve_session_file("019")
    renamed = codex / "rollout-2026-07-25T14-00-00-unrelated.jsonl"
    renamed.write_text(ROLLOUT.read_text().replace("019c0000", "019d0000"))
    assert resolve_session_file("019d") == renamed
    assert resolve_session_file("unrelated") is None
    copy = archive / "copy.jsonl"
    copy.write_bytes(ROLLOUT.read_bytes())
    with pytest.raises(ValueError, match="Ambiguous"):
        resolve_session_file("019c0000-0000-7000-8000-000000000001")
    assert resolve_session_file(str(copy)) == copy


def test_delayed_codex_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Discovery, ID resolution and MCP agree when metadata follows the turn context."""
    import json

    from cc_session_core.interface.mcp import handoff_session, list_sessions

    monkeypatch.setattr(loaders, "DEFAULT_CODEX_SESSIONS_ROOT", tmp_path)
    monkeypatch.setattr(loaders, "DEFAULT_PROJECTS_ROOT", tmp_path / "empty")
    monkeypatch.setattr(loaders, "DEFAULT_CODEX_ARCHIVED_SESSIONS_ROOT", tmp_path / "archive")
    rows = ROLLOUT.read_text().replace("/repo", str(tmp_path)).splitlines()
    meta = json.loads(rows[0])
    expected = meta["payload"]["session_id"]
    path = tmp_path / "renamed.jsonl"
    path.write_text("\n".join([rows[1], rows[0], *rows[2:]]))
    (info,) = list_sessions(project=str(tmp_path))
    assert info.id == expected
    assert handoff_session(session=info.id) == Session.load(path).handoff()
    assert loaders.resolve_session_file(expected[:12]) == path
    meta["payload"]["agent_path"] = "/root/worker"
    path.write_text("\n".join([rows[1], json.dumps(meta), *rows[2:]]))
    assert list_sessions(project=str(tmp_path)) == []
    assert Session.load(path).info().id == expected
