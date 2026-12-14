"""Exercise the SSH handoff protocol without requiring an SSH account in CI."""

import asyncio
import io
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from cc_session_core import Session, remote
from cc_session_core.interface.cli import main
from cc_session_core.replay.portable import portable

FIXTURE = Path(__file__).parent / "fixtures" / "codex_rollout.jsonl"


def _commit(path: Path, message: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=test@example.org",
            "commit",
            "--allow-empty",
            "-qm",
            message,
        ],
        check=True,
    )


@pytest.fixture
def request_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> remote.Transfer:
    """Map an isolated checkout in a temporary home."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)
    _commit(tmp_path, "first")
    config = tmp_path / ".config/cc-session/config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f'[hosts]\ndesktop = "office"\n[projects]\ndemo = "{tmp_path}"\n')
    return remote.prepare(
        portable(Session.load(FIXTURE).replay), tmp_path, "claude", "review", False, "desktop"
    )


def test_concurrent_retry(request_data: remote.Transfer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Claim one run even if another request arrives before it completes."""
    data = request_data.model_dump_json().encode()
    key = sha256(data).hexdigest()
    started = asyncio.Event()
    release = asyncio.Event()

    async def run(*args: object) -> str:
        assert not started.is_set()
        started.set()
        await release.wait()
        return "done"

    monkeypatch.setattr(remote, "run", run)

    async def check() -> None:
        delivered = await remote.receive("deliver", key, data)
        assert delivered.status == "delivered" and delivered.destination == "claude"
        assert delivered.recovery
        task = asyncio.create_task(remote.receive("start", key))
        await asyncio.wait_for(started.wait(), 5)
        assert (await remote.receive("start", key)).status == "starting"
        assert (await remote.receive("deliver", key, data)).status == "starting"
        release.set()
        result = await task
        assert result.status == "completed" and result.output == "done"
        assert (await remote.receive("status", key)).output is None
        assert (await remote.receive("start", key)).status == "completed"
        assert (await remote.receive("forget", key)).status == "forgotten"
        assert (await remote.receive("deliver", key, data)).status == "forgotten"
        assert (await remote.receive("start", key)).status == "forgotten"

    asyncio.run(check())


def test_incomplete_or_incompatible(request_data: remote.Transfer) -> None:
    """Invalid payloads never create a runnable receipt."""
    data = request_data.model_dump_json().encode()
    key = sha256(data).hexdigest()
    with pytest.raises(ValueError, match="Incomplete"):
        asyncio.run(remote.receive("deliver", key, data[:-1]))
    with pytest.raises(ValueError, match="No matching"):
        asyncio.run(remote.receive("status", key))
    old = data.replace(b'"version":1', b'"version":0')
    with pytest.raises(ValueError, match="incompatible"):
        asyncio.run(remote.receive("deliver", sha256(old).hexdigest(), old))


def test_mismatch(request_data: remote.Transfer, tmp_path: Path) -> None:
    """Verify the destination at delivery and again just before launching."""
    data = request_data.model_dump_json().encode()
    key = sha256(data).hexdigest()
    asyncio.run(remote.receive("deliver", key, data))
    _commit(tmp_path, "other revision")
    with pytest.raises(ValueError, match="revision mismatch"):
        asyncio.run(remote.receive("start", key))
    other = data.replace(b"review", b"finish")
    with pytest.raises(ValueError, match="revision mismatch"):
        asyncio.run(remote.receive("deliver", sha256(other).hexdigest(), other))


def test_failed_launch(request_data: remote.Transfer, monkeypatch: pytest.MonkeyPatch) -> None:
    """An interruption after claiming a request must not cause automatic replay."""
    run = AsyncMock(side_effect=RuntimeError("interrupted"))
    monkeypatch.setattr(remote, "run", run)
    data = request_data.model_dump_json().encode()
    key = sha256(data).hexdigest()
    asyncio.run(remote.receive("deliver", key, data))
    with pytest.raises(RuntimeError, match="interrupted"):
        asyncio.run(remote.receive("start", key))
    assert asyncio.run(remote.receive("start", key)).status == "uncertain"
    run.assert_awaited_once()


def test_cancel(request_data: remote.Transfer, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unanswered confirmation never makes a connection."""
    send = AsyncMock()
    monkeypatch.setattr(remote, "send", send)
    monkeypatch.setattr(sys, "stdin", io.StringIO("review\n\n"))
    assert main(["transfer", "desktop", str(FIXTURE), "--to", request_data.destination]) == 1
    send.assert_not_awaited()


def test_offline(request_data: remote.Transfer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Surface transport failure and keep history and the next request off argv."""
    launch = AsyncMock(
        return_value=Mock(returncode=255, communicate=AsyncMock(return_value=(b"", b"")))
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with pytest.raises(RuntimeError, match="Check SSH"):
        asyncio.run(Session.load(FIXTURE).transfer("claude", request_data.prompt, host="desktop"))
    assert launch.await_args
    args = launch.await_args.args
    assert "office" in args and "deliver" in args
    assert "review" not in str(args) and "Implement" not in str(args)
    with pytest.raises(ValueError, match="configured SSH"):
        asyncio.run(remote.receipt("-oProxyCommand=invalid", "0" * 64))
    with pytest.raises(ValueError, match="full transfer ID"):
        asyncio.run(remote.receipt("desktop", "$HOME"))
    launch.assert_awaited_once()


def test_opened_receipt(request_data: remote.Transfer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Report the opened state during an interactive run and completed on exit."""
    from collections.abc import Callable

    data = request_data.model_copy(update={"interactive": True}).model_dump_json().encode()
    key = sha256(data).hexdigest()

    async def terminal(*args: object, on_open: Callable[[], None]) -> None:
        on_open()
        assert (await remote.receive("status", key)).status == "opened"

    monkeypatch.setattr("cc_session_core.interface.terminal.open_terminal", terminal)
    asyncio.run(remote.receive("deliver", key, data))
    assert asyncio.run(remote.receive("start", key)).status == "completed"


def test_changed_target(request_data: remote.Transfer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject a changed alias before the first connection."""
    launch = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    changed = request_data.model_copy(update={"alias": "other"})
    with pytest.raises(ValueError, match="Destination changed"):
        asyncio.run(remote.send("desktop", changed))
    launch.assert_not_called()
