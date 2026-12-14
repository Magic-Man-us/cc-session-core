"""Command-line entry point: render a transcript file or project directory."""

from __future__ import annotations

import argparse
import asyncio
import os
import shlex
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


def _parser(command: str) -> argparse.ArgumentParser:
    """Show only the options supported by the chosen command."""
    sdk = command == "continue"
    parser = argparse.ArgumentParser(
        prog=f"cc-session {command}".rstrip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Start a new agent run with the full filtered history. This can edit files\n"
            "and use paid model calls. Preview locally with cc-session --handoff."
            if sdk
            else "Inspect Claude Code and Codex sessions. With no arguments, show the latest\n"
            "timeline for this project. Use cc-session continue --help to switch agents."
        ),
        epilog=(
            "Examples\n"
            "  cc-session continue --pick\n"
            '  cc-session continue --to codex --prompt "Finish the tests."\n'
            "  cc-session continue --snapshot TOKEN"
            if sdk
            else "Examples\n"
            "  cc-session --handoff\n"
            "  cc-session save task.ccsession --pick\n"
            "  cc-session open codex task.ccsession\n"
            "  cc-session transfer desktop --to codex --interactive\n"
            "  cc-session receipt desktop ID\n"
            "  cc-session --capabilities --provider claude\n"
            "  cc-session session.jsonl --export markdown --select parts=text -o notes.md"
        ),
    )
    parser.set_defaults(save=None, handoff=False, capabilities=False, page=0)
    if command == "save":
        parser.description = "Save full filtered history locally. Review before sharing."
        parser.epilog = "Example\n  cc-session save task.ccsession session.jsonl"
        parser.add_argument("save", metavar="OUTPUT.ccsession", help="new file to create")
    if command == "transfer":
        parser.description = "Review a conversation and continue it on a configured SSH host."
        parser.epilog = "Example\n  cc-session transfer desktop --to codex --interactive"
        parser.add_argument("host", help="configured host name")
        parser.add_argument(
            "--include-changes",
            action="store_true",
            help="review and send tracked text edits to a clean checkout",
        )
        parser.add_argument("--to", choices=["codex", "claude"], required=True)
        parser.add_argument("--interactive", action="store_true", help="open a remote terminal")
        parser.add_argument("--prompt", help="next instruction for the receiving agent")
        parser.set_defaults(max_chars=None)
    if command == "open":
        parser.description = (
            "Open an interactive client with the selected history. This can edit files\n"
            "and use paid model calls. Preview with cc-session --handoff first."
        )
        parser.epilog = "Example\n  cc-session open codex task.ccsession"
        parser.add_argument("to", choices=["codex", "claude"], help="client to open")
        parser.add_argument("--prompt", help="next instruction for the receiving agent")
        parser.set_defaults(max_chars=None)
    parser.add_argument(
        "path",
        nargs="?",
        help="a .jsonl or .ccsession file" if command else "a session file or report directory",
    )
    source = parser.add_argument_group("Session selection")
    source.add_argument(
        "--provider", choices=["claude", "codex"], help="source agent for automatic discovery"
    )
    source.add_argument(
        "--pick", action="store_true", help="choose among 20 recent project sessions"
    )
    source.add_argument(
        "--snapshot", metavar="TOKEN", help="use the exact history from a handoff preview"
    )
    source.add_argument("--strict", action="store_true", help="fail on a malformed line")
    if command == "save":
        parser.set_defaults(to=None, prompt=None, max_chars=None)
        return parser
    if command in ("open", "transfer"):
        return parser
    run = parser.add_argument_group("Continuation")
    run.add_argument("--to", choices=["codex", "claude"], help="destination agent for a new run")
    run.add_argument("--prompt", help="next instruction for the receiving agent")
    limit_help = (
        "stop before sending more history than this limit"
        if sdk
        else "preview budget or hard limit for SDK runs"
    )
    run.add_argument("--max-chars", type=int, help=limit_help)
    if sdk:
        return parser

    preview = parser.add_argument_group("Local handoff preview")
    preview.add_argument(
        "--handoff", action="store_true", help="show filtered history and a snapshot token"
    )
    preview.add_argument(
        "--page", type=int, default=0, help="read a numbered page with --handoff --snapshot TOKEN"
    )
    preview.add_argument(
        "--capabilities", action="store_true", help="show used and pending tools as JSON"
    )
    preview.add_argument(
        "--available-tool",
        action="append",
        metavar="NAME",
        help="compare a receiving tool with --capabilities (repeatable)",
    )

    reports = parser.add_argument_group("Local reports and exports (may contain sensitive data)")
    reports.add_argument(
        "--list",
        action="store_true",
        dest="list_sessions",
        help="list sessions across projects or in a directory",
    )
    reports.add_argument("--json", action="store_true", help="emit a JSON report")
    reports.add_argument("--tools", action="store_true", help="list tool calls and results")
    reports.add_argument("--queries", action="store_true", help="show the full query timeline")
    reports.add_argument("--audit", action="store_true", help="check Claude Code schema coverage")
    reports.add_argument(
        "--investigate",
        action="store_true",
        help="show one session's timeline, tool calls and errors",
    )
    reports.add_argument(
        "--export",
        choices=["text", "markdown", "json", "jsonl"],
        help="export one session, optionally filtered by --select",
    )
    reports.add_argument(
        "--select",
        nargs="+",
        default=[],
        metavar="KEY=VAL",
        help="filter --export by types, parts, tools, uuids or main_only",
    )
    reports.add_argument("-o", "--out", help="write --export or --investigate to a file")
    return parser


