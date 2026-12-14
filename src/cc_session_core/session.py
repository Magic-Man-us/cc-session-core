"""Assemble typed transcript records into a :class:`Session` and its views.

The models in :mod:`cc_session_core.models` type one line each; this module assembles a
whole file into a :class:`Session` and derives the views defined in
:mod:`cc_session_core.views`:

* :meth:`Session.timeline`    — ordered, decomposed, human-readable events
* :meth:`Session.tool_calls`  — every ``tool_use`` paired with its ``tool_result``
* :meth:`Session.cost_summary` — usage + cost rollup, per model and total

De-duplication mirrors the log: records are keyed by ``uuid`` and cost is keyed by
request id, so a repeated line and a re-counted API request are each counted once.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterable, Iterator
from datetime import timedelta
from functools import cached_property
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from pydantic import JsonValue, TypeAdapter, ValidationError
from pydantic_core import to_json

if TYPE_CHECKING:
    from pydantic_ai.capabilities import Capability

    from .workspace import Changes

from . import replay as replay_types
from . import types as t
from .agents import DEFAULT_PROMPT, run
from .codex.messages import rollout_id
from .codex.models import RolloutBase, SessionMetaRecord
from .cost.pricing import EXAMPLE_PRICING, PriceTable, request_cost
from .models import (
    AiTitleRecord,
    AssistantRecord,
    AttachmentRecord,
    ImageBlock,
    LastPromptRecord,
    PrLinkRecord,
    QueueOperationRecord,
    Record,
    RedactedThinkingBlock,
    SystemRecord,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserRecord,
)
from .parsing.parse import ParseFailure, iter_transcript_records, transcript_lines
from .parsing.tools import parse_tool_input, parse_tool_result
from .replay import Replay, provider_of, replay_claude, replay_parsed
from .replay.archive import read_archive, write_archive
from .replay.exports import encode, pax_messages
from .replay.handoff import render_handoff
from .replay.models import Provider, SessionCapabilities, ToolCallPart
from .replay.portable import Format, portable
from .report.views import (
    CostSummary,
    ImagePart,
    ModelUsage,
    OtherPart,
    SessionInfo,
    SessionMessage,
    TextPart,
    ThinkingPart,
    TimelineEntry,
    TimelinePart,
    ToolCall,
    ToolResultPart,
    ToolUsePart,
    message_text,
    sort_key,
    tool_result_text,
)
from .transcript import TranscriptRecord

_RAW_ADAPTER: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


def _record_timestamp(rec: Record) -> t.Timestamp | None:
    if isinstance(
        rec,
        (
            AssistantRecord,
            UserRecord,
            AttachmentRecord,
            SystemRecord,
            QueueOperationRecord,
            PrLinkRecord,
        ),
    ):
        return rec.timestamp
    return None


def request_key(rec: AssistantRecord) -> str | None:
    """The dedup key for one API request: request id, then message id, then record uuid.
    Streaming writes several records per request that re-echo the same usage; every
    accounting layer collapses to one row per key."""
    return rec.request_id or rec.message.id or rec.uuid


def _record_uuid(rec: Record) -> t.RecordUuid | None:
    if isinstance(rec, (AssistantRecord, UserRecord, AttachmentRecord, SystemRecord)):
        return rec.uuid
    return None


# --------------------------------------------------------------------------- #
# session
# --------------------------------------------------------------------------- #
def _project(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    return next((p for p in (resolved, *resolved.parents) if (p / ".git").exists()), resolved)


def previous_provider(name: str) -> Provider:
    """Preferred source for a named destination."""
    return "codex" if name == "claude" else "claude"


def _read(
    path: Path,
    *,
    provider: Provider | None = None,
    main_only: bool = False,
    directory: Path | None = None,
) -> tuple[Provider | None, list[TranscriptRecord | ParseFailure]]:
    """Check provider and project as soon as their metadata is available."""
    kind: Provider | None = None
    items: list[TranscriptRecord | ParseFailure] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        stream = transcript_lines(fh, path.name)
        for item in stream:
            items.append(item)
            kind = kind or provider_of(item)
            if kind is None:
                continue
            if provider and kind != provider:
                return None, []
            if kind == "codex" and not isinstance(item, SessionMetaRecord):
                continue
            if isinstance(item, SessionMetaRecord):
                meta = item.payload
                if main_only and (
                    meta.parent_thread_id
                    or meta.agent_path not in (None, "", "root", "/root")
                    or (isinstance(meta.source, dict) and "subagent" in meta.source)
                ):
                    return None, []
                if directory is not None and meta.cwd and _project(Path(meta.cwd)) != directory:
                    return None, []
            items.extend(stream)
            return kind, items
    return kind, items


class Session:
    """A parsed session: ordered, de-duplicated records plus derived views."""

    provider: ClassVar[str] = "claude"

    def __init__(
        self,
        records: list[Record],
        source: Path | None = None,
        errors: list[str] | None = None,
    ) -> None:
        self.source = source
        self.errors: list[str] = errors or []
        self.records: list[Record] = self._dedupe(records)

    # ---- loading ---------------------------------------------------------- #

    @classmethod
    def load(cls, path: str | Path, strict: bool = False) -> Session:
        """Open a Claude Code or Codex transcript or a filtered .ccsession file."""
        source = Path(path).expanduser()
        if source.suffix == ".ccsession":
            history = read_archive(source)
            session = cls._load(source, history.provider, [], strict, history)
            session._restore_views()
            return session
        kind, items = _read(source)
        return cls._load(source, kind or "claude", items, strict)

    @classmethod
    def latest(
        cls,
        provider: Provider | None = None,
        *,
        root: str | Path | None = None,
        project: str | Path | None = None,
        include_archived: bool = False,
        strict: bool = False,
    ) -> Session:
        """Return the most recently modified match or raise FileNotFoundError."""
        sessions = cls.discover(
            provider, root=root, project=project, include_archived=include_archived, strict=strict
        )
        session = next(sessions, None)
        if session is None:
            location = root if root is not None else "the default session directories"
            if project is not None:
                location = f"{location} for project {project}"
            raise FileNotFoundError(
                f"No {provider or 'Claude or Codex'} transcripts found in {location}. "
                "Try cc-session --list or open a .jsonl file with Session.load(path)."
            )
        return session

    @classmethod
    def discover(
        cls,
        provider: Provider | None = None,
        *,
        root: str | Path | None = None,
        project: str | Path | None = None,
        include_archived: bool = False,
        strict: bool = False,
    ) -> Iterator[Session]:
        """Yield recognizable sessions newest first, loading each only as needed."""
        if provider not in (None, "claude", "codex"):
            raise ValueError("provider must be 'claude' or 'codex'")
        if cls.provider == "codex":
            if provider == "claude":
                return
            provider = "codex"
        files = (
            _discovery_files(provider, include_archived)
            if root is None
            else session_files(Path(root).expanduser())
        )
        candidates: list[tuple[int, Path]] = []
        for path in files:
            try:
                if path.is_file():
                    candidates.append((path.stat().st_mtime_ns, path))
            except FileNotFoundError:
                continue
        directory = _project(Path(project)) if project is not None else None
        for _, path in sorted(candidates, reverse=True):
            try:
                kind, items = _read(
                    path,
                    provider=provider,
                    main_only=root is None,
                    directory=directory,
                )
                if kind is None:
                    continue
                history = replay_parsed(items, kind) if directory is not None else None
                if history is not None:
                    if not history.cwd or _project(Path(history.cwd)) != directory:
                        continue
                    if not any(
                        part.kind not in ("context", "thinking")
                        for message in history.messages
                        for part in message.parts
                    ):
                        continue
                session = cls._load(path, kind, items, strict, history)
            except FileNotFoundError:
                continue
            yield session

    @classmethod
    def _load(
        cls,
        path: Path,
        provider: Provider,
        items: list[TranscriptRecord | ParseFailure],
        strict: bool,
        history: Replay | None = None,
    ) -> Session:
        from .codex.session import CodexSession

        errors = [
            f"{i.file}:{i.line_number}: {i.error}" for i in items if isinstance(i, ParseFailure)
        ]
        if strict and errors:
            raise ValueError(errors[0])
        if provider == "codex":
            session = CodexSession(
                [i for i in items if not isinstance(i, ParseFailure)], path, errors
            )
        else:
            session = cls(
                [i for i in items if not isinstance(i, (ParseFailure, RolloutBase))], path, errors
            )
        if history is not None:
            session.replay = history
        elif session.record_count() != len(items):
            # Recover links through malformed or duplicate records before dropping them.
            session.replay = replay_parsed(items, provider)
        return session

    @staticmethod
    def _dedupe(records: list[Record]) -> list[Record]:
        """Drop repeated lines by uuid, preserving first-seen order. Records without
        a uuid (the lightweight pointer/state kinds) are always kept."""
        seen: set[str] = set()
        out: list[Record] = []
        for rec in records:
            uid = _record_uuid(rec)
            if uid:
                if uid in seen:
                    continue
                seen.add(uid)
            out.append(rec)
        return out

    # ---- ordering --------------------------------------------------------- #

    @cached_property
    def _ordered(self) -> list[tuple[int, Record]]:
        indexed = list(enumerate(self.records))
        indexed.sort(key=lambda p: (sort_key(_record_timestamp(p[1])), p[0]))
        return indexed

    def ordered(self) -> list[tuple[int, Record]]:
        """Records in timeline order (timestamp, then original position)."""
        return self._ordered

    # ---- tool call index -------------------------------------------------- #

    @cached_property
    def _tool_uses(self) -> dict[str, tuple[ToolUseBlock, AssistantRecord]]:
        index: dict[str, tuple[ToolUseBlock, AssistantRecord]] = {}
        for rec in self.records:
            if isinstance(rec, AssistantRecord):
                for blk in rec.message.content:
                    if isinstance(blk, ToolUseBlock) and blk.id:
                        index[blk.id] = (blk, rec)
        return index

    @cached_property
    def _tool_reasons(self) -> dict[str, str]:
        """Map each tool_use_id to the assistant's narration that fired it — the
        "why". One assistant turn is split across records sharing a message id, so
        the narrating text and the tool_use it explains land in different records;
        group by that id and attribute the turn's text to every tool_use in it."""
        text_by_turn: dict[str, list[str]] = {}
        ids_by_turn: dict[str, list[str]] = {}
        for rec in self.records:
            if not isinstance(rec, AssistantRecord):
                continue
            key = rec.message.id or rec.request_id
            if not key:
                continue
            for blk in rec.message.content:
                if isinstance(blk, TextBlock) and blk.text:
                    text_by_turn.setdefault(key, []).append(blk.text)
                elif isinstance(blk, ToolUseBlock) and blk.id:
                    ids_by_turn.setdefault(key, []).append(blk.id)

        reasons: dict[str, str] = {}
        for key, ids in ids_by_turn.items():
            why = "\n".join(text_by_turn.get(key, [])).strip()
            for tuid in ids:
                reasons[tuid] = why
        return reasons

    @cached_property
    def _tool_calls(self) -> list[ToolCall]:
        uses = self._tool_uses
        reasons = self._tool_reasons
        results: dict[str, tuple[ToolResultBlock, UserRecord]] = {}
        for rec in self.records:
            if isinstance(rec, UserRecord) and isinstance(rec.message.content, list):
                for blk in rec.message.content:
                    if isinstance(blk, ToolResultBlock) and blk.tool_use_id:
                        results[blk.tool_use_id] = (blk, rec)

        calls: list[ToolCall] = []
        for tuid, (use, call_rec) in uses.items():
            call = ToolCall(
                tool_use_id=tuid,
                name=use.name,
                input=use.input,
                input_typed=parse_tool_input(use.name, use.input),
                reason=reasons.get(tuid) or None,
                call_uuid=call_rec.uuid,
                call_timestamp=call_rec.timestamp,
            )
            pair = results.get(tuid)
            if pair is not None:
                res_blk, res_rec = pair
                call.result_uuid = res_rec.uuid
                call.result_timestamp = res_rec.timestamp
                call.is_error = res_blk.is_error
                call.result_text = tool_result_text(res_blk.content)
                call.result_structured = res_rec.tool_use_result
                call.result_typed = parse_tool_result(use.name, res_rec.tool_use_result)
                if call.call_timestamp is not None and call.result_timestamp is not None:
                    delta = sort_key(call.result_timestamp) - sort_key(call.call_timestamp)
                    call.duration_ms = max(int(delta.total_seconds() * 1000), 0)
            calls.append(call)

        calls.sort(key=lambda c: sort_key(c.call_timestamp))
        for step, call in enumerate(calls, start=1):
            call.step = step
        return calls

    def tool_calls(self) -> list[ToolCall]:
        """Every tool_use paired with its tool_result, in call order."""
        return self._tool_calls

    # ---- timeline --------------------------------------------------------- #

    @cached_property
    def _timeline(self) -> list[TimelineEntry]:
        return self._build_timeline(EXAMPLE_PRICING)

    def timeline(self, price_table: PriceTable | None = None) -> list[TimelineEntry]:
        """Ordered, decomposed events. The default price table's result is cached."""
        if price_table is None:
            return self._timeline
        return self._build_timeline(price_table)

    def _build_timeline(self, table: PriceTable) -> list[TimelineEntry]:
        uses = self._tool_uses  # tool_use_id -> (block, record), for naming results
        entries: list[TimelineEntry] = []

        for position, (_, rec) in enumerate(self.ordered()):
            if isinstance(rec, AssistantRecord):
                entries.append(self._assistant_entry(position, rec, table))
            elif isinstance(rec, UserRecord):
                entries.append(self._user_entry(position, rec, uses))
            elif isinstance(rec, SystemRecord):
                entries.append(self._system_entry(position, rec))
            else:
                # Every other record kind (AttachmentRecord, AiTitleRecord, UnknownRecord, ...)
                # has no dedicated TimelineEntry parts, but its full typed payload — e.g. an
                # attachment's hook output or edited-file snippet — stays reachable via `raw`
                # rather than silently disappearing from the timeline.
                entries.append(
                    TimelineEntry(
                        index=position,
                        type=rec.type,
                        timestamp=_record_timestamp(rec),
                        uuid=_record_uuid(rec),
                        raw=rec.model_dump(mode="json"),
                    )
                )

        per_type: dict[str, int] = {}
        for step, entry in enumerate(entries, start=1):
            entry.step = step
            per_type[entry.type] = per_type.get(entry.type, 0) + 1
            entry.type_step = per_type[entry.type]
        return entries

    @staticmethod
    def _assistant_entry(position: int, rec: AssistantRecord, table: PriceTable) -> TimelineEntry:
        parts: list[TimelinePart] = []
        for blk in rec.message.content:
            if isinstance(blk, TextBlock):
                parts.append(TextPart(text=blk.text))
            elif isinstance(blk, ThinkingBlock):
                parts.append(ThinkingPart(text=blk.thinking))
            elif isinstance(blk, RedactedThinkingBlock):
                parts.append(ThinkingPart(text="[redacted]"))
            elif isinstance(blk, ToolUseBlock):
                parts.append(
                    ToolUsePart(tool_name=blk.name, tool_use_id=blk.id, tool_input=blk.input)
                )
            elif isinstance(blk, ImageBlock):
                parts.append(ImagePart())
            else:
                parts.append(OtherPart(text=to_json(blk.model_dump(mode="json")).decode()))

        cost = request_cost(rec.message.model, rec.message.usage, table)
        source: t.CostSource | None = "computed" if cost is not None else None
        return TimelineEntry(
            index=position,
            type="assistant",
            role="assistant",
            timestamp=rec.timestamp,
            uuid=rec.uuid,
            parent_uuid=rec.parent_uuid,
            model=rec.message.model,
            request_id=rec.request_id,
            usage=rec.message.usage,
            cost_usd=cost,
            cost_source=source,
            parts=parts,
        )

    @staticmethod
    def _user_entry(
        position: int,
        rec: UserRecord,
        uses: dict[str, tuple[ToolUseBlock, AssistantRecord]],
    ) -> TimelineEntry:
        parts: list[TimelinePart] = []
        content = rec.message.content
        if isinstance(content, str):
            parts.append(TextPart(text=content))
        else:
            for blk in content:
                if isinstance(blk, TextBlock):
                    parts.append(TextPart(text=blk.text))
                elif isinstance(blk, ToolResultBlock):
                    use = uses.get(blk.tool_use_id)
                    parts.append(
                        ToolResultPart(
                            tool_use_id=blk.tool_use_id,
                            tool_name=use[0].name if use else None,
                            is_error=blk.is_error,
                            text=tool_result_text(blk.content),
                            result_structured=rec.tool_use_result,
                        )
                    )
                elif isinstance(blk, ImageBlock):
                    parts.append(ImagePart())
                else:
                    parts.append(OtherPart(text=to_json(blk.model_dump(mode="json")).decode()))

        return TimelineEntry(
            index=position,
            type="user",
            role="user",
            timestamp=rec.timestamp,
            uuid=rec.uuid,
            parent_uuid=rec.parent_uuid,
            parts=parts,
        )

    @staticmethod
    def _system_entry(position: int, rec: SystemRecord) -> TimelineEntry:
        return TimelineEntry(
            index=position,
            type="system",
            timestamp=rec.timestamp,
            uuid=rec.uuid,
            parent_uuid=rec.parent_uuid,
            parts=[OtherPart(text=rec.content or "")],
        )

    # ---- cost ------------------------------------------------------------- #

    @cached_property
    def _assistant_requests(self) -> list[AssistantRecord]:
        slot: dict[str, int] = {}
        out: list[AssistantRecord] = []
        for rec in self.records:
            if not isinstance(rec, AssistantRecord):
                continue
            key = request_key(rec)
            if key is None:
                out.append(rec)
            elif key in slot:
                out[slot[key]] = rec
            else:
                slot[key] = len(out)
                out.append(rec)
        return out

    def assistant_requests(self) -> list[AssistantRecord]:
        """One assistant record per API request (last-seen), keyed by request id.
        Streaming writes several records per request whose usage grows as output
        streams; the last record carries the full counts, so keeping it counts
        tokens and cost once and completely."""
        return self._assistant_requests

    @cached_property
    def _cost_summary(self) -> CostSummary:
        return self._build_cost_summary(EXAMPLE_PRICING)

    def cost_summary(self, price_table: PriceTable | None = None) -> CostSummary:
        """Roll up usage and cost. Each API request (by request id) is counted once.
        The default price table's result is cached; a custom table computes fresh."""
        if price_table is None:
            return self._cost_summary
        return self._build_cost_summary(price_table)

    def _build_cost_summary(self, table: PriceTable) -> CostSummary:
        by_model: dict[str, ModelUsage] = {}
        any_priced = False

        for rec in self.assistant_requests():
            usage = rec.message.usage
            model = rec.message.model or "unknown"
            mu = by_model.setdefault(model, ModelUsage(model=model))
            mu.requests += 1
            mu.input_tokens += usage.input_tokens
            mu.output_tokens += usage.output_tokens
            mu.cache_creation_input_tokens += usage.cache_creation_input_tokens
            mu.cache_read_input_tokens += usage.cache_read_input_tokens

            cost = request_cost(model, usage, table)
            if cost is not None:
                any_priced = True
                mu.cost_usd = (mu.cost_usd or 0.0) + cost

        summary = CostSummary(
            priced=any_priced,
            by_model=sorted(by_model.values(), key=lambda m: m.model),
        )
        for mu in summary.by_model:
            summary.requests += mu.requests
            summary.input_tokens += mu.input_tokens
            summary.output_tokens += mu.output_tokens
            summary.cache_creation_input_tokens += mu.cache_creation_input_tokens
            summary.cache_read_input_tokens += mu.cache_read_input_tokens
            if mu.cost_usd is not None:
                summary.total_cost_usd = (summary.total_cost_usd or 0.0) + mu.cost_usd
        return summary

    # ---- identity --------------------------------------------------------- #

    @cached_property
    def replay(self) -> Replay:
        """Reconstruct the active conversation from the source transcript."""
        if self.source is None:
            raise ValueError("Replay requires a file-backed session")
        return replay_claude(self.records)

    def capabilities(self, available_tools: Iterable[str] | None = None) -> SessionCapabilities:
        """Compare active tool calls with the receiver's current tool names."""
        if isinstance(available_tools, str):
            raise TypeError("Pass a collection of tool names, such as ['Read']")
        available = None if available_tools is None else set(available_tools)
        answered = self.replay.answered_calls()
        used: dict[str, None] = {}
        pending: dict[str, None] = {}
        for message in self.replay.messages:
            for part in message.parts:
                if isinstance(part, ToolCallPart):
                    name = f"{part.namespace}.{part.name}" if part.namespace else part.name
                    used[name] = None
                    if part.call_id not in answered:
                        pending[name] = None
        missing = None if available is None else tuple(n for n in used if n not in available)
        return SessionCapabilities(
            provider=self.replay.provider,
            used_tools=tuple(used),
            pending_tools=tuple(pending),
            missing_tools=missing,
        )

    def as_capability(
        self, *, defer_loading: bool = True, allow_transfer: bool = False
    ) -> Capability[Any]:
        """Expose filtered history and tool checks to Pydantic AI on demand."""
        try:
            from .replay.pydantic_ai import session_capability
        except ImportError as exc:
            raise RuntimeError("Install cc-session-core[pydantic-ai]") from exc
        return session_capability(self, defer_loading=defer_loading, allow_transfer=allow_transfer)

    def _restore_views(self) -> None:
        """Project portable content without inventing native transcript records."""
        messages: list[SessionMessage] = []
        calls: list[ToolCall] = []
        pending: dict[str, ToolCall] = {}
        for message in self.replay.messages:
            for part in message.parts:
                if isinstance(part, (replay_types.PromptPart, replay_types.TextPart)):
                    messages.append(
                        SessionMessage(
                            role="user" if part.kind == "prompt" else "assistant",
                            text=part.text,
                            timestamp=message.at,
                        )
                    )
                elif isinstance(part, ToolCallPart):
                    call = ToolCall(
                        tool_use_id=part.call_id,
                        name=part.name,
                        input=part.arguments,
                        call_timestamp=message.at,
                        step=len(calls) + 1,
                    )
                    pending[part.call_id] = call
                    calls.append(call)
                elif isinstance(part, replay_types.ToolResultPart) and (
                    call := pending.pop(part.call_id, None)
                ):
                    call.result_text = part.text
                    call.is_error = part.failed
                    call.result_timestamp = message.at
        self.messages = messages
        self._tool_calls = calls
        stamps = [m.at for m in self.replay.messages if m.at]
        if stamps:
            self._bounds = (stamps[0], stamps[-1])

    async def save(self, path: str | Path) -> Path:
        """Save filtered history privately to a new .ccsession file."""
        return await asyncio.to_thread(write_archive, Path(path).expanduser(), self.replay)

    async def export(self, fmt: Format | Literal["pax"], *, model: str | None = None) -> Any:
        """Encode portable history locally. Explicit Pax imports include original context."""
        if fmt == "pax":
            if self.source is None or self.source.suffix == ".ccsession":
                raise ValueError("Pax needs a local transcript")
            return pax_messages(self.source, self.replay.provider)
        return await encode(portable(self.replay), fmt, model)

    async def continue_with(
        self,
        agent: Any,
        prompt: str = DEFAULT_PROMPT,
        *,
        cwd: str | Path = ".",
        max_chars: int | None = None,
        **options: Any,
    ) -> Any:
        """Continue with a native SDK, configured agent or async function."""
        return await self.transfer(agent, prompt, cwd=cwd, max_chars=max_chars, **options)

    async def transfer(
        self,
        destination: Any,
        prompt: str = DEFAULT_PROMPT,
        *,
        cwd: str | Path = ".",
        max_chars: int | None = None,
        interactive: bool = False,
        host: str | None = None,
        edits: Changes | None = None,
        **options: Any,
    ) -> Any:
        """Run a local destination or send an approved handoff to a configured SSH host."""
        history = portable(self.replay)
        if not history.messages:
            raise ValueError("No conversation content available for handoff")
        workspace = Path(cwd).expanduser().resolve()
        if isinstance(destination, str) and not workspace.is_dir():
            raise ValueError(f"Destination workspace does not exist: {workspace}")
        if edits is not None and host is None:
            raise ValueError("Reviewed workspace changes require a remote host")
        if host is not None:
            from .remote import prepare, send

            if options or max_chars is not None or destination not in ("claude", "codex"):
                raise ValueError("Remote transfers need claude or codex and accept no SDK options")
            return await send(
                host, prepare(history, workspace, destination, prompt, interactive, host, edits)
            )
        if interactive:
            from .interface.terminal import open_terminal

            if options or max_chars is not None or not isinstance(destination, str):
                raise ValueError("Interactive mode needs a CLI name and accepts no SDK options")
            return await open_terminal(destination, history, prompt, workspace)
        return await run(destination, history, prompt, workspace, max_chars, **options)

    @cached_property
    def _snapshot_id(self) -> str:
        if self.source is None:
            raise ValueError("A snapshot requires a file-backed session")
        digest = sha256(self.replay.model_dump_json().encode()).hexdigest()[:24]
        return f"{_source_id(self.source)}-{digest}"

    @classmethod
    def from_snapshot(
        cls,
        snapshot: str,
        *,
        path: str | Path | None = None,
        project: str | Path | None = None,
        strict: bool = False,
    ) -> Session:
        """Reopen the reviewed transcript, rejecting changed history or a different project."""
        revision, _, budget = snapshot.rpartition("-")
        if not revision or not budget.isdecimal() or int(budget) < 1024:
            raise ValueError("Provide the snapshot from a handoff overview")
        selected = cls.load(path if path is not None else snapshot_path(snapshot), strict=strict)
        if selected._snapshot_id != revision:
            raise ValueError("History changed. Request a new overview.")
        if project is not None:
            cwd = selected.replay.cwd
            if not cwd or _project(Path(cwd)) != _project(Path(project)):
                raise ValueError("Snapshot belongs to a different project")
        return selected

    def handoff(
        self, max_chars: int = 20_000, *, page: int = 0, snapshot: str | None = None
    ) -> str:
        """Return filtered history. A snapshot binds stateless pages to this exact replay."""
        token = f"{self._snapshot_id}-{max_chars}" if self.source else None
        if snapshot and snapshot != token:
            raise ValueError("History or page size changed. Request a new overview.")
        return render_handoff(self.replay, max_chars, page=page, snapshot=token)

    @cached_property
    def messages(self) -> list[SessionMessage]:
        """Conversation text without metadata or tool-only records."""
        messages: list[SessionMessage] = []
        for _, rec in self.ordered():
            if not isinstance(rec, (UserRecord, AssistantRecord)):
                continue
            if isinstance(rec, UserRecord) and (rec.is_meta or rec.is_compact_summary):
                continue
            text = message_text(rec.message)
            if text.strip():
                messages.append(SessionMessage(role=rec.type, text=text, timestamp=rec.timestamp))
        return messages

    @property
    def tools(self) -> list[ToolCall]:
        """Tool calls paired with their results in call order."""
        return self.tool_calls()

    @property
    def usage(self) -> CostSummary:
        """Token totals and per-model usage, counting each request once."""
        return self.cost_summary()

    @property
    def cost(self) -> float | None:
        """Estimated USD for priced requests, or None if no price is available."""
        return self.usage.total_cost_usd

    @property
    def title(self) -> str:
        """Human-readable title, falling back to the first prompt."""
        return self.label()

    @property
    def model(self) -> str | None:
        """Most recent known assistant model in timeline order."""
        if self.source and self.source.suffix == ".ccsession":
            return self.replay.model
        for _, rec in reversed(self.ordered()):
            if isinstance(rec, AssistantRecord):
                model = rec.message.model
                if model and model not in ("unknown", "<synthetic>"):
                    return model
        return None

    @property
    def is_valid(self) -> bool:
        """Whether all nonblank lines parsed successfully."""
        return not self.errors

    @cached_property
    def _bounds(self) -> tuple[t.Timestamp | None, t.Timestamp | None]:
        stamps = [ts for r in self.records if (ts := _record_timestamp(r)) is not None]
        if not stamps:
            return None, None
        return min(stamps, key=sort_key), max(stamps, key=sort_key)

    @property
    def created_at(self) -> t.Timestamp | None:
        """Earliest timestamp in the normalized session."""
        return self._bounds[0]

    @property
    def duration(self) -> timedelta | None:
        """Elapsed time between the first and last timestamped records."""
        start, end = self._bounds
        if start is None or end is None:
            return None
        return sort_key(end) - sort_key(start)

    def label(self) -> str:
        """Best human-readable name: the AI-generated title, else the first real
        user prompt, else the last recorded prompt, else untitled."""
        if self.source and self.source.suffix == ".ccsession":
            return next((m.text for m in self.messages if m.role == "user"), "(untitled)")
        ai = last = None
        for rec in self.records:
            if isinstance(rec, AiTitleRecord) and rec.ai_title:
                ai = rec.ai_title
            elif isinstance(rec, LastPromptRecord) and rec.last_prompt:
                last = rec.last_prompt
        if ai:
            return ai
        for _, rec in self.ordered():
            if isinstance(rec, UserRecord):
                text = message_text(rec.message).strip()
                if text and not text.startswith("<"):
                    return text
        return last or "(untitled)"

    def info(self) -> SessionInfo:
        """One-line summary for listing/picking this investigation."""
        start, end = self._bounds
        return SessionInfo(
            id=self.source.stem if self.source else "",
            source=str(self.source) if self.source else None,
            title=self.label(),
            started=start,
            ended=end,
            records=self.record_count(),
            tool_calls=len(self.tool_calls()),
            total_cost_usd=self.cost_summary().total_cost_usd,
        )

    def record_count(self) -> int:
        """Number of source records represented by this session."""
        return len(self.records)


