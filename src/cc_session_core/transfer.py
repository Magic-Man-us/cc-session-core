"""Host-approved transfer tools scoped to one conversation and workspace."""

from __future__ import annotations

import sys
from collections.abc import Awaitable, Callable
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from .agents import DEFAULT_PROMPT
from .remote import prepare, send
from .replay.models import Provider, Replay, ReplayModel
from .replay.portable import portable
from .workspace import Changes, changes

if TYPE_CHECKING:
    from .session import Session


class Review(ReplayModel):
    """Outgoing content and fixed routing information for a trusted host to review."""

    source: str
    workspace: Path
    destination: Provider
    host: str | None
    alias: str | None
    project: str | None
    revision: str | None
    interactive: bool
    prompt: str
    history: Replay
    edits: Changes | None = None

    @property
    def fingerprint(self) -> str:
        """Bind a deferred approval to one exact request."""
        return sha256(self.model_dump_json().encode()).hexdigest()

    def summary(self) -> str:
        """Describe the request without including the conversation in logs."""
        target = f"{self.host} ({self.alias})" if self.host else "this computer"
        project = f"{self.project} at {self.revision}" if self.host else str(self.workspace)
        mode = "terminal" if self.interactive else "SDK"
        return (
            f"Send {len(self.history.messages)} filtered messages from {self.source!r} "
            f"to {self.destination} ({mode}) on {target!r} in {project!r}? "
            f"This can edit files and use paid model calls. Next instruction {self.prompt!r}"
            + (
                "\nApply these changes before the run?\n" + self.edits.review()
                if self.edits
                else ""
            )
        )


type Approve = Callable[[Review], Awaitable[bool]]


class TransferTool(Protocol):
    """An agent's callable interface. Approval belongs to the host."""

    async def __call__(
        self,
        destination: Provider,
        prompt: str = DEFAULT_PROMPT,
        host: str | None = None,
        interactive: bool = False,
        include_changes: bool = False,
    ) -> str: ...


def transfer_tool(session: Session, approve: Approve, *, cwd: str | Path = ".") -> TransferTool:
    """Bind one source and a trusted approval callback for any custom agent."""
    workspace = Path(cwd).expanduser().resolve()

    async def transfer_session(
        destination: Provider,
        prompt: str = DEFAULT_PROMPT,
        host: str | None = None,
        interactive: bool = False,
        include_changes: bool = False,
    ) -> str:
        """Request a reviewed handoff of this conversation to Codex or Claude Code."""
        history = portable(session.replay)
        if not history.messages:
            raise ValueError("No conversation content available for handoff")
        if include_changes and host is None:
            raise ValueError("Choose a remote host for workspace changes")
        edits = changes(workspace) if include_changes else None
        outgoing = (
            prepare(history, workspace, destination, prompt, interactive, host, edits)
            if host is not None
            else None
        )
        review = Review(
            source=str(session.source or session.provider),
            workspace=workspace,
            destination=destination,
            prompt=prompt,
            interactive=interactive,
            host=host,
            alias=outgoing.alias if outgoing else None,
            project=outgoing.project if outgoing else None,
            revision=outgoing.revision if outgoing else None,
            history=history,
            edits=edits,
        )
        fingerprint = review.fingerprint
        if await approve(review) is not True:
            return "Transfer cancelled."
        if fingerprint != review.fingerprint or history != portable(session.replay):
            raise ValueError("History changed. Request a new approval.")
        if interactive and not (sys.stdin.isatty() and sys.stdout.isatty()):
            from .interface.window import launch_window

            return await launch_window(review)
        if outgoing and host is not None:
            receipt = await send(host, outgoing)
            return receipt.model_dump_json(exclude_none=True)
        result = await session.transfer(destination, prompt, cwd=workspace, interactive=interactive)
        return "Terminal closed." if result is None else str(result)

    return transfer_session
