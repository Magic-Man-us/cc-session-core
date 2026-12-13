# Command-line guide

[Overview](../README.md) · [Python](python.md) · [MCP](mcp.md)

## Find the right conversation

Run these commands in your project. The base package supports every local
command here. Only continuation requires a destination SDK.

```bash
python -m pip install -U cc-session-core
cc-session --handoff
cc-session --capabilities
```

| Command | What you get |
| --- | --- |
| `cc-session` | Local timeline and usage for the latest project session |
| `cc-session --list` | Sessions across projects, newest file first |
| `cc-session --list --json` | Machine-readable listing with source paths |
| `cc-session --handoff --pick` | Choice of up to 20 recent project conversations |
| `cc-session --handoff --provider claude` | Latest Claude Code conversation in this project |
| `cc-session session.jsonl --handoff` | A preview of one file, with automatic format detection |
| `cc-session --capabilities --available-tool Read --available-tool Bash` | Used, pending and missing tool names |

Use a file path in the CLI. The [MCP tools](mcp.md) also accept session IDs.
`--provider` filters automatic discovery. Omit it when passing a path.

Discovery checks `$CLAUDE_CONFIG_DIR/projects` (normally `~/.claude/projects`)
and `$CODEX_HOME/sessions` (normally `~/.codex/sessions`). A project is a Git
checkout or, outside Git, the exact recorded working directory. Nested
repositories and separate worktrees count as different projects. Automatic
project selection skips worker sessions and conversations without usable history.

## Preview, then continue

For a Claude Code to Codex handoff, install the Codex extra, sign in to
Codex and preview the source conversation.

```bash
python -m pip install -U "cc-session-core[codex]"
cc-session --handoff --provider claude
```

Copy the value after `Snapshot` and substitute it for `TOKEN` below. If the
preview is truncated, read the numbered pages starting at 1. Page zero is the
overview. A page can begin or end in the middle of a message.

```bash
cc-session --handoff --snapshot TOKEN --page 1
cc-session --capabilities --snapshot TOKEN
```

When you're ready to start a new run, choose a destination. This sends the full
filtered history and may change files or consume paid usage.

```bash
cc-session continue --snapshot TOKEN --to codex --prompt "Finish the tests."
```

For the reverse direction, install `"cc-session-core[claude]"`, preview with
`--provider codex` and continue with `--to claude`. The destination runs in the
current directory. An explicit transcript path can point to a different project.

- Without a snapshot, `cc-session continue` selects the latest project
  conversation and switches agents. Inside a detected agent environment,
  that agent is the destination. Previews and capability checks use the same
  default source.
- `cc-session --to codex` and `cc-session --to claude` also start runs.
  Use `--handoff` for a local preview.
- A snapshot identifies the selected file and replay. If you supplied a file
  path, repeat it on subsequent commands. For automatic continuation, stay
  in the original project. A changed replay requires another preview.
- The default preview budget is 20,000 characters. Set `--max-chars` to at
  least 1,024 for previews and reuse that value when requesting pages.
  On a run, `--max-chars` stops oversized history before sending it.
  The destination's model context limit still applies.
- A pending call has no recorded result. Check the workspace before retrying.
  Missing tools are unknown until you supply available tool names.

## Inspect and export locally

Reports can contain unfiltered prompts, tool arguments and output. Check
files before sharing them. The CLI's `--export` filters a timeline. For model
input, use [portable Python exports](python.md#export-for-another-model).

```bash
cc-session session.jsonl --tools
cc-session session.jsonl --queries
cc-session session.jsonl --investigate -o investigation.md
cc-session session.jsonl --export markdown --select parts=text main_only=true -o notes.md
```

`--tools` pairs calls and results. `--queries` prints the full query timeline.
`--investigate` includes tool arguments, errors, timing and surrounding messages.
Add `--json` to a timeline, investigation, listing or audit for structured output.
Use `--strict` to stop on malformed records.

`--export` accepts `text`, `markdown`, `json` or `jsonl`. Without `-o`, output
goes to the terminal. Combine space-separated filters after `--select`.

| Filter | Example |
| --- | --- |
| Record types | `types=user,assistant` |
| Content | `parts=text,thinking,tool_use,tool_result,image,other` |
| Tool names | `tools=Read,Bash` |
| Specific records | `uuids=id1,id2` |
| Exclude sidechains | `main_only=true` |

**JSONL exports include whole matching records.** A part filter can select
a message that also contains other content. Use text, Markdown or JSON when
you need the selected parts alone.

For local reports, a directory path loads JSONL files recursively. Handoffs,
continuation, exports and investigations take a single file or use discovery.
To check Claude Code schema coverage or write a context map, run the following
on a Claude transcript directory. The map writes `map.json` and `map.csv`.

```bash
cc-session ~/.claude/projects --audit
cc-session-map ~/.claude/projects -o ./reports
```

## Troubleshooting

| Symptom | What to try |
| --- | --- |
| `cc-session` is missing | Activate the Python environment where you installed the package and run `python -m pip show cc-session-core`. |
| No matching transcript | Run `cc-session --list --json` and check the source path, project directory and provider. |
| History changed | Preview again and use the new snapshot. |
| The destination SDK is missing | Install the extra named for the destination and sign in to that agent. |
| You need a smaller context | Inspect a numbered preview page or use a filtered local export. A run's character limit rejects oversized history. |
