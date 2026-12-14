"""Versioned, self-contained conversation files for offline handoff."""

from __future__ import annotations

import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import UUID, uuid4

from pydantic import ValidationError

from .models import Replay, ReplayModel
from .portable import portable

MAX_BYTES = 64 * 1024 * 1024


class _Payload(ReplayModel):
    version: Literal[1]
    transfer_id: UUID
    history: Replay

    def digest(self) -> str:
        data = json.dumps(self.model_dump(mode="json"), sort_keys=True, allow_nan=False)
        return sha256(data.encode()).hexdigest()


class _Archive(ReplayModel):
    payload: _Payload
    sha256: str


def _check_size(size: int) -> None:
    if size > MAX_BYTES:
        raise ValueError("Portable session exceeds the 64 MiB limit")


def pack(history: Replay) -> bytes:
    """Encode the active conversation without retaining the raw transcript."""
    filtered = portable(history)
    if not filtered.messages:
        raise ValueError("No conversation content available for handoff")
    payload = _Payload(version=1, transfer_id=uuid4(), history=filtered)
    data = _Archive(payload=payload, sha256=payload.digest()).model_dump_json().encode()
    _check_size(len(data))
    return data


def unpack(data: bytes) -> Replay:
    """Reject incompatible, altered or unfiltered history before exposing it."""
    _check_size(len(data))
    try:
        archive = _Archive.model_validate_json(data, strict=True)
    except ValidationError:
        raise ValueError("Invalid portable session or unsupported version") from None
    if archive.payload.digest() != archive.sha256:
        raise ValueError("Portable session checksum mismatch")
    history = archive.payload.history
    if not history.messages or portable(history) != history:
        raise ValueError("Expected filtered conversation history")
    return history


def read_archive(path: Path) -> Replay:
    """Load one bounded portable file, never interpreting it as JSONL."""
    with path.open("rb") as stream:
        return unpack(stream.read(MAX_BYTES + 1))


def write_archive(path: Path, history: Replay) -> Path:
    """Publish a complete, private file without replacing an existing path."""
    if path.suffix != ".ccsession":
        raise ValueError("Use a .ccsession filename for portable history")
    data = pack(history)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as stream:
        stream.write(data)
        stream.close()
        os.link(stream.name, path)
    return path
