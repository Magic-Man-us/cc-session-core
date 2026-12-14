"""Verify reviewed edits, omissions and clean checkout requirements."""

import asyncio
import io
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from cc_session_core import Session, remote
from cc_session_core.interface.cli import main
from cc_session_core.replay.portable import portable
from cc_session_core.transfer import Review, transfer_tool
from cc_session_core.workspace import apply_changes, changes

FIXTURE = Path(__file__).parent / "fixtures" / "codex_rollout.jsonl"


def _git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args])


@pytest.fixture
def pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Create distinct sender and receiver repos at a shared revision."""
    monkeypatch.setenv("HOME", str(tmp_path))
    src, dst = tmp_path / "sender", tmp_path / "receiver"
    src.mkdir()
    _git(src, "init", "-q")
    (src / "document").write_text("before\n")
    (src / "space name").write_text("before\n")
    (src / "image").write_bytes(b"original\0binary")
    (src / ".gitignore").write_text("ignored\n")
    _git(src, "add", ".")
    _git(src, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "base")
    _git(tmp_path, "clone", "-q", str(src), str(dst))
    config = tmp_path / ".config/cc-session/config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f'[hosts]\ndesktop = "office"\n[projects]\ndemo = "{src}"\n')
    (src / "document").write_text("staged\n")
    _git(src, "add", "document")
    (src / "space name").write_text("unstaged 🎉\n")
    (src / "image").write_bytes(b"changed\0binary")
    (src / "untracked").write_text("private untracked")
    (src / "ignored").write_text("private ignored")
    monkeypatch.chdir(src)
    return src, dst


def test_patch_roundtrip(pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    """Apply only reviewed tracked text edits before a single SDK call."""
    src, dst = pair
    edits = changes(src)
    assert set(edits.omitted) == {"ignored", "untracked", "image"}
    assert "staged" in edits.patch and "unstaged" in edits.patch
    request = remote.prepare(
        portable(Session.load(FIXTURE).replay), src, "claude", "go", False, "desktop", edits
    )
    data = request.model_dump_json().encode()
    assert b"untracked" not in data and b"ignored" not in data
    key = sha256(data).hexdigest()
    config = Path.home() / ".config/cc-session/config.toml"
    config.write_text(f'[projects]\ndemo = "{dst}"\n')

    async def run(*args: object) -> str:
        assert (dst / "document").read_text() == "staged\n"
        assert (dst / "space name").read_text() == "unstaged 🎉\n"
        return "done"

    runner = AsyncMock(side_effect=run)
    monkeypatch.setattr(remote, "run", runner)
    asyncio.run(remote.receive("deliver", key, data))
    assert not _git(dst, "status", "--porcelain")
    assert asyncio.run(remote.receive("start", key)).output == "done"
    assert asyncio.run(remote.receive("start", key)).status == "completed"
    runner.assert_awaited_once()
    assert not _git(dst, "diff", "--cached")
    assert (dst / "image").read_bytes() == b"original\0binary"
    assert not (dst / "untracked").exists()


@pytest.mark.parametrize("conflict", ["dirty", "wrong-base", "untracked", "bad-patch"])
def test_rejected_patch(pair: tuple[Path, Path], conflict: str) -> None:
    """An invalid second hunk or a changed destination leaves all files intact."""
    src, dst = pair
    edits = changes(src)
    if conflict == "dirty":
        (dst / "space name").write_text("local work")
    if conflict == "untracked":
        (dst / "local").write_text("mine")
    base = "0" * 40 if conflict == "wrong-base" else edits.base
    patch = edits.patch
    if conflict == "bad-patch":
        pos = patch.rindex("-before")
        patch = patch[:pos] + patch[pos:].replace("-before", "-other", 1)
    before = {p: p.read_bytes() for p in dst.iterdir() if p.is_file()}
    with pytest.raises(ValueError):
        apply_changes(dst, base, patch)
    assert before == {p: p.read_bytes() for p in dst.iterdir() if p.is_file()}


def test_recheck_approval(pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    """Never send a different patch after a host has reviewed changes."""
    src, _ = pair
    launch = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)

    async def approve(review: Review) -> bool:
        assert review.edits and "unstaged" in review.summary()
        (src / "document").write_text("changed after approval")
        return True

    tool = transfer_tool(Session.load(FIXTURE), approve)
    with pytest.raises(ValueError, match="approved patch"):
        asyncio.run(tool("claude", host="desktop", include_changes=True))
    launch.assert_not_awaited()


def test_review_cli(
    pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Require confirmation after printing the exact patch and all omissions."""
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))
    assert main(["transfer", "desktop", "--to", "claude", "--include-changes", str(FIXTURE)]) == 1
    output = capsys.readouterr().out
    assert changes(pair[0]).patch in output and "Omitted paths" in output
    assert "private ignored" not in output and "private untracked" not in output
