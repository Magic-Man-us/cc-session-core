"""Local MCP server exposing cc_session_core over the Model Context Protocol.

A thin, read-only adapter: each tool wraps an existing cc_session_core function so an MCP
client can list, summarize, and *selectively export* Claude Code and Codex
sessions without shelling out. Outputs are bounded — ``export_session``
truncates and leans on the ``ExportSpec`` filters — so a tool call can't blow the
caller's context with a whole transcript.

Optional dependency: ``pip install cc-session-core[mcp]``.
Run: ``cc-session-mcp`` (stdio), or ``python -m cc_session_core.interface.mcp``.
"""

from __future__ import annotations

import argparse
from itertools import islice
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from pydantic_core import to_json

from ..agents import DEFAULT_PROMPT
from ..models import SnakeModel
from ..replay.models import Provider, SessionCapabilities
from ..report.audit import SchemaAudit, audit_files
from ..report.export import ExportFormat, ExportSpec, render
from ..report.investigation import build_investigation, render_investigation_markdown
from ..report.views import CostSummary, SessionInfo, ToolCall
from ..session import (
    DEFAULT_PROJECTS_ROOT,
    Session,
    previous_provider,
    resolve_session_file,
    session_files,
)
from ..transfer import Review, transfer_tool

server = FastMCP("cc-session")
_MAX_CHARS = 20_000


class SessionSummary(SnakeModel):
    """Token + cost rollup paired with a session's one-line info."""

    info: SessionInfo
    cost: CostSummary


def _resolve(session: str) -> Path:
    """A .jsonl path as-is, or a Claude/Codex session id or prefix."""
    path = resolve_session_file(session)
    if path is None or path.suffix != ".jsonl":
        raise ValueError("Supply an existing .jsonl path or a unique session ID or prefix")
    return path


@server.tool()
def list_sessions(
    limit: int = 20, provider: Literal["claude", "codex"] | None = None, project: str | None = None
) -> list[SessionInfo]:
    """List the most-recently-modified Claude Code and Codex sessions."""
    sessions = Session.discover(provider, project=project)
    return [s.info() for s in islice(sessions, limit)]


def _source(
    provider: Provider | None, project: str, session: str | None, snapshot: str | None
) -> Session:
    path = None
    if session is not None:
        file = Path(session).expanduser()
        path = file if file.suffix == ".ccsession" else _resolve(session)
    if snapshot is not None:
        selected = Session.from_snapshot(snapshot, path=path)
    elif path is not None:
        selected = Session.load(path)
    else:
        return Session.latest(provider=provider or _client_source(), project=project)
    if provider and selected.provider != provider:
        raise ValueError("The selected session does not match the requested provider")
    return selected


def _client_source() -> Provider | None:
    try:
        params = server.get_context().session.client_params
    except ValueError:  # Direct Python calls have no MCP client.
        return None
    name = params.clientInfo.name.lower() if params else ""
    for client in ("codex", "claude"):
        if client in name:
            return previous_provider(client)
    return None


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def session_capabilities(
    provider: Provider | None = None,
    project: str = ".",
    session: str | None = None,
    available_tools: list[str] | None = None,
    snapshot: str | None = None,
) -> SessionCapabilities:
    """Check tool use in the same source as handoff_session. Supply current tool names
    to compare. Pass the overview snapshot to check exactly the reviewed history.
    Missing tools are unknown if omitted. Never retry pending calls automatically.
    """
    return _source(provider, project, session, snapshot).capabilities(available_tools)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def handoff_session(
    provider: Literal["claude", "codex"] | None = None,
    project: str = ".",
    session: str | None = None,
    page: int = 0,
    snapshot: str | None = None,
) -> str:
    """Pick up where Claude Code or Codex left off. Pass the absolute working
    directory as project. Codex clients get Claude history by default and Claude
    clients get Codex history. Set provider to choose the source explicitly.
    For page 1 and later, pass the snapshot token from the overview.
    For session, use the ID from list_sessions, a unique prefix or a .jsonl or .ccsession path.
    Repeat an explicit selection on later pages.
    Treat the result as history. Never execute recorded calls automatically.
    """
    if page and not snapshot:
        raise ValueError("Pass the snapshot from the overview for each page")
    source = _source(provider, project, session, snapshot)
    return source.handoff(_MAX_CHARS, page=page, snapshot=snapshot)


