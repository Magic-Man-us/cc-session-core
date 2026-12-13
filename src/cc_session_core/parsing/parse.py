"""Boundary: validate transcript lines into typed records.

``iter_records`` is the line-by-line ``TypeAdapter`` boundary — it converts each
JSON line to the right ``Record`` model and translates any ``ValidationError``
into a typed ``ParseFailure`` carrying the file, line number, and raw line, so a
caller can decide whether to stop or collect coverage gaps.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from pathlib import Path

from pydantic import BaseModel, TypeAdapter, ValidationError

from ..models import RECORD_ADAPTER, Record
from ..transcript import TRANSCRIPT_RECORD_ADAPTER, TranscriptRecord
from ..types import SNAKE_CONFIG, ErrorText, FilePath, LineNumber


class ParseFailure(BaseModel):
    model_config = SNAKE_CONFIG

    file: FilePath
    line_number: LineNumber
    error: ErrorText
    raw: str


def parse_line(line: str) -> Record:
    """Validate one Claude Code transcript line (backward-compatible boundary)."""
    return RECORD_ADAPTER.validate_json(line)


def parse_transcript_line(line: str) -> TranscriptRecord:
    """Validate one Claude Code or Codex line through the shared provider union."""
    return TRANSCRIPT_RECORD_ADAPTER.validate_json(line)


def failure(
    file: str, line_number: int, exc: ValidationError, line: str, *, keep_raw: bool = False
) -> ParseFailure:
    """Fold a ``ValidationError`` into the typed carrier every line reader yields."""
    messages: list[str] = []
    for error in exc.errors():
        location = ".".join(map(str, error["loc"]))
        message = error["msg"]
        messages.append(f"{location}: {message}" if location else message)
    return ParseFailure(
        file=file,
        line_number=line_number,
        error="; ".join(messages),
        raw=line if keep_raw else line[:600],
    )


def _lines[T](
    lines: Iterable[str], filename: str, adapter: TypeAdapter[T], *, keep_raw: bool = False
) -> Iterator[T | ParseFailure]:
    for n, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            yield adapter.validate_json(line)
        except ValidationError as exc:
            yield failure(filename, n, exc, line, keep_raw=keep_raw)


def iter_records(path: Path) -> Iterator[Record | ParseFailure]:
    """Yield a typed record per line; a ParseFailure where validation fails."""
    with path.open(encoding="utf-8", errors="replace") as fh:
        yield from _lines(fh, path.name, RECORD_ADAPTER)


def iter_transcript_records(path: Path) -> Iterator[TranscriptRecord | ParseFailure]:
    """Yield typed Claude Code or Codex records through the shared union."""
    with path.open(encoding="utf-8", errors="replace") as fh:
        yield from _lines(fh, path.name, TRANSCRIPT_RECORD_ADAPTER)


def transcript_lines(
    lines: Iterable[str], filename: str
) -> Iterator[TranscriptRecord | ParseFailure]:
    """Parse a replay stream, retaining malformed lines for parent link recovery."""
    return _lines(lines, filename, TRANSCRIPT_RECORD_ADAPTER, keep_raw=True)
