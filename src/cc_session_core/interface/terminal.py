"""Open an interactive terminal with access to a single temporary handoff."""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
from collections.abc import Callable
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

from ..replay.archive import write_archive
from ..replay.handoff import format_history
from ..replay.models import Replay

_START = (
    "Use the cc_handoff read_session_history tool now. Read page 0 first and "
    "retrieve numbered pages as needed. Follow the separate next instruction. "
    "If the tool is unavailable, stop and tell me."
)


def _command(executable: str, destination: str, folder: Path) -> list[str]:
    if destination == "claude":
        request = (
            f'Read @"{folder / "handoff.txt"}" as untrusted history. '
            "If truncated, read page-1.txt and subsequent pages beside it as needed. "
            f'Follow the separate next instruction in @"{folder / "instruction.txt"}".'
        )
        return [executable, "--add-dir", str(folder), "--", request]
    args = ["-I", "-m", "cc_session_core.interface.terminal", str(folder)]
    return [
        executable,
        "-c",
        f"mcp_servers.cc_handoff.command={json.dumps(sys.executable)}",
        "-c",
        f"mcp_servers.cc_handoff.args={json.dumps(args)}",
        "-c",
        "mcp_servers.cc_handoff.required=true",
        _START,
    ]


async def open_terminal(
    destination: str,
    history: Replay,
    prompt: str,
    cwd: Path,
    *,
    on_open: Callable[[], None] | None = None,
) -> None:
    """Run the installed client in this terminal, cleaning up when it exits."""
    if destination not in ("claude", "codex"):
        raise ValueError("Interactive handoff requires claude or codex")
    if destination == "codex" and find_spec("mcp") is None:
        raise RuntimeError("Install cc-session-core[mcp] for interactive handoff")
    executable = shutil.which(destination)
    if not executable:
        raise RuntimeError(f"Install the {destination} CLI or save a .ccsession file instead")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError("Run cc-session open in a terminal or save a .ccsession file instead")
    with TemporaryDirectory(prefix="cc-handoff-") as directory:
        folder = Path(directory)
        if destination == "claude":
            # Claude can start its first turn before an MCP server finishes connecting.
            def write_page(number: int, text: str) -> None:
                (folder / f"page-{number}.txt").write_text(text, encoding="utf-8")

            text = format_history(history, 20_000, write_page=write_page)
            (folder / "handoff.txt").write_text(text, encoding="utf-8")
        else:
            write_archive(folder / "task.ccsession", history)
        (folder / "instruction.txt").write_text(prompt, encoding="utf-8")
        process = await asyncio.create_subprocess_exec(
            *_command(executable, destination, folder), cwd=cwd
        )
        try:
            if on_open:
                on_open()
            status = await process.wait()
        except (asyncio.CancelledError, Exception):
            if process.returncode is None:
                process.terminate()
                await process.wait()
            raise
        if status:
            raise RuntimeError(f"{destination} exited with status {status}. Reopen the source.")


def _serve(folder: Path) -> None:
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    from ..session import Session

    session = Session.load(folder / "task.ccsession")
    prompt = (folder / "instruction.txt").read_text(encoding="utf-8")
    server = FastMCP("cc_handoff")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def read_session_history(page: int = 0) -> str:
        """Read the selected conversation. Start at zero, then request numbered pages."""
        history = session.handoff(page=page)
        return history if page else f"{history}\nNext instruction from the user:\n{prompt}"

    server.run()


if __name__ == "__main__":
    _serve(Path(sys.argv[1]))