def _remote_control(command: str, arguments: list[str]) -> int:
    """Handle receiver protocol requests or inspect an existing transfer."""
    from ..remote import receipt, receive
    from ..replay.archive import MAX_BYTES

    parser = argparse.ArgumentParser(prog=f"cc-session {command}")
    if command == "receive":
        parser.add_argument("action", choices=["deliver", "start", "status", "forget"])
    else:
        parser.add_argument("host")
        parser.add_argument("--forget", action="store_true", help="erase retained remote content")
    parser.add_argument("key", metavar="ID")
    args = parser.parse_args(arguments)
    try:
        if command == "receive":
            data = sys.stdin.buffer.read(MAX_BYTES + 1) if args.action == "deliver" else b""
            result = asyncio.run(receive(args.action, args.key, data))
        else:
            result = asyncio.run(receipt(args.host, args.key, forget=args.forget))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(result.model_dump_json(exclude_none=True))
    return 0


def _transfer(session: Session, args: argparse.Namespace, prompt: str) -> int:
    """Review exactly the data that will be delivered before making a connection."""
    from ..remote import prepare, send
    from ..replay.portable import portable
    from ..workspace import changes

    edits = changes() if args.include_changes else None
    if edits:
        print(edits.review())
    request = prepare(
        portable(session.replay), Path.cwd(), args.to, prompt, args.interactive, args.host, edits
    )
    mode = "terminal" if request.interactive else "SDK"
    print(f"{session.provider} → {request.destination} {mode} on {request.alias}")
    print(f"Project {request.project} at {request.revision}.")
    if edits:
        print("The reviewed patch will be applied before the receiving agent starts.")
    else:
        print("Local changes stay here.")
    pending = ", ".join(session.capabilities().pending_tools) or "none"
    print(f"{len(request.history.messages)} messages. Pending tools {pending}")
    print(f"Next instruction {prompt!r}")
    print("This sends filtered history and can edit files and use paid model calls.")
    print("Type review to inspect all outgoing data or send to approve. Enter cancels.")
    choice = sys.stdin.readline().strip()
    if choice == "review":
        print(request.model_dump_json(indent=2))
        print("Type send to approve. Enter cancels.")
        choice = sys.stdin.readline().strip()
    if choice != "send":
        print("Cancelled. No connection made.")
        return 1
    result = asyncio.run(send(args.host, request))
    if result.output:
        print(result.output)
    print(f"Transfer {result.transfer_id} on {args.host} is {result.status}")
    if result.recovery:
        print(result.recovery)
    return 0 if result.status == "completed" else 1


