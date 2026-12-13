# cc-session-core

[![PyPI](https://img.shields.io/pypi/v/cc-session-core.svg)](https://pypi.org/project/cc-session-core/)
[![Python versions](https://img.shields.io/pypi/pyversions/cc-session-core.svg)](https://pypi.org/project/cc-session-core/)
[![CI](https://github.com/Magic-Man-us/cc-session-core/actions/workflows/publish.yml/badge.svg)](https://github.com/Magic-Man-us/cc-session-core/actions/workflows/publish.yml)
[![codecov](https://codecov.io/gh/Magic-Man-us/cc-session-core/branch/main/graph/badge.svg)](https://codecov.io/gh/Magic-Man-us/cc-session-core)
[![Dependabot](https://img.shields.io/badge/Dependabot-enabled-brightgreen.svg)](https://github.com/Magic-Man-us/cc-session-core/blob/main/.github/dependabot.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/Magic-Man-us/cc-session-core/blob/main/LICENSE)

Pick up a Claude Code conversation in Codex, or take Codex work back to
Claude Code. The adapter finds the active conversation for your working
directory and reconstructs it after rewinds, rollbacks and compaction.

## Continue in another agent

Install with Python 3.12 or newer, then run the command
in the project where you left off.

```bash
python -m pip install -U 'cc-session-core[codex,claude]'
cc-session continue
```

From a terminal, the latest Claude Code session opens in Codex and vice versa.
Inside a detected agent environment, the current agent is the destination.
For example, inside Codex, `--handoff`, `--capabilities` and `continue` all
select the latest Claude conversation in this project by default. Use
`--provider` to choose the source explicitly.
These are **new runs** with the destination SDK's tools and permissions.
They can change files and consume paid usage. Sign in to the destination first.

```bash
cc-session continue --pick
cc-session continue --to codex --prompt "Finish the tests."
cc-session --handoff --provider claude
```

`--pick` lets you choose among the 20 most recent project conversations.
`--handoff` previews the text locally. The preview and portable SDK handoffs
mask common credentials, including those in embedded JSON. Raw transcripts,
Pax imports and local reporting commands can include unfiltered data.
Review it before sharing because tool output and messages may still contain
sensitive data. Copy the preview's snapshot token to keep working with that
exact history even if a newer conversation appears.

```bash
cc-session --capabilities --snapshot TOKEN
cc-session --handoff --snapshot TOKEN --page 1
cc-session continue --snapshot TOKEN
```

If the preview is truncated, read the numbered pages before continuing.
Use the same `--max-chars` for each page. Continuation sends the full filtered
history and has its own optional size limit. If you supplied a file path,
repeat it alongside the token. Otherwise run from the original project.
Changed history requires a fresh preview. This also works with
`Session.from_snapshot(token)` in Python and the `snapshot` argument on
the MCP tools `handoff_session` and `session_capabilities`.

For a lightweight installation, `pip install -U cc-session-core` supports local analysis.
`cc-session --to codex` and `cc-session --to claude` are aliases for
`cc-session continue --to …`. Install the destination's SDK extra to run them.

## Continue inside Codex or Claude Code

For one interactive session, run `bin/cc-codex` or `bin/cc-claude` by absolute
path from the project. Both load the MCP integration for that invocation.
Install `uv` for the checkout scripts.

To make the tool available every time, register the local server once from
an activated Python environment.

```bash
pip install -U 'cc-session-core[mcp]'
codex mcp add cc-session -- "$(command -v cc-session-mcp)"
```

Then ask Codex directly.

> Continue where Claude left off. Check the current files and finish the pending tests.

The MCP tool `handoff_session` recognizes Codex and Claude clients and chooses
the other provider automatically. It uses the server's working directory by
default. If your client starts MCP elsewhere, pass the project's absolute
path as `project`. A project matches the same Git checkout, or the exact
working directory outside Git. Nested repositories remain separate.

Set `provider` to choose the source agent. To select a specific conversation,
pass the `id` from `list_sessions`, a unique ID prefix or the full `.jsonl`
path as `session`. Exact IDs take priority. If multiple transcripts share an
ID, use the `source` path from the listing. Explicit selections can open
other projects. Register this server only with trusted clients because its
tools can read local transcripts.

The receiving agent gets conversation history and uses its own tools and
permissions. Files, running processes, credentials and provider-native session
IDs do not transfer automatically. The preview prioritizes the user prompt and pending tools
within 20,000 characters. Native SDK runs send the full filtered conversation.
Use `--max-chars` on a run to stop before sending oversized history. The
destination model's own context limits still apply.

## Library

```python
from cc_session_core import Session

session = Session.latest(project=".")
for message in session.messages:
    print(message.role, message.text)
```

Already have a file? Use `Session.load("session.jsonl")`. Both providers work
with the same code. Session views and handoffs use the records read at load
time. Call `Session.load` again to pick up new turns. The optional Pax importer
reads the original file directly when you export.

```python
print(session.title, session.provider, session.model)
print(session.created_at, session.duration)
print(session.usage.total_tokens, session.cost)

for tool in session.tools:
    print(tool.name, tool.input, tool.result)
```

- `messages` contains user and assistant text in timeline order. Use
  `session.timeline()` for reasoning, image references, tools and system events.
- `tools` pairs each call with its output. `tool.result` is text or `None` for a
  pending call. Use `tool.result_structured` for structured data when available.
- `model` is the last known assistant model. `usage.by_model` covers all models
  with recorded requests. `cost` estimates USD for priced requests only and is
  `None` when no request has a known price. Use `session.cost_summary(price_table)`
  for custom rates.
- `created_at` and `duration` use the earliest and latest normalized event times.
  Both are `None` when timestamps are missing. Duration is a Python `timedelta`.

### Continue with another agent

In an async function, pass a destination name or a configured agent.

```python
session = Session.latest("claude", project=".")
answer = await session.continue_with("codex", "Finish the tests.")
```

For Codex, pass `config=CodexConfig(...)` and native thread options such as
`developer_instructions`. For Claude, pass `options=ClaudeAgentOptions(...)`
with your `AgentDefinition` subagents, tools or hooks. The workspace defaults
to the current directory. Override it with `cwd`.

Use `pip install -U 'cc-session-core[sdk]'` for all four agent integrations.
Pydantic AI and OpenAI Agents SDK objects receive structured history.
Pass a custom async function directly for any other agent.

```python
from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

reviewer = Agent(TestModel(custom_output_text="Reviewed"))
answer = await session.continue_with(reviewer, "Review the last change.")
```

Pass a custom async function as `session.continue_with(my_function, prompt)`.
It receives the prompt and Pydantic AI's `message_history` keyword argument.
Your SDK owns tool registration, delegation and execution.

### Check tools and load history on demand

`session.capabilities()` lists tools used in the active conversation and
tools with at least one unanswered call. Pass the receiver's current tool
names to compare them. Omit the list for unknown availability
(`missing_tools=None`). An empty list means no tools are available.

```bash
cc-session --capabilities
cc-session --capabilities --available-tool Read --available-tool Bash
```

MCP clients can call `session_capabilities` with the same source options as
`handoff_session` and an optional `available_tools` list. Names match exactly,
including namespaces. A match alone says nothing about permissions or whether
two tools accept the same arguments. Pending calls are never retried automatically.

For Pydantic AI, give the agent access to one session without sending the
whole conversation up front. Its native loader exposes `read_session_history`
and `session_capabilities` on request. The latter checks the tools visible
on the current turn.

```python
result = await agent.run(
    "Check what was left unfinished.",
    capabilities=[session.as_capability()],
)
```

Pass `defer_loading=False` to expose both tools immediately. For per-run
access control, pass a Pydantic AI capability factory that returns
`session.as_capability()` when authorized and `None` otherwise. Use
`continue_with` only when the agent should receive history immediately.
For OpenAI Agents SDK, use the receiver's own run context to check tools
with `session.capabilities(t.name for t in await agent.get_all_tools(context))`.

### Export a conversation

`await session.export(format)` runs locally. The first four formats below
omit harness context and reasoning and mask common credentials. Structured
exports use the entire filtered history. Text budgets apply to native
Codex and Claude handoffs only.

| Format | Result | Extra |
| --- | --- | --- |
| `replay` | Filtered typed conversation | None |
| `pydantic_ai` | Pydantic AI messages with repaired tool pairs | `pydantic-ai` |
| `openai` | OpenAI Responses input items | `export` |
| `anthropic` | Anthropic Messages input | `export` |
| `pax` | Original Pax import with Pax-specific notes and context | `pax` |

The provider formats use Pydantic AI's local batch encoder. No batch is
submitted. Pass `model=` to choose a provider model profile. The optional
Pax importer reads the source file directly and can include subagent
references and unfiltered content. Only use it with trusted sessions.



```python
session = Session.latest(project=".")
context = session.handoff()  # portable text for a new agent
history = session.replay  # typed conversation for a model adapter
```

Use `project` to match a recorded working directory. Omit it to search across
projects. The first access to `replay` reads the source file if discovery has
not already reconstructed it. The result is cached on the session.

### Find sessions

```python
session = Session.latest(provider="codex")
for item in Session.discover(provider="claude"):
    print(item.title, item.created_at, item.source)
```

Discovery loads sessions one at a time, most recently modified file first.
It searches `$CLAUDE_CONFIG_DIR/projects` (normally `~/.claude/projects`) and
`$CODEX_HOME/sessions` (normally `~/.codex/sessions`). Pass
`include_archived=True` to include archived Codex sessions. Pass
`root="path/to/transcripts"` to search all JSONL files under your own directory
instead. Both methods accept the same options.

Files with no recognizable records are skipped. With no matches,
`Session.discover()` yields nothing and `Session.latest()` raises
`FileNotFoundError`.

### Handle incomplete transcripts

```python
session = Session.load("session.jsonl")
if not session.is_valid:
    for error in session.errors:
        print(error)
```

By default you keep the readable records. Errors include the file name and
line number. Pass `strict=True` to raise `ValueError` on the first malformed
line of a selected session. Unknown record types are preserved and do not
count as parse failures.

### Working with individual records

Use `session.records` for normalized records. Codex sessions also keep the
original rollout in `session.codex_records`. For streaming or schema inspection,
the lower-level parsers are available directly.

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
cc-session continue [PATH] [--to codex|claude] [--pick] [--prompt TEXT]
cc-session [PATH] --to codex|claude [--prompt TEXT]
cc-session [PATH] --handoff [--provider claude|codex]
cc-session [PATH] [--tools] [--queries] [--audit] [--list] [--json] [--strict]
cc-session PATH --export <text|markdown|json|jsonl> [--select k=v ...] [-o OUT]
```

With no path, the CLI selects the latest conversation for the current working
directory. `--list` without a path lists sessions across projects.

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

`cc-session-mcp` (stdio) exposes `handoff_session`, `session_capabilities`, `list_sessions`, `session_summary`,
`investigate_session`, `tool_calls`, `export_session`, and `audit`. Session listing and lookup search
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
