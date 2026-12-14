"""Give stdio agent hosts a separate interactive window in their tmux session."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from ..remote import send
from ..transfer import Review


async def launch_window(review: Review) -> str:
    """Start a one-shot reader, passing only a private file path on the command line."""
    if not os.getenv("TMUX") or not shutil.which("tmux"):
        raise RuntimeError("Start the host in tmux or use cc-session open in your terminal")
    with TemporaryDirectory(prefix="cc-window-") as folder:
        path = Path(folder) / "review.json"
        path.write_text(review.model_dump_json(), encoding="utf-8")
        process = await asyncio.create_subprocess_exec(
            "tmux",
            "new-window",
            "-P",
            "-F",
            "#{window_id}",
            "-c",
            str(review.workspace),
            sys.executable,
            "-I",
            "-m",
            "cc_session_core.interface.window",
            str(path),
            review.fingerprint,
            stdout=asyncio.subprocess.PIPE,
        )
        output, _ = await process.communicate()
        if process.returncode:
            raise RuntimeError("Could not open a tmux window")
        for _ in range(100):
            if not path.exists():
                return f"Handoff accepted by tmux window {output.decode().strip()}."
            await asyncio.sleep(0.1)
        raise RuntimeError("Window startup unconfirmed. Check tmux before trying again.")


async def accept_window(path: Path, fingerprint: str) -> None:
    """Validate a single handoff and launch it in this interactive window."""
    from ..remote import prepare
    from .terminal import open_terminal

    review = Review.model_validate_json(path.read_bytes(), strict=True)
    if review.fingerprint != fingerprint or Path.cwd() != review.workspace:
        raise ValueError("Window request changed. Review again.")
    if review.host is not None:
        outgoing = prepare(
            review.history,
            review.workspace,
            review.destination,
            review.prompt,
            True,
            review.host,
            review.edits,
        )
        if (outgoing.alias, outgoing.project, outgoing.revision) != (
            review.alias,
            review.project,
            review.revision,
        ):
            raise ValueError("Window destination changed. Review again.")
        path.unlink()
        print(await send(review.host, outgoing))
    else:
        path.unlink()
        await open_terminal(review.destination, review.history, review.prompt, review.workspace)


if __name__ == "__main__":
    asyncio.run(accept_window(Path(sys.argv[1]), sys.argv[2]))
