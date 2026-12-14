# Changelog

All notable changes to `cc-session-core` are documented here.

## Unreleased

## [0.5.0] - 2026-12-14

Move a Claude Code or Codex conversation between agents, terminals and trusted computers.

- Save the active filtered conversation with `cc-session save task.ccsession` and reopen it with `Session.load`. Keep plain JSON files private.
- Start an interactive client with `cc-session open codex` or `cc-session open claude`. Recover the overview and user instruction when Claude records both handoff files.
- Use `await session.transfer(destination, prompt)` for SDKs and custom agents. Explicit character budgets now also apply to structured receivers through `continue_with`.
- Request approval through Pydantic AI, a custom host or a scoped MCP server. Default tools remain read-only.
- Transfer over SSH to a configured checkout. Check receipts after a disconnect and opt into a reviewed text patch with `--include-changes`.
- See warnings when replay omits attachments or keeps earlier history because a Codex summary was encrypted.

Read the [CLI guide](https://github.com/Magic-Man-us/cc-session-core/blob/v0.5.0/docs/cli.md), [agent tools guide](https://github.com/Magic-Man-us/cc-session-core/blob/v0.5.0/docs/agents.md) and [SSH setup](https://github.com/Magic-Man-us/cc-session-core/blob/v0.5.0/docs/remote.md).

## [0.4.1] - 2026-12-13

Preview Claude Code and Codex handoffs locally with `cc-session --handoff` before starting a new run.

- Follow the [CLI](https://github.com/Magic-Man-us/cc-session-core/blob/v0.4.1/docs/cli.md), [Python](https://github.com/Magic-Man-us/cc-session-core/blob/v0.4.1/docs/python.md) and [MCP](https://github.com/Magic-Man-us/cc-session-core/blob/v0.4.1/docs/mcp.md) guides, including a custom agent example that runs offline.
- See task-specific examples in `cc-session --help` and supported options in `cc-session continue --help`.
- Get an error for conflicting report modes or misplaced options that were previously ignored. Scripts using `--select` must supply at least one filter and `--export`. Use `--out` with `--export` or `--investigate`.
- Use a transcript path for CLI exports. The Claude Code plugin instructions now explain how to resolve a session ID through MCP first.

## [0.4.0] - 2026-12-13

Continue a Claude Code conversation in Codex or bring Codex work back to Claude Code.

### Added

- Find conversations with `Session.latest()` and `Session.discover()`. Inspect messages, tool calls, usage and estimated costs directly on a session.
- Preview a project conversation with `cc-session --handoff`. Reuse its snapshot to check tools or continue the reviewed history even if a newer session appears.
- Run `cc-session continue` with the destination agent's SDK. Use `Session.continue_with()` for configured Pydantic AI agents, OpenAI Agents SDK agents and custom async functions.
- Load filtered history on demand with `Session.as_capability()`. Compare active and pending tools through Python, the CLI or MCP.
- Export structured history locally for Pydantic AI, OpenAI and Anthropic. The optional Pax importer reads the original file.
- Select MCP handoffs by session ID, unique prefix or path. Ambiguous IDs require a more specific selection.

### Changed

- Session views and portable handoffs share a single read of the transcript. Reload to include new turns.
- Codex replay preserves structured tool results and mixed event histories, handles delayed session IDs and drops rolled-back turns with their mirrored messages.
- Portable history masks common credentials, including nested JSON in tool output. Review the preview before sharing. Free-form text can still contain sensitive data.

### Getting started

```bash
python -m pip install -U 'cc-session-core[codex,claude]'
cc-session --handoff
```

Run `cc-session continue` in your project when ready. It starts a new agent run that can change files and consume paid usage.

## [0.3.0] - 2026-12-12

### Added

- `cc_session_core.replay`: the conversation a session's model last saw, as a
  provider-neutral `Replay`. Claude Code branch selection, parallel tool results
  and compaction order; Codex rollbacks and compactions.
- `cc_session_core.replay.pydantic_ai.to_model_messages`, behind the new
  `pydantic-ai` extra, maps a replay to Pydantic AI message history.
- Typed fields the replay depends on: `AttachmentRecord.rendered`,
  `QueuedCommand.origin`, `document` and `tool_reference` content blocks,
  Codex `content_item_kinds`, `ThreadRolledBackEvent`, rollout line `metadata`
  and the inter-agent communication payload.

### Changed

- `ToolResultBlock.content`, `ImageBlock.source` and `InputImageContent.image_url`
  are optional, so one bare block no longer rejects the whole message.

### Fixed

- The `mcp` extra is pinned below 2.0. mcp 2.x renamed `FastMCP`, which broke the
  bundled server on import.

## [0.2.0] - 2026-07-25

### Added

- Native, typed parsing for Codex JSONL rollout transcripts.
- A shared discriminated transcript union that automatically routes Claude Code
  and Codex records through one model.
- Codex session auto-detection and normalization into the existing timeline,
  tool-call, usage, cost, export, and investigation views.
- Discovery of active and archived Codex sessions.
- Lossless fallback models for unknown Codex records, events, response items,
  and content variants.
- Synthetic Codex fixtures and coverage for parsing, session loading, tool
  pairing, usage accounting, and tailing.

### Changed

- Expanded Claude Code type coverage for current transcript format drift.
- Updated Pydantic and GitHub Actions dependencies.
- CI now validates Python 3.12, 3.13, and 3.14 with repository-wide Ruff,
  formatting, Pyright, tests, coverage, and package builds.

### Fixed

- Corrected cached-token accounting for normalized Codex usage.
- Created context-map output directories before writing reports.
- Replaced shared mutable model defaults with typed factories.
- Corrected package and publish job gating for release workflows.

[0.5.0]: https://github.com/Magic-Man-us/cc-session-core/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/Magic-Man-us/cc-session-core/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/Magic-Man-us/cc-session-core/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Magic-Man-us/cc-session-core/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Magic-Man-us/cc-session-core/compare/v0.1.0...v0.2.0
