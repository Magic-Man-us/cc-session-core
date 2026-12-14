"""Real scoped MCP reads and offline launch contracts for both terminals."""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

from cc_session_core import Session
from cc_session_core.interface.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "codex_rollout.jsonl"


@pytest.mark.parametrize("destination", ["claude", "codex"])
def test_interactive_client(
    destination: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Connect to the actual server using the configuration given to each client."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("shutil.which", Mock(return_value=f"/usr/bin/{destination}"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    folders: list[Path] = []

    async def launch(*args: str, cwd: Path) -> Mock:
        assert cwd == tmp_path
        assert "Implement the Codex parser" not in str(args)
        assert "next request" not in str(args)
        assert args[0] == f"/usr/bin/{destination}"
        if destination == "claude":
            assert args[1] == "--add-dir"
            folder = Path(args[2])
            folders.append(folder)
            assert "Implement the Codex parser" in (folder / "handoff.txt").read_text()
            assert (folder / "instruction.txt").read_text() == "next request"
            return Mock(wait=AsyncMock(return_value=0))
        assert "mcp_servers.cc_handoff.required=true" in args
        config = {
            "command": json.loads(args[2].split("=", 1)[1]),
            "args": json.loads(args[4].split("=", 1)[1]),
        }
        folder = Path(config["args"][-1])
        folders.append(folder)
        params = StdioServerParameters(**config)
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            assert [t.name for t in (await client.list_tools()).tools] == ["read_session_history"]
            for page in (0, 1):
                result = await client.call_tool("read_session_history", {"page": page})
                assert not result.isError
                block = result.content[0]
                assert isinstance(block, TextContent)
                assert "Implement the Codex parser" in block.text
                assert ("next request" in block.text) == (page == 0)
        return Mock(wait=AsyncMock(return_value=0))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    assert main(["open", destination, str(FIXTURE), "--prompt", "next request"]) == 0
    assert len(folders) == 1 and not folders[0].exists()


def test_missing_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """No SDK fallback when the user asked for an interactive shell."""
    session = Session.load(FIXTURE)
    monkeypatch.setattr("shutil.which", Mock(return_value=None))
    with pytest.raises(RuntimeError, match="Install the claude CLI"):
        asyncio.run(session.transfer("claude", interactive=True))
    with pytest.raises(ValueError, match="SDK options"):
        asyncio.run(session.transfer("codex", interactive=True, max_chars=1024))


def test_claude_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The directory contains all text in order even after overview truncation."""
    source = tmp_path / "large.jsonl"
    text = "first " + "long " * 10000 + "last"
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
    monkeypatch.setattr("shutil.which", Mock(return_value="/usr/bin/claude"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    async def launch(*args: str, cwd: Path) -> Mock:
        folder = Path(args[2])
        assert "pages 1 through 3" in (folder / "handoff.txt").read_text()
        body = "".join((folder / f"page-{n}.txt").read_text() for n in range(1, 4))
        assert body == f"prompt: {text}\n"
        return Mock(wait=AsyncMock(return_value=1))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with pytest.raises(RuntimeError, match="exited with status 1"):
        asyncio.run(Session.load(source).transfer("claude", interactive=True))
