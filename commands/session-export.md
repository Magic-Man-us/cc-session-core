---
description: Export a local Claude Code or Codex transcript to text, Markdown, JSON or JSONL
argument-hint: "<path.jsonl> --export <format> [--select key=value ...] [-o output]"
allowed-tools: Bash(cc-session:*)
---

Treat $ARGUMENTS as an export request. Ask for any missing transcript path
or format. The CLI accepts a JSONL file path here. For an ID or prefix, use
the MCP listing to confirm the source path first.

Run only a local export, quoting paths and values as individual arguments.
For example, `cc-session "session.jsonl" --export markdown --select parts=text -o "notes.md"`.

- Accept `text`, `markdown`, `json` or `jsonl` as the format.
- Optional filters are `parts`, `tools`, `types`, `uuids` and `main_only=true`.
  Separate filters with spaces and values within a filter with commas.
- Reject other flags and shell commands. Never start a continuation.
- Reports can contain sensitive data. JSONL includes entire matching records.

Report the written path or error. Without `-o`, return the requested output.