def main(argv: list[str] | None = None) -> int:
    """Discover, inspect or continue a local conversation."""
    arguments = sys.argv[1:] if argv is None else argv
    if arguments and arguments[0] in ("receive", "receipt"):
        return _remote_control(arguments[0], arguments[1:])
    commands = ("continue", "save", "open", "transfer")
    command = arguments[0] if arguments and arguments[0] in commands else ""
    sdk = command == "continue"
    parser = _parser(command)
    args = parser.parse_intermixed_args(arguments[1:]) if command else parser.parse_args(arguments)
    select_session = command or args.to or args.handoff or args.capabilities
    if not command:
        if args.select and not args.export:
            parser.error("--select requires --export")
        if args.out and not (args.export or args.investigate):
            parser.error("--out requires --export or --investigate")
        if args.available_tool and not args.capabilities:
            parser.error("--available-tool requires --capabilities")
        if args.capabilities and (args.to or args.handoff or args.max_chars is not None):
            parser.error("--capabilities is a standalone report")
        if args.max_chars is not None and not select_session:
            parser.error("--max-chars requires --handoff or continuation")
        reports = (
            args.export,
            args.list_sessions,
            args.audit,
            args.investigate,
            args.tools,
            args.queries,
        )
        if args.path and Path(args.path).suffix == ".ccsession" and not select_session:
            if args.json or any(reports):
                parser.error("timeline reports require an original .jsonl transcript")
            args.handoff = select_session = True
        if select_session and (args.json or any(reports)):
            parser.error("session selection cannot be combined with reporting options")
        if sum(map(bool, reports)) > 1:
            parser.error(
                "choose one of --export, --list, --audit, --investigate, --tools or --queries"
            )
        if args.json and (args.export or args.tools or args.queries):
            parser.error("use --json for a timeline, listing, audit or investigation")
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
        parser.error("use cc-session continue --prompt or specify --to")
    if (sdk or args.to) and args.handoff:
        parser.error("choose --handoff to preview or --to to run")

    if args.provider and args.path:
        parser.error("--provider applies only to automatic discovery")
    try:
        if select_session:
            target = args.to
            if not target and command != "save":
                if os.getenv("CODEX_THREAD_ID"):
                    target = "codex"
                elif os.getenv("CLAUDECODE"):
                    target = "claude"
            provider = args.provider or (previous_provider(target) if target else None)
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
            if command == "save":
                saved = asyncio.run(selected.save(args.save))
                preview = shlex.join(["cc-session", str(saved), "--handoff"])
                print(f"Saved {saved}. Review before sharing with {preview}")
                return 0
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
            if command == "transfer":
                return _transfer(selected, args, prompt)
            target = target or previous_provider(selected.provider)
            print(
                f"Continuing {selected.provider} session {selected.source} in {target}",
                file=sys.stderr,
            )
            if command == "open":
                asyncio.run(selected.transfer(target, prompt, interactive=True))
                return 0
            print(asyncio.run(selected.continue_with(target, prompt, max_chars=args.max_chars)))
            return 0
        if args.path is None:
            if args.list_sessions:
                sessions = list(Session.discover(provider=args.provider, strict=args.strict))
                return _list_sessions(sessions, args.json)
            latest = Session.latest(provider=args.provider, project=Path.cwd(), strict=args.strict)
            if latest.source is None:
                parser.error("No source transcript")
            path = latest.source
            sessions = [latest]
        else:
            path = Path(args.path).expanduser()
            if path.is_dir() and (args.export or args.investigate):
                option = "--export" if args.export else "--investigate"
                parser.error(f"{option} takes a single .jsonl session file, not a directory")
            sessions = load_project(path, strict=args.strict)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))

    if args.export:
        session = sessions[0]
        spec = _parse_select(args.select)
        if args.out:
            export(session, spec, args.export, args.out)
            print(f"wrote {args.out}")
        else:
            print(render(session, spec, args.export))
        return 0

    if args.investigate:
        report = build_investigation(sessions[0])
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
