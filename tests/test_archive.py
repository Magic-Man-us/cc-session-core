"""Offline portability, integrity checks and CLI handoffs."""

import asyncio
import json
import os
from hashlib import sha256
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from cc_session_core import Session
from cc_session_core.interface.cli import main
from cc_session_core.interface.mcp import handoff_session, session_capabilities
from cc_session_core.replay import archive

FIXTURE = Path(__file__).parent / "fixtures" / "codex_rollout.jsonl"


@pytest.fixture(params=["claude", "codex"])
def original(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    """Supply a real JSONL source for each provider in an isolated workspace."""
    path = tmp_path / "original.jsonl"
    if request.param == "codex":
        path.write_bytes(FIXTURE.read_bytes())
    else:
        prompt = {"role": "user", "content": "Finish the tests. password=private-example"}
        content = [
            {"type": "thinking", "thinking": "private thought", "signature": "sig"},
            {"type": "text", "text": "Checking tests"},
            {"type": "tool_use", "id": "a", "name": "Read", "input": {"file_path": "test.py"}},
        ]
        answer = {
            "type": "message",
            "role": "assistant",
            "id": "m1",
            "model": "claude-test",
            "content": content,
            "usage": {"input_tokens": 4, "output_tokens": 2},
        }
        path.write_text(
            json.dumps({"type": "user", "uuid": "u", "message": prompt})
            + "\n"
            + json.dumps({"type": "assistant", "uuid": "a", "parentUuid": "u", "message": answer})
        )
    return path


def test_roundtrip(original: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Recover every filtered part after removing the original source."""
    session = Session.load(original)
    expected = asyncio.run(session.export("replay"))
    output = tmp_path / "handoff.ccsession"
    assert asyncio.run(session.save(output)) == output
    original.unlink()
    if os.name == "posix":
        assert output.stat().st_mode & 0o077 == 0
    for omitted in ["private-example", "private thought", "/repo", str(tmp_path)]:
        assert omitted not in output.read_text()
    restored = Session.load(output)
    assert restored.provider == session.provider
    assert restored.replay == expected
    assert restored.capabilities() == session.capabilities()
    assert restored.capabilities().used_tools
    assert restored.messages and restored.title == restored.messages[0].text
    assert restored.tools and restored.tools[0].name in restored.capabilities().used_tools
    assert handoff_session(session=str(output)) == restored.handoff()
    assert session_capabilities(session=str(output)) == restored.capabilities()
    if session.provider == "claude":
        assert restored.capabilities().pending_tools == ("Read",)
    assert asyncio.run(restored.export("pydantic_ai"))
    with pytest.raises(ValueError, match="local transcript"):
        asyncio.run(restored.export("pax"))
    destination = "claude" if session.provider == "codex" else "codex"
    run = AsyncMock(return_value="done")
    monkeypatch.setattr(f"cc_session_core.agents._{destination}", run)
    assert asyncio.run(restored.continue_with(destination, "Next")) == "done"
    assert run.await_args and "Next" in run.await_args.args[0]


def test_cli_roundtrip(original: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Preview and page a saved file through the same CLI after moving it."""
    path = tmp_path / "saved.ccsession"
    assert main(["save", str(path), str(original)]) == 0
    original.unlink()
    moved = str(path.rename(tmp_path / "new name.ccsession"))
    assert main([moved]) == 0
    preview = capsys.readouterr().out
    token = preview.split("Snapshot ")[1].splitlines()[0]
    assert main([moved, "--handoff", "--page", "1", "--snapshot", token]) == 0
    assert "History page 1/" in capsys.readouterr().out
    assert main([moved, "--capabilities", "--snapshot", token]) == 0
    assert json.loads(capsys.readouterr().out)["used_tools"]
    with pytest.raises(SystemExit):
        main([moved, "--export", "jsonl"])


def test_no_overwrite(tmp_path: Path) -> None:
    """Refuse an existing target or an extension that would bypass the reader."""
    session = Session.load(FIXTURE)
    path = tmp_path / "before.ccsession"
    path.write_text("untouched")
    with pytest.raises(FileExistsError):
        asyncio.run(session.save(path))
    assert path.read_text() == "untouched"
    with pytest.raises(ValueError, match="ccsession"):
        asyncio.run(session.save(tmp_path / "wrong.jsonl"))
    assert list(tmp_path.iterdir()) == [path]


def test_invalid_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail closed on invalid data, including a valid JSONL file renamed as portable."""
    path = tmp_path / "bad.ccsession"
    data = archive.pack(Session.load(FIXTURE).replay)
    for invalid in (
        data[:-1],
        FIXTURE.read_bytes(),
        data.replace(b'"version":1', b'"version":2'),
        data.replace(b"Implement", b"Forget"),
    ):
        path.write_bytes(invalid)
        with pytest.raises(ValueError, match="Invalid portable|checksum"):
            Session.load(path)
    monkeypatch.setattr(archive, "MAX_BYTES", 100)
    with pytest.raises(ValueError, match="limit"):
        Session.load(path)
    with pytest.raises(ValueError, match="limit"):
        archive.pack(Session.load(FIXTURE).replay)


def test_reject_unfiltered_content() -> None:
    """A recomputed checksum cannot make hidden history portable."""
    record = json.loads(archive.pack(Session.load(FIXTURE).replay))
    payload = record["payload"]
    payload["history"]["messages"][0]["parts"].append({"kind": "context", "text": "internal"})
    record["sha256"] = sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    with pytest.raises(ValueError, match="filtered"):
        archive.unpack(json.dumps(record).encode())


def test_large_history(tmp_path: Path) -> None:
    """The preview budget never truncates the saved conversation."""
    text = "earliest" + " conversation " * 4000 + "latest"
    source = tmp_path / "large.jsonl"
    source.write_text(
        json.dumps(
            {
                "type": "user",
                "uuid": "u",
                "message": {
                    "role": "user",
                    "content": text,
                },
            }
        )
    )
    output = asyncio.run(Session.load(source).save(tmp_path / "large.ccsession"))
    restored = Session.load(output)
    assert "History truncated" in restored.handoff()
    assert restored.messages[0].text == text


def test_transfer_callable(original: Path, tmp_path: Path) -> None:
    """Protect custom runners with a local budget, then pass through their result."""
    from pydantic_ai.messages import ModelMessage

    path = asyncio.run(Session.load(original).save(tmp_path / "review.ccsession"))
    session = Session.load(path)
    received: list[ModelMessage] = []

    async def review(prompt: str, *, message_history: list[ModelMessage]) -> dict[str, str]:
        received.extend(message_history)
        return {"prompt": prompt}

    with pytest.raises(ValueError, match="History needs"):
        asyncio.run(session.transfer(review, max_chars=1))
    assert not received
    assert asyncio.run(session.transfer(review, "check")) == {"prompt": "check"}
    assert received == asyncio.run(session.export("pydantic_ai"))
    assert "private-example" not in str(received)
    with pytest.raises(ValueError, match="workspace"):
        asyncio.run(session.transfer("codex", cwd=tmp_path / "absent"))