# --------------------------------------------------------------------------- #
# convenience loaders
# --------------------------------------------------------------------------- #
DEFAULT_PROJECTS_ROOT = (
    Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "projects"
)
"""Where Claude Code writes session transcripts, one directory per project."""

DEFAULT_CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
DEFAULT_CODEX_SESSIONS_ROOT = DEFAULT_CODEX_HOME / "sessions"
DEFAULT_CODEX_ARCHIVED_SESSIONS_ROOT = DEFAULT_CODEX_HOME / "archived_sessions"
"""Where Codex writes active and archived rollout transcripts."""


def session_files(target: str | Path) -> list[Path]:
    """Resolve a target to session files: a directory yields its ``.jsonl`` files
    (recursively, path-sorted); a single path yields just itself."""
    path = Path(target)
    return sorted(path.rglob("*.jsonl")) if path.is_dir() else [path]


def _source_id(path: Path) -> str:
    return sha256(os.fsencode(path.resolve())).hexdigest()[:20]


def snapshot_path(snapshot: str | None) -> Path:
    """Find the selected local transcript without consulting modification times."""
    if snapshot:
        key = snapshot.partition("-")[0]
        for path in _discovery_files(None, False):
            if _source_id(path) == key:
                return path
    raise ValueError("Provide the snapshot from the overview or request a new overview.")


