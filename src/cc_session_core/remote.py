"""Transfer one reviewed conversation over the user's configured SSH connection."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import sys
import tomllib
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError

from .agents import run
from .replay.archive import MAX_BYTES
from .replay.models import Provider, Replay, ReplayModel
from .replay.portable import portable
from .workspace import Changes, apply_changes, changes, revision


class _Config(ReplayModel):
    hosts: dict[str, str] = Field(default_factory=dict)
    projects: dict[str, Path]


def _config() -> _Config:
    path = Path.home() / ".config/cc-session/config.toml"
    try:
        return _Config.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        raise ValueError(f"Configure [projects] and [hosts] in {path}") from None


def _alias(host: str) -> str:
    alias = _config().hosts.get(host, "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", alias):
        raise ValueError("Choose a configured SSH alias from [hosts]")
    return alias


class Transfer(ReplayModel):
    """Immutable request sent to a configured receiver. Its digest identifies retries."""

    version: Literal[1]
    alias: str
    project: str
    revision: str
    destination: Provider
    interactive: bool
    prompt: str
    history: Replay
    patch: str | None = None

    def workspace(self) -> Path:
        """Resolve the receiver's own mapping and verify its current revision."""
        path = _config().projects.get(self.project)
        if path is None:
            raise ValueError("Receiver has no matching project mapping")
        workspace = path.expanduser()
        if revision(workspace) != self.revision:
            raise ValueError("Project revision mismatch. Check both checkouts before retrying.")
        return workspace.resolve()


class Receipt(ReplayModel):
    """Persistent status of a handoff on the receiving computer."""

    transfer_id: str
    destination: Provider | None = None
    recovery: str | None = None
    output: str | None = None
    status: Literal["delivered", "starting", "opened", "completed", "uncertain", "forgotten"]


def prepare(
    history: Replay,
    cwd: Path,
    destination: Provider,
    prompt: str,
    interactive: bool,
    host: str,
    edits: Changes | None = None,
) -> Transfer:
    """Pin the source workspace and active conversation before approval."""
    matches = [
        key
        for key, path in _config().projects.items()
        if path.expanduser().is_absolute() and path.expanduser().resolve() == cwd
    ]
    if len(matches) != 1:
        raise ValueError("Map this checkout exactly once in [projects]")
    if not history.messages:
        raise ValueError("No conversation content available for handoff")
    base = revision(cwd)
    if edits and (edits.base != base or not edits.patch):
        raise ValueError("No eligible edits against this revision. Review the changes again.")
    return Transfer(
        version=1,
        alias=_alias(host),
        project=matches[0],
        revision=base,
        patch=edits.patch if edits else None,
        destination=destination,
        interactive=interactive,
        prompt=prompt,
        history=history,
    )


def _decode(data: bytes, key: str) -> Transfer:
    if len(data) > MAX_BYTES or sha256(data).hexdigest() != key:
        raise ValueError("Incomplete, oversized or altered transfer")
    try:
        request = Transfer.model_validate_json(data, strict=True)
    except ValidationError:
        raise ValueError("Invalid transfer or incompatible receiver version") from None
    if not request.history.messages or request.history != portable(request.history):
        raise ValueError("Expected filtered conversation history")
    return request


def _database() -> sqlite3.Connection:
    root = Path.home() / ".local/share/cc-session"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(root / "transfers.sqlite3")
    db.execute("PRAGMA secure_delete=ON")
    db.execute("CREATE TABLE IF NOT EXISTS transfers (id TEXT PRIMARY KEY,status TEXT,data BLOB)")
    return db


def _receipt(db: sqlite3.Connection, key: str) -> Receipt:
    row = db.execute("SELECT status,data FROM transfers WHERE id=?", (key,)).fetchone()
    if not row:
        raise ValueError("No matching transfer on this receiver")
    status, data = row
    recovery = None
    if status == "delivered":
        recovery = "Repeat the identical transfer to start it."
    elif status in ("starting", "opened", "uncertain"):
        recovery = "Check the receiving agent and workspace before starting another run."
    return Receipt(
        transfer_id=key,
        status=status,
        recovery=recovery,
        destination=json.loads(data)["destination"] if data else None,
    )


def _check_id(key: str) -> None:
    if not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("Use the full transfer ID")