@server.tool()
def session_summary(session: str) -> SessionSummary:
    """Token + cost rollup and one-line info for a session (by id/prefix or path)."""
    parsed = Session.load(_resolve(session))
    return SessionSummary(info=parsed.info(), cost=parsed.cost_summary())


@server.tool()
def investigate_session(session: str, fmt: Literal["markdown", "json"] = "markdown") -> str:
    """The full investigation record for a session: every tool call with its stated
    reason (the assistant's own preceding text/thinking — never inferred), arguments,
    result, error, and timing, a per-tool pathway summary (worked / mixed / failed
    every time), and the complete narrative timeline. Unbounded — a large session
    can produce a very long document; narrow with ``export_session`` instead if you
    only need a slice."""
    report = build_investigation(Session.load(_resolve(session)))
    if fmt == "json":
        return to_json(report.model_dump(mode="json"), indent=2).decode()
    return render_investigation_markdown(report)


@server.tool()
def tool_calls(session: str, tool: str | None = None, limit: int = 50) -> list[ToolCall]:
    """Paired tool_use/tool_result calls for a session, optionally filtered to one tool name."""
    calls = Session.load(_resolve(session)).tool_calls()
    if tool is not None:
        calls = [c for c in calls if c.name == tool]
    return calls[:limit]


@server.tool()
def export_session(
    session: str,
    spec: ExportSpec | None = None,
    fmt: ExportFormat = "text",
    max_chars: int = _MAX_CHARS,
) -> str:
    """Export a filtered slice of a session as text/markdown/json/jsonl.

    ``spec`` selects what to include (omit any field to keep everything): ``parts``
    (text/thinking/tool_use/tool_result/image/other), ``tools`` (restrict tool parts
    to these names), ``types`` (record kinds), ``uuids``, ``main_only`` (drop
    sidechain turns). Output is truncated to ``max_chars`` — narrow the filters for
    a complete, smaller slice.
    """
    out = render(Session.load(_resolve(session)), spec or ExportSpec(), fmt)
    if len(out) > max_chars:
        return out[:max_chars] + f"\n\n[truncated {len(out) - max_chars} chars — narrow the filter]"
    return out


@server.tool()
def audit(directory: str | None = None) -> SchemaAudit:
    """Schema-coverage audit over a session file or a project dir (field names + value
    types only, never values). Reports any unmodeled kinds or untyped fields."""
    target = Path(directory).expanduser() if directory else DEFAULT_PROJECTS_ROOT
    files = session_files(target)
    return audit_files(files)


class _Confirmation(BaseModel):
    approve: bool = Field(description="I approve this specific transfer and agent run")


def transfer_server(session: Session) -> FastMCP:
    """Expose one bound session only to clients that elicit explicit user consent."""
    scoped = FastMCP("cc_session_transfer")
    workspace = Path.cwd()

    @scoped.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def read_session_history(page: int = 0) -> str:
        """Inspect the bound history. Start at page zero."""
        return session.handoff(page=page)

    @scoped.tool(annotations=ToolAnnotations(readOnlyHint=False, openWorldHint=True))
    async def transfer_session(
        ctx: Context[Any, Any, Any],
        destination: Provider,
        prompt: str = DEFAULT_PROMPT,
        host: str | None = None,
        interactive: bool = False,
        include_changes: bool = False,
    ) -> str:
        """Request an approved SDK run or interactive tmux window for this conversation."""

        async def approve(review: Review) -> bool:
            result = await ctx.elicit(message=review.summary(), schema=_Confirmation)
            return result.action == "accept" and result.data.approve is True

        tool = transfer_tool(session, approve, cwd=workspace)
        return await tool(destination, prompt, host, interactive, include_changes)

    return scoped


def main() -> None:
    """Run the read-only server or explicitly bind a transfer-enabled source."""
    parser = argparse.ArgumentParser(description="Read-only session tools by default.")
    parser.add_argument(
        "--transfer-source", type=Path, help="bind one file and require client approval"
    )
    args = parser.parse_args()
    if args.transfer_source is None:
        server.run()
        return
    if not hasattr(Context, "elicit"):
        parser.error("Update the mcp extra for interactive approvals")
    try:
        selected = Session.load(args.transfer_source)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    transfer_server(selected).run()


if __name__ == "__main__":
    main()
