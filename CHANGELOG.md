# Changelog

All notable changes to `cc-session-core` are documented here.

## Unreleased

- Mask common credentials in nested JSON, including inline and multiline tool output.
- Count a Codex prompt and its UI copy as one turn even when context is mixed in.
- Resolve delayed Codex session IDs consistently and exclude workers from automatic discovery.
- Use the same source for CLI previews, capability checks and continuation inside either agent.
- Preserve structured Codex tool outputs and recover messages in mixed event and response logs.

- Select MCP handoffs and tool checks by listed session ID or unique prefix.
  Ambiguous IDs now require a longer prefix or the transcript path.
- Read a transcript once for analysis and handoff. Reload to include newer turns.
- Recover conversations from older Codex rollouts that only contain message events.

- Reuse a handoff snapshot for continuation or tool checks. Refuse changed history.

- Check active tool use and pending calls in Python, the CLI and MCP.
  Pydantic AI agents can load filtered history and compare live tools on demand.
- Preserve Codex tool searches with matching IDs and ignore late results for rolled-back calls.

- Both continuation commands use the same SDK path. Pass custom agents or
  async functions directly. The experimental agent registry has been removed.
- Mask common authorization headers, password flags and AWS secret keys.
- Bind preview pages to one transcript revision. SDK runs include full
  filtered history and reject an exceeded explicit character limit.

- Run `cc-session continue` with the Codex or Claude Agent SDK, or pass a
  Pydantic AI agent, OpenAI Agents SDK agent or async handler to `continue_with`.
- Export provider histories locally with Pydantic AI. Pax imports are opt-in.
- Match Git checkouts, select sessions interactively, page through filtered
  history and mask common credentials in portable handoffs.
- Recognize Claude SDK request metadata, cost counters and context snapshots.

- Continue work across providers with project discovery, `session.replay`,
  `session.handoff()`, the CLI flags `--to` and `--handoff`, and the MCP tool
  `handoff_session`. Launch Codex with `bin/cc-codex` for a temporary integration.
- Find local Claude Code and Codex conversations with `Session.latest()` and
  `Session.discover()`, optionally filtered by provider.
- Read conversation text, tool results, usage, estimated cost, timing and
  validation status directly from a loaded session. Existing methods still work.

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

[0.3.0]: https://github.com/Magic-Man-us/cc-session-core/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Magic-Man-us/cc-session-core/compare/v0.1.0...v0.2.0
