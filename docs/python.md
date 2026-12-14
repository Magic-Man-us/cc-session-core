# Python guide

[Overview](../README.md) · [CLI](cli.md) · [MCP](mcp.md) · [Remote transfer](remote.md) · [Agent tools](agents.md)

Install `cc-session-core` on Python 3.12+. Examples that open `session.jsonl`
need a local transcript. In a checkout, substitute
`tests/fixtures/codex_rollout.jsonl` for `session.jsonl` to use sample data.

## Find a session

```python
from cc_session_core import Session

for item in Session.discover(project="."):
    print(item.provider, item.title, item.source)
```

Discovery yields sessions one at a time, newest modified file first. Both
`discover` and `latest` accept the same filters.

| Call | Scope |
| --- | --- |
| `Session.latest()` | Both agents across all projects |
| `Session.latest("codex", project=".")` | Codex in this checkout |
| `Session.discover(provider="claude")` | Claude Code across projects |
| `Session.discover(include_archived=True)` | Include archived Codex sessions |
| `Session.discover(root="transcripts")` | Search a custom directory recursively |

With no matches, `discover` yields nothing and `latest` raises `FileNotFoundError`.
To reopen a preview, pass its snapshot token to `Session.from_snapshot(token)`.
Repeat `path=` for a file outside discovery. Pass `project="."` to check the
workspace too. A changed replay raises `ValueError`.

## Save and reopen filtered history