def _discovery_files(provider: Provider | None, include_archived: bool) -> Iterator[Path]:
    if provider != "codex":
        for path in DEFAULT_PROJECTS_ROOT.rglob("*.jsonl"):
            if "subagents" not in path.relative_to(DEFAULT_PROJECTS_ROOT).parts:
                yield path
    if provider != "claude":
        yield from DEFAULT_CODEX_SESSIONS_ROOT.rglob("*.jsonl")
        if include_archived:
            yield from DEFAULT_CODEX_ARCHIVED_SESSIONS_ROOT.rglob("*.jsonl")


def default_session_files(include_archived: bool = False) -> list[Path]:
    """Discover Claude Code and Codex transcripts in their standard state roots."""
    roots = [DEFAULT_PROJECTS_ROOT, DEFAULT_CODEX_SESSIONS_ROOT]
    if include_archived:
        roots.append(DEFAULT_CODEX_ARCHIVED_SESSIONS_ROOT)
    files = {path for root in roots if root.is_dir() for path in root.rglob("*.jsonl")}
    return sorted(files)


def _codex_id(path: Path) -> str:
    """Use the ID shown by list_sessions even if the rollout file was renamed."""
    return rollout_id(iter_transcript_records(path)) or path.stem


def resolve_session_file(session: str, projects_root: Path | None = None) -> Path | None:
    """Resolve a path or literal ID prefix. Exact IDs take priority over longer matches."""
    path = Path(session).expanduser()
    if path.is_file():
        return path
    if not session.strip() or path.name != session:
        return None
    projects = projects_root or DEFAULT_PROJECTS_ROOT
    exact: set[Path] = set()
    prefixes: set[Path] = set()
    for root in (projects, DEFAULT_CODEX_SESSIONS_ROOT, DEFAULT_CODEX_ARCHIVED_SESSIONS_ROOT):
        for candidate in root.rglob("*.jsonl"):
            if not candidate.is_file():
                continue
            try:
                key = candidate.stem if root == projects else _codex_id(candidate)
            except FileNotFoundError:
                continue
            if key == session:
                exact.add(candidate)
            elif key.startswith(session):
                prefixes.add(candidate)
    matches = exact or prefixes
    if len(matches) > 1:
        raise ValueError("Ambiguous session ID. Supply a longer ID or an explicit .jsonl path.")
    return next(iter(matches), None)


def load_project(directory: str | Path, strict: bool = False) -> list[Session]:
    """Parse every .jsonl session file under a project directory (recursively)."""
    return [Session.load(p, strict=strict) for p in session_files(directory)]


def iter_raw(path: str | Path) -> Iterator[dict[str, JsonValue]]:
    """Yield raw line dicts without building models. Skips blank lines and, like
    :func:`~cc_session_core.parsing.parse.iter_records`, never raises: a byte sequence
    the file's declared encoding can't decode is replaced rather than aborting the read,
    and a line that isn't a JSON object is skipped rather than propagating a
    ``ValidationError`` (there is no typed fallback container here, unlike
    ``iter_records``'s ``ParseFailure``/``Unknown*`` variants — a malformed raw line is
    simply dropped from this stream)."""
    with Path(path).open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                yield _RAW_ADAPTER.validate_json(stripped)
            except ValidationError:
                continue
