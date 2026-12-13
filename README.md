# cc-session-core

[![PyPI](https://img.shields.io/pypi/v/cc-session-core.svg)](https://pypi.org/project/cc-session-core/)
[![Python versions](https://img.shields.io/pypi/pyversions/cc-session-core.svg)](https://pypi.org/project/cc-session-core/)
[![CI](https://github.com/Magic-Man-us/cc-session-core/actions/workflows/publish.yml/badge.svg)](https://github.com/Magic-Man-us/cc-session-core/actions/workflows/publish.yml)
[![codecov](https://codecov.io/gh/Magic-Man-us/cc-session-core/branch/main/graph/badge.svg)](https://codecov.io/gh/Magic-Man-us/cc-session-core)
[![Dependabot](https://img.shields.io/badge/Dependabot-enabled-brightgreen.svg)](https://github.com/Magic-Man-us/cc-session-core/blob/main/.github/dependabot.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/Magic-Man-us/cc-session-core/blob/main/LICENSE)

Typed, lossless parser for both Claude Code transcripts
(`~/.claude/projects/**/*.jsonl`) and Codex rollout transcripts
(`$CODEX_HOME/sessions/**/*.jsonl`, normally `~/.codex/sessions`), plus a
provider-neutral session-analysis layer (timeline, tool-call pairing, usage/cost)
and a context-map tool built on it.

`TRANSCRIPT_RECORD_ADAPTER` is a shared Pydantic discriminated union. Its callable
discriminator routes Claude record types (`assistant`, `user`, `system`, …) and
Codex rollout types (`session_meta`, `turn_context`, `response_item`, `event_msg`,
…) without a format flag. Each provider then has nested discriminated unions for
its own content: Claude message blocks/attachments, and Codex response items/events.
Provider-specific adapters remain available when a caller deliberately wants one
format only.

Parsing is **lossless**: models keep unknown fields (`extra="allow"`), and an
unmodeled record/block/attachment/event/response-item `type` lands in an
`Unknown*` carrier that still holds its payload—nothing is silently dropped.
This matters especially for Codex because its
[hook documentation](https://learn.chatgpt.com/docs/config-file/hooks#common-input-fields)
explicitly says the transcript format is not a stable interface. The typed
Codex model tracks the current open-source
[`RolloutItem`](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/protocol.rs)
and
[`ResponseItem`](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/models.rs)
definitions while retaining forward-compatible fallbacks.

## Install

```bash
pip install -e .          # or: uv pip install -e .
```

## Library

Parse either provider through one shared boundary:

```python
from pathlib import Path
from cc_session_core import (
    ParseFailure,
    iter_transcript_records,
    parse_transcript_line,
)

rec = parse_transcript_line(line)  # -> Claude Record | CodexRecord | unknown fallback

for rec in iter_transcript_records(Path("session.jsonl")):
    if isinstance(rec, ParseFailure):
        ...  # file, line_number, error, raw
    else:
        print(rec.type)
```

The backward-compatible Claude-only `parse_line()` / `iter_records()` API and
the explicit Codex-only `parse_codex_line()` / `iter_codex_records()` API are
also available.

Per-tool input/result resolution:

```python
from cc_session_core import parse_tool_input, parse_tool_result, tool_name_index, result_tool_name

typed_input = parse_tool_input(block.name, block.input)  # model, or raw value
index = tool_name_index(records)  # tool_use_id -> tool name
typed_result = parse_tool_result(result_tool_name(rec, index), rec.tool_use_result)
```

Analyze a whole session. `Session.load()` auto-detects the provider and returns
the same normalized timeline/tool/cost views:

```python
from cc_session_core import Session

s = Session.load("session.jsonl")
s.timeline()  # ordered, decomposed events (text / thinking / tool_use / tool_result / ...)
s.tool_calls()  # every tool_use paired with its tool_result, plus the assistant's "why"
s.cost_summary()  # token + cost rollup per model (one API request counted once)
s.label()
s.info()  # human title + one-line summary
```

For Codex, response messages, reasoning, tool calls, tool outputs, compaction,
and usage events are normalized into the canonical view. The original typed
rollout remains available as `s.codex_records` when `isinstance(s, CodexSession)`.
Codex `input_tokens` includes cached input, so normalization subtracts
`cached_input_tokens` before filling the canonical uncached-input field; totals
therefore do not double-count cache reads.

Cost uses `cc_session_core.cost.pricing` (published list rates in `EXAMPLE_PRICING`); pass your own `PriceTable` for a different valuation. Rates are a usage valuation, not a billed amount.

## Replay

`Session` reads a transcript in file order for analysis. `cc_session_core.replay`
answers a different question: what did the session's model last see? That is the
conversation to continue from.

```python
from cc_session_core.replay import load_replay

replay = load_replay("session.jsonl")  # Claude Code or Codex, auto-detected
replay.provider, replay.cwd, replay.model
for message in replay.messages:  # alternating ReplayRequest / ReplayResponse
    for part in message.parts:
        print(part.kind)  # prompt, context, summary, tool_result, text, thinking, tool_call
```

For Claude Code it follows the `parentUuid` chain behind the last message, so
rewound branches are dropped; collects the results of parallel tool calls, which
hang off side branches; and orders a compaction as its summary followed by the
messages it preserved. For Codex it replays rollbacks as Codex counts turns and
applies compactions: a readable summary replaces the history above it, while an
encrypted one cannot be read, so the history it replaced is kept instead.

Text the harness added (reminders, attachments, skill bodies, developer messages)
is a `context` part, kept apart from what the user typed. Image and document bytes
are replaced by a short marker. Sub-agent transcripts are not followed. A record
that fails validation is kept as an unknown carrier, so it still links its
neighbours, and is counted in `replay.unmodeled`.

`replay_lines(lines)` does the same for transcript text already in hand.

### Pydantic AI message history

```bash
pip install "cc-session-core[pydantic-ai]"
```

```python
from cc_session_core.replay import load_replay
from cc_session_core.replay.pydantic_ai import to_model_messages

history = to_model_messages(load_replay("session.jsonl"))
result = await agent.run("Continue from here.", message_history=history)
```

The history runs on any model. Signed or encrypted reasoning is tagged with the
provider that can read it and reaches other models as text. Every tool call is
answered: one that was interrupted gets a synthesized result. Converting the same
transcript twice gives identical messages.

## CLI

```bash
cc-session PATH [--tools] [--queries] [--audit] [--list] [--json] [--strict]
cc-session PATH --export <text|markdown|json|jsonl> [--select k=v ...] [-o OUT]
```

`PATH` is a Claude or Codex `.jsonl` file, or a directory (directories load
recursively). `--tools` lists paired tool calls; `--queries` prints the full
why/queried/returned timeline; `--list` indexes sessions in a directory;
`--audit` reports Claude schema coverage over the target (field names +
value-types only, safe to share).

`--export` writes a filtered slice of the session; `--select` narrows it (space-separated `key=comma,values`): `parts=` (`text,thinking,tool_use,tool_result,image,other`), `tools=`, `types=`, `uuids=`, `main_only=true`. `-o` writes to a file instead of stdout.

```bash
cc-session-map [TRANSCRIPTS_DIR] [-o OUT_DIR]   # default: ~/.claude/projects, .
```

Aggregates per transcript and overall: turns (main vs sidechain), tool usage, token usage by kind, server web tools, and cost; writes `map.json` and `map.csv` into `OUT_DIR`.

## MCP server

`cc-session-mcp` (stdio) exposes `list_sessions`, `session_summary`,
`tool_calls`, `export_session`, and `audit`. Session listing and lookup search
both default Claude and Codex roots. It needs the `mcp` extra
(`pip install "cc-session-core[mcp]"`). Register in a Claude Code `.mcp.json`:

```json
{
  "mcpServers": {
    "cc-session": { "command": "cc-session-mcp" }
  }
}
```

## Tests

```bash
uv sync --all-groups                                    # pytest, ruff, pyright, mcp
uv run pytest                                           # fast unit tests on frozen, scrubbed fixtures
CC_SESSION_CORPUS=~/.claude/projects uv run pytest -m corpus   # opt-in: asserts zero Unknown*/extra/parse-failures on real data
```

The corpus test is the lossless coverage gate: it fails if any real line lands in an `Unknown*` fallback, leaves a field in `model_extra`, or a modeled built-in tool result falls back to raw. Fixtures are regenerated with `python tests/_extract_fixtures.py` (`CC_SESSION_CORPUS` set); free-text, paths, and base64 are scrubbed.
