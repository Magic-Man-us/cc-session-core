"""Explicitly reviewed Git edits for a matching clean receiver checkout."""

from __future__ import annotations

import subprocess
from pathlib import Path

from .replay.models import ReplayModel

_LIMIT = 1024 * 1024


def _git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    result = subprocess.run(
        ["git", "--literal-pathspecs", "-C", str(root), *args],
        input=data,
        check=False,
        capture_output=True,
    )
    if result.returncode:
        raise ValueError("Git could not verify this workspace or apply the complete patch")
    return result.stdout


def revision(root: Path) -> str:
    """Read the committed base of an explicitly selected checkout."""
    if not root.is_absolute() or not (root / ".git").exists():
        raise ValueError("Map the project to an absolute Git checkout root")
    return _git(root, "rev-parse", "--verify", "HEAD").decode().strip()


class Changes(ReplayModel):
    """The exact text patch to approve and the local paths left behind."""

    base: str
    patch: str
    omitted: tuple[str, ...]

    def review(self) -> str:
        """Show omissions and the unmasked diff before the user's decision."""
        omitted = ", ".join(map(repr, self.omitted)) or "none"
        return f"Omitted paths {omitted}\nUnmasked patch against {self.base}\n{self.patch}"


def changes(cwd: str | Path = ".") -> Changes:
    """Collect only modifications to existing tracked regular UTF-8 text files."""
    root = Path(cwd).expanduser().resolve()
    base = revision(root)
    status = _git(root, "status", "--porcelain=v1", "-z", "--ignored=matching", "--no-renames")
    patches: list[str] = []
    omitted: list[str] = []
    size = 0
    for entry in status.split(b"\0"):
        if not entry:
            continue
        name = entry[3:].decode("utf-8", "replace")
        path = root / name
        if (
            entry[:2] not in (b" M", b"M ", b"MM")
            or not path.is_file()
            or path.is_symlink()
            or path.stat().st_size > _LIMIT
            or name.encode() != entry[3:]
        ):
            omitted.append(name)
            continue
        diff = _git(
            root,
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            base,
            "--",
            name,
        )
        try:
            text = diff.decode()
        except UnicodeDecodeError:
            omitted.append(name)
            continue
        if (
            not text
            or "\n@@ " not in text
            or "\nold mode " in text
            or "\r" in text.replace("\r\n", "")
            or any(not ch.isprintable() and ch not in "\t\r\n" for ch in text)
        ):
            omitted.append(name)
            continue
        size += len(diff)
        if size > _LIMIT:
            raise ValueError("Workspace patch exceeds the 1 MiB limit")
        patches.append(text)
    return Changes(base=base, patch="".join(patches), omitted=tuple(omitted))


def apply_changes(root: Path, base: str, patch: str) -> None:
    """Check all edits before applying any, without staging or committing them."""
    if revision(root) != base or _git(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Workspace changes require a clean matching checkout")
    data = patch.encode()
    if not data or len(data) > _LIMIT or b"\0" in data:
        raise ValueError("Invalid workspace patch size or content")
    if _git(root, "apply", "--summary", data=data):
        raise ValueError("Only modifications to existing files are supported")
    stats = _git(root, "apply", "--numstat", "-z", data=data)
    for line in stats.split(b"\0"):
        if not line:
            continue
        added, removed, name = line.split(b"\t", 2)
        if not added.isdigit() or not removed.isdigit():
            raise ValueError("Binary patches are unsupported")
        path = name.decode()
        entry = _git(root, "ls-files", "--stage", "--", path)
        if not entry.startswith((b"100644 ", b"100755 ")):
            raise ValueError("Expected a tracked regular file")
    _git(root, "apply", "--check", data=data)
    _git(root, "apply", "--whitespace=nowarn", data=data)