async def receive(action: str, key: str, data: bytes = b"") -> Receipt:
    """Store validated input or claim exactly one launch on this computer."""
    _check_id(key)
    output = None
    with closing(_database()) as db:
        if action == "deliver":
            request = _decode(data, key)
            with db:
                if not db.execute("SELECT 1 FROM transfers WHERE id=?", (key,)).fetchone():
                    request.workspace()
                    db.execute(
                        "INSERT OR IGNORE INTO transfers VALUES (?, 'delivered', ?)", (key, data)
                    )
        elif action == "forget":
            with db:
                db.execute(
                    "UPDATE transfers SET data=NULL,status='forgotten' WHERE id=?",
                    (key,),
                )
        elif action == "start":
            with db:
                row = db.execute(
                    "SELECT data FROM transfers WHERE id=? AND status='delivered'", (key,)
                ).fetchone()
                if not row:
                    return _receipt(db, key)
                request = _decode(row[0], key)
                workspace = request.workspace()
                claimed = db.execute(
                    "UPDATE transfers SET status='starting' WHERE id=? AND status='delivered'",
                    (key,),
                )
                if not claimed.rowcount:
                    return _receipt(db, key)
            status = "uncertain"
            try:
                if request.patch is not None:
                    apply_changes(workspace, request.revision, request.patch)
                workspace_note = (
                    "The reviewed tracked edits have been applied. Other changes stayed behind."
                    if request.patch
                    else "No workspace edits were transferred."
                )
                prompt = (
                    f"{workspace_note} Verify available tools and pending work before acting.\n"
                    f"{request.prompt}"
                )
                if request.interactive:
                    from .interface.terminal import open_terminal

                    def opened() -> None:
                        with db:
                            db.execute(
                                "UPDATE transfers SET status='opened' "
                                "WHERE id=? AND status='starting'",
                                (key,),
                            )

                    await open_terminal(
                        request.destination,
                        request.history,
                        prompt,
                        workspace,
                        on_open=opened,
                    )
                else:
                    output = await run(
                        request.destination, request.history, prompt, workspace, None
                    )
                status = "completed"
            finally:
                with db:
                    db.execute(
                        "UPDATE transfers SET status=? WHERE id=? AND status!='forgotten'",
                        (status, key),
                    )
        elif action != "status":
            raise ValueError("Unknown receiver operation")
        return _receipt(db, key).model_copy(update={"output": output})


def _ssh(alias: str, action: str, key: str, tty: bool = False) -> list[str]:
    _check_id(key)
    return [
        "ssh",
        "-t" if tty else "-T",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oConnectTimeout=10",
        "--",
        alias,
        "cc-session",
        "receive",
        action,
        key,
    ]


async def _exchange(alias: str, action: str, key: str, data: bytes = b"") -> Receipt:
    process = await asyncio.create_subprocess_exec(
        *_ssh(alias, action, key), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
    )
    try:
        output, _ = await asyncio.wait_for(
            process.communicate(data), timeout=None if action == "start" else 90
        )
    except (TimeoutError, asyncio.CancelledError) as exc:
        if process.returncode is None:
            process.kill()
            await process.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise RuntimeError(f"SSH timed out. Check receipt {key} before retrying.") from None
    if not process.returncode:
        try:
            receipt = Receipt.model_validate_json(output)
            if receipt.transfer_id == key:
                return receipt
        except ValidationError:
            pass
    raise RuntimeError(f"Check SSH and the remote cc-session installation. Transfer ID {key}")


async def receipt(host: str, key: str, *, forget: bool = False) -> Receipt:
    """Check the remote status or discard retained history, keeping a retry marker."""
    return await _exchange(_alias(host), "forget" if forget else "status", key)


async def send(host: str, request: Transfer) -> Receipt:
    """Send a host-approved request over SSH. A retry never reclaims a started run."""
    alias = _alias(host)
    if request.interactive and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError("Interactive SSH requires a terminal")
    if alias != request.alias:
        raise ValueError("Destination changed. Review the transfer again.")
    workspace = request.workspace()
    if request.patch is not None and request.patch != changes(workspace).patch:
        raise ValueError("Workspace changes differ from the approved patch. Review again.")
    excluded = {"patch"} if request.patch is None else None
    data = request.model_dump_json(exclude=excluded).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("Transfer exceeds the 64 MiB limit")
    key = sha256(data).hexdigest()
    delivered = await _exchange(alias, "deliver", key, data)
    if delivered.status != "delivered":
        return delivered
    if not request.interactive:
        return await _exchange(alias, "start", key)
    process = await asyncio.create_subprocess_exec(*_ssh(alias, "start", key, True))
    if await process.wait():
        raise RuntimeError(f"Launch unconfirmed. Check cc-session receipt {host} {key}")
    return await _exchange(alias, "status", key)
