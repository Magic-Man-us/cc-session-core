"""Command-line entry point: render a transcript file or project directory."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from itertools import islice
from pathlib import Path

from pydantic import ValidationError
from pydantic_core import to_json

from .. import types as t
from ..agents import DEFAULT_PROMPT
from ..models import SnakeModel
from ..report.audit import audit_files, format_audit
from ..report.export import ExportSpec, export, render
from ..report.investigation import build_investigation, render_investigation_markdown
from ..report.render import (
    clip,
    format_cost_summary,
    format_queries,
    format_session_list,
    format_timeline,
)
from ..report.views import CostSummary, TimelineEntry, ToolCall
from ..session import (
    Provider,
    Session,
    load_project,
    previous_provider,
    session_files,
)

_SELECT_SET_KEYS = frozenset({"types", "parts", "tools", "uuids"})


class SessionExport(SnakeModel):
    """Full session dump for ``--json``: source, parse errors, timeline, tool calls, cost."""

    source: t.FilePath | None
    errors: list[str]
    timeline: list[TimelineEntry]
    tool_calls: list[ToolCall]
    cost_summary: CostSummary


def _parse_select(tokens: list[str]) -> ExportSpec:
    """Boundary converter: ``key=v1,v2`` CLI tokens into a validated ExportSpec."""
    data: dict[str, object] = {}
    for tok in tokens:
        key, sep, val = tok.partition("=")
        if not sep:
            raise SystemExit(f"--select expects key=value, got {tok!r}")
        if key == "main_only":
            data[key] = val.strip().lower() in ("1", "true", "yes", "y")
        elif key in _SELECT_SET_KEYS:
            data[key] = {v for v in val.split(",") if v}
        else:
            raise SystemExit(f"unknown --select key {key!r}")
    try:
        return ExportSpec.model_validate(data)
    except ValidationError as exc:
        raise SystemExit(f"invalid --select: {exc}") from exc


def _print_session(session: Session, args: argparse.Namespace) -> None:
    if args.json:
        export = SessionExport(
            source=str(session.source) if session.source else None,
            errors=session.errors,
            timeline=session.timeline(),
            tool_calls=session.tool_calls(),
            cost_summary=session.cost_summary(),
        )
        print(export.model_dump_json(indent=2))
        return

    if session.source:
        print(f"# {session.source}  ({session.record_count()} records)")
    if session.errors:
        print(f"# {len(session.errors)} unparsed line(s):")
        for err in session.errors:
            print(f"#   {err}")

    if args.queries:
        print(format_queries(session.tool_calls()))
        return

    if args.tools:
        for c in session.tool_calls():
            flag = "?" if c.is_error is None else ("error" if c.is_error else "ok")
            dur = f" {c.duration_ms}ms" if c.duration_ms is not None else ""
            print(f"[{c.step:>4}] {c.name} #{c.tool_use_id} ({flag}){dur}")
            if c.reason:
                print(f"    why: {clip(c.reason, 96)}")
            print(f"    in:  {clip(to_json(c.input).decode(), 96)}")
            if c.result_text is not None:
                print(f"    out: {clip(c.result_text, 96)}")
        print()

    print(format_timeline(session.timeline()))
    print()
    print(format_cost_summary(session.cost_summary()))


def _list_sessions(sessions: list[Session], as_json: bool) -> int:
    infos = [session.info() for session in sessions]
    if as_json:
        print(to_json([info.model_dump(mode="json") for info in infos], indent=2).decode())
    else:
        print(format_session_list(infos))
    return 0


def _choose(provider: Provider | None, strict: bool) -> Session:
    choices = list(islice(Session.discover(provider, project=".", strict=strict), 20))
    if not choices:
        raise ValueError("No conversations found in this project")
    for index, session in enumerate(choices, 1):
        title = " ".join(session.title.split())[:80]
        print(f"{index}. {session.provider} {session.created_at} {title}", file=sys.stderr)
    print("Choose a session number: ", end="", file=sys.stderr, flush=True)
    answer = sys.stdin.readline().strip()
    if not answer.isdecimal() or not 1 <= int(answer) <= len(choices):
        raise ValueError("No valid session selected")
    return choices[int(answer) - 1]


def main(argv: list[str] | None = None) -> int:
    """Discover, inspect or continue a local conversation."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    sdk = arguments[:1] == ["continue"]
    if sdk:
        arguments.pop(0)
    parser = argparse.ArgumentParser(
        description="Use cc-session continue to switch agents via the SDKs."
    )
    parser.add_argument(
        "--handoff", action="store_true", help="print portable continuation context"
    )
    parser.add_argument(
        "--provider", choices=["claude", "codex"], help="filter automatic discovery"
    )
    parser.add_argument("path", nargs="?", help="a .jsonl session file, or a project directory")
    parser.add_argument("--json", action="store_true", help="emit structured JSON")
    parser.add_argument("--tools", action="store_true", help="list paired tool calls")
    parser.add_argument(
        "--queries",
        action="store_true",
        help="full query timeline: why / queried / returned, per step, unclipped",
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        help="report where the models fall short of your real data (no values emitted)",
    )
    parser.add_argument(
        "--investigate",
        action="store_true",
        help="full investigation record for one session: every tool call, why, "
        "args, result, errors, and the narrative timeline (markdown, or --json)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_sessions",
        help="list the investigations in a directory (id, title, calls, cost)",
    )
    parser.add_argument("--strict", action="store_true", help="fail on a malformed line")
    parser.add_argument(
        "--export",
        choices=["text", "markdown", "json", "jsonl"],
        help="export a filtered selection of one session (see --select)",
    )
    parser.add_argument(
        "--select",
        nargs="*",
        default=[],
        metavar="KEY=VAL",
        help="filters: types=, parts=, tools=, uuids= (comma-separated), main_only=true",
    )
    parser.add_argument("-o", "--out", help="write --export output here (default: stdout)")
    parser.add_argument("--to", choices=["codex", "claude"], help="continue in a new agent run")
    parser.add_argument("--prompt", help="next instruction for --to")
    parser.add_argument("--capabilities", action="store_true", help="show active tool use as JSON")
    parser.add_argument("--available-tool", action="append", help="receiver tool name (repeatable)")
    parser.add_argument("--pick", action="store_true", help="choose a project session")
    parser.add_argument("--snapshot", help="use the exact history from a handoff preview")
    parser.add_argument("--page", type=int, default=0, help="chronological handoff page")
    parser.add_argument("--max-chars", type=int, help="preview budget or hard limit for SDK runs")
    args = parser.parse_args(arguments)
    if sdk and not args.to:
        if os.getenv("CODEX_THREAD_ID"):
            args.to = "codex"
        elif os.getenv("CLAUDECODE"):
            args.to = "claude"
    if args.available_tool and not args.capabilities:
        parser.error("--available-tool requires --capabilities")
    if args.capabilities and (sdk or args.to or args.handoff or args.max_chars is not None):
        parser.error("--capabilities is a standalone report")
    select_session = sdk or args.to or args.handoff or args.capabilities
    if args.pick and (args.path or not select_session):
        parser.error(
            "--pick requires automatic discovery for continuation, handoff or capabilities"
        )
    if args.snapshot is not None and (not select_session or args.pick):
        parser.error("use --snapshot with --handoff, --capabilities or continuation alone")
    if args.page and not args.snapshot:
        parser.error("--page requires --snapshot from the overview")
    if args.page and not args.handoff:
        parser.error("--page requires --handoff")
    if args.prompt and not (sdk or args.to):
        parser.error("--prompt requires --to")
    if (sdk or args.to) and args.handoff:
        parser.error("choose --handoff to preview or --to to run")

    if args.provider and args.path:
        parser.error("--provider applies only to automatic discovery")
    if select_session and any(
        (
            args.export,
            args.list_sessions,
            args.audit,
            args.investigate,
            args.json,
            args.tools,
            args.queries,
            args.out,
            args.select,
        )
    ):
        parser.error("session selection cannot be combined with reporting options")
    try:
        if select_session:
            provider = args.provider
            if provider is None and args.to:
                provider = previous_provider(args.to)
            if args.snapshot is not None:
                selected = Session.from_snapshot(
                    args.snapshot,
                    path=args.path,
                    project="." if (sdk or args.to) and not args.path else None,
                    strict=args.strict,
                )
                if args.provider and selected.provider != args.provider:
                    parser.error("snapshot does not match --provider")
            elif args.pick:
                selected = _choose(provider, args.strict)
            elif args.path:
                selected = Session.load(args.path, strict=args.strict)
            else:
                selected = Session.latest(provider, project=".", strict=args.strict)
            if args.capabilities:
                print(selected.capabilities(args.available_tool).model_dump_json(indent=2))
                return 0
            if args.handoff:
                print(
                    selected.handoff(
                        args.max_chars if args.max_chars is not None else 20_000,
                        page=args.page,
                        snapshot=args.snapshot,
                    ),
                    end="",
                )
                return 0
            prompt = args.prompt or DEFAULT_PROMPT
            target = args.to or previous_provider(selected.provider)
            print(
                f"Continuing {selected.provider} session {selected.source} in {target}",
                file=sys.stderr,
            )
            print(asyncio.run(selected.continue_with(target, prompt, max_chars=args.max_chars)))
            return 0
        if args.path is not None:
            path = Path(args.path).expanduser()
        elif args.list_sessions:
            sessions = list(Session.discover(provider=args.provider, strict=args.strict))
            return _list_sessions(sessions, args.json)
        else:
            latest = Session.latest(provider=args.provider, project=Path.cwd(), strict=args.strict)
            if latest.source is None:
                parser.error("No source transcript")
            path = latest.source
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))

    if args.export:
        if path.is_dir():
            raise SystemExit("--export takes a single .jsonl session file, not a directory")
        session = Session.load(path, strict=args.strict)
        spec = _parse_select(args.select)
        if args.out:
            export(session, spec, args.export, args.out)
            print(f"wrote {args.out}")
        else:
            print(render(session, spec, args.export))
        return 0

    if args.investigate:
        if path.is_dir():
            raise SystemExit("--investigate takes a single .jsonl session file, not a directory")
        report = build_investigation(Session.load(path, strict=args.strict))
        text = (
            to_json(report.model_dump(mode="json"), indent=2).decode()
            if args.json
            else render_investigation_markdown(report)
        )
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"wrote {args.out}")
        else:
            print(text)
        return 0

    sessions = (
        load_project(path, strict=args.strict)
        if path.is_dir()
        else [Session.load(path, strict=args.strict)]
    )

    if args.list_sessions:
        return _list_sessions(sessions, args.json)

    if args.audit:
        files = session_files(path)
        report = audit_files(files)
        if args.json:
            print(to_json(report.model_dump(mode="json"), indent=2).decode())
        else:
            print(format_audit(report))
        return 0

    for i, session in enumerate(sessions):
        if i:
            print("\n" + "=" * 100 + "\n")
        _print_session(session, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