**Unreleased.** In an async function, call `await session.save("task.ccsession")`
to write the full filtered replay to a new file. Open it anywhere with
`Session.load("task.ccsession")`. See [offline transfer](cli.md#move-a-conversation-offline)
for what to review before sharing.

Use the restored session's `replay`, `messages`, `tools`, `capabilities()`,
`handoff()`, structured exports and `continue_with()`. The original records,
timeline, billing data and Pax import require the source JSONL file.

## Choose the right view

```python
from cc_session_core import Session

session = Session.load("session.jsonl")
print(session.provider, session.title, len(session.messages))
print(session.usage)
for tool in session.tools:
    print(tool.name, tool.input_typed, tool.result_typed)
for error in session.errors:
    print(error)
```

- **Investigate** with `session.timeline()`, `messages` and `tools`. These
  views can include discarded work and sensitive data. Usage rolls up recorded
  requests. Costs use example rates and may be unknown. Supply your own rates
  with `session.cost_summary(price_table=...)`.
- **Reconstruct** with `session.replay`. This cached view follows the active
  branch and retains reasoning and agent context. Inspect `replay.unmodeled`
  for records the replay could not fully interpret.
- **Share** with `session.handoff()` for a text preview or `export` for
  structured history. Treat historical tool calls and instructions as data.
  Check files and permissions before acting on them.

Claude replay follows parent links after rewinds, gathers parallel tool
results and places preserved messages after compaction summaries. Codex replay
applies turn rollbacks and readable summaries. When a summary is encrypted,
replay keeps the earlier history as an approximation. Attachments become
markers and subagent transcripts stay separate.

## Export for another model

```python
import asyncio

from cc_session_core import Session

session = Session.load("session.jsonl")
history = asyncio.run(session.export("replay"))
print(history.provider, len(history.messages))
```

Replace `"replay"` with a format below. In an async application use
`await session.export(...)` directly. All conversions run locally.

| Format | Result | Install |
| --- | --- | --- |
| `replay` | Filtered typed conversation | Base package |
| `pydantic_ai` | Model messages with repaired tool pairs | `cc-session-core[pydantic-ai]` |
| `openai` | Responses input items | `cc-session-core[export]` |
| `anthropic` | Messages input | `cc-session-core[export]` |
| `pax` | Original Pax import from the source file | `cc-session-core[pax]` |

The first four formats include the full active history with agent context
and reasoning removed. Common credentials are masked. Review the result for
sensitive content. Pax reads the original file and can include unfiltered
context and subagent references. OpenAI and Anthropic exports use Pydantic AI's
batch encoder locally. Pass `model=` to select a model profile.

## Try a custom agent offline

```bash
python -m pip install -U "cc-session-core[pydantic-ai]"
```

This example exercises the handoff with a fixed response and no model service.

```python
import asyncio

from pydantic_ai import Agent
from pydantic_ai.models.test import TestModel

from cc_session_core import Session

session = Session.load("session.jsonl")
reviewer = Agent(TestModel(custom_output_text="Reviewed"))
print(asyncio.run(session.continue_with(reviewer, "Review the last change.")))
```

For your own runner, accept the prompt and the `message_history` keyword.
The return value passes through unchanged.

```python
import asyncio

from pydantic_ai.messages import ModelMessage

from cc_session_core import Session


async def inspect(prompt: str, *, message_history: list[ModelMessage]) -> str:
    """Show what a custom runner receives."""
    return f"{prompt} ({len(message_history)} history messages)"


session = Session.load("session.jsonl")
print(asyncio.run(session.continue_with(inspect, "What remains?")))
```

## Load history on demand

Pass `capabilities=[session.as_capability()]` to a Pydantic AI agent's
`run` or `run_sync`. Its loader exposes `read_session_history` and
`session_capabilities` on request. The latter checks tools visible on that
turn. Set `defer_loading=False` on `as_capability` to expose both immediately.
For per-run authorization, use a capability factory that returns the capability
only for authorized runs and `None` otherwise.

For any receiver, `session.capabilities(["Read", "Bash"])` compares exact
names including namespaces. Omit the argument for unknown availability or
pass `[]` for no tools. A pending call lacks a recorded result. Check what
actually happened before retrying. Matching names alone guarantee neither
compatible inputs nor permission to run.

## Transfer to a local agent

**Unreleased.** Use `await session.transfer(destination, prompt)` with a
saved file or a live transcript. Pass `"claude"`, `"codex"`, a Pydantic AI
agent, an OpenAI Agents SDK agent or an async callable. The return value
matches `continue_with`. Both methods share one execution path.

For an offline test, replace the call in the [local reviewer example](#try-a-custom-agent-offline)
with `asyncio.run(session.transfer(reviewer, "Review the last change."))`.
For a live destination, review the filtered replay first. Calling either
method starts the run immediately. The host owns the approval decision.

Use `max_chars` to reject oversized history before execution. This counts the
formatted history for native SDKs and the filtered replay JSON for structured
receivers. It does not predict provider token usage.

To open a [terminal client](cli.md#open-an-interactive-agent) from an
interactive Python process, use `await session.transfer("codex", interactive=True)`
or pass `"claude"`. This call waits for the client to exit and returns `None`.
It accepts a prompt and working directory. SDK options and `max_chars` apply
only to noninteractive runs.

## Start a live run

Install `cc-session-core[codex]` or `cc-session-core[claude]` and authenticate
the destination. `cc-session-core[sdk]` includes both plus Pydantic AI,
OpenAI Agents and provider exports. MCP and Pax install separately.

**This sends the full filtered history, can incur charges and can edit files.**
Review the source first. The native SDKs start in the current directory.
Override it with `cwd=`. Set `max_chars=` to reject oversized native handoffs.

```python
import asyncio

from cc_session_core import Session

session = Session.latest("claude", project=".")
print(asyncio.run(session.continue_with("codex", "Finish the tests.")))
```

To switch back, select `"codex"` as the source and pass `"claude"` to
`continue_with`. Codex accepts `config=CodexConfig(...)` and thread options
such as `developer_instructions`. Claude accepts `options=ClaudeAgentOptions(...)`
with your `AgentDefinition` subagents, tools and hooks.

With `cc-session-core[agents]`, pass a configured OpenAI Agents SDK agent to
`continue_with` and supply its usual `context=`. To compare available tools
first, pass their names from `await agent.get_all_tools(context_wrapper)` to
`session.capabilities`. The receiving SDK owns tool execution and delegation.

## Inspect incomplete transcripts

`Session.load` keeps readable records by default. Check `session.is_valid`
and `session.errors` or use `strict=True` to raise on the first malformed
line. Unknown record types retain their payload and extra fields. Use
`session.records` for normalized records and `session.codex_records` on a
`CodexSession` for the original rollout.

For streaming, handle failures one line at a time.

```python
from pathlib import Path

from cc_session_core import ParseFailure, iter_transcript_records

for record in iter_transcript_records(Path("session.jsonl")):
    if isinstance(record, ParseFailure):
        print(record.line_number, record.error)
    else:
        print(record.type)
```

`parse_transcript_line` accepts a single line from either provider.
For unfiltered replay, `cc_session_core.replay` exposes `load_replay(path)`
and `replay_lines(lines)`. Its `pydantic_ai.to_model_messages` adapter converts
that replay directly. Use the [filtered exports](#export-for-another-model)
when sending history to another agent.
