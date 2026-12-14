# Bring history into an open chat

[Overview](../README.md) · [CLI](cli.md) · [Python](python.md) · [Agent tools](agents.md)

Use MCP to let your current Codex or Claude Code chat read a previous
conversation. The server reads local files. Your current agent decides how
to use the returned history under its own permissions.

**Connect only trusted clients.** Explicit selections can read transcripts
from other projects. Reports and exports may contain private text and tool
output. Your client may send returned content to its model.

## Connect the server

Activate your Python environment and install the server.

```bash
python -m pip install -U "cc-session-core[mcp]"
```

**Codex** users can register it from a POSIX shell.

```bash
codex mcp add cc-session -- "$(command -v cc-session-mcp)"
```

**Claude Code** users can merge this entry into the project's `.mcp.json`.
Use the absolute executable path if your client doesn't inherit the activated
environment. Keep machine-specific paths out of shared configuration.

```json
{
  "mcpServers": {
    "cc-session": {
      "command": "cc-session-mcp"
    }
  }
}
```

Start a new chat in your project and approve the server if prompted. Look
for `handoff_session` in the available tools. If it's missing, check that
the client can launch `cc-session-mcp` from the environment you installed into.

## Ask for a handoff

In Codex, try this request.

> Use handoff_session to read the latest Claude Code conversation for this
> project. Summarize the remaining work and check the files before editing.

In Claude Code, try the reverse.

> Read the latest Codex handoff. Compare pending tool calls with the current
> workspace and tell me which tests still need to run.

`handoff_session` and `session_capabilities` infer the opposite source for
recognized clients. Set `provider` to `claude` or `codex` to choose explicitly.
The project defaults to the server's working directory. Pass the absolute
`project` path if the server starts elsewhere.

1. Use `list_sessions` to find a specific conversation. Pass its ID, a unique
   prefix or a JSONL path as `session`. Exact IDs win. For duplicate IDs use
   the listing's `source` path.
2. Call `handoff_session` for an overview. If truncated, request `page=1`
   and subsequent pages with the overview's `snapshot` token. Repeat an
   explicit `session` selection on each page. Refresh if history changes.
3. Pass the same snapshot and the receiver's `available_tools` names to
   `session_capabilities`. A missing result doesn't mean an action failed.
   Verify the workspace before repeating any recorded action.

**Unreleased.** Pass the absolute path of a [portable file](cli.md#move-a-conversation-offline)
as `session` to `handoff_session` or `session_capabilities`. The file must be
accessible to the server. Portable files stay out of automatic discovery.

For local analysis, use `session_summary`, `investigate_session`, `tool_calls`
or `export_session`. Use `audit` for Claude Code schema coverage.

## Try a checkout for one invocation

After [development setup](../CONTRIBUTING.md), launch the checkout's
`bin/cc-codex` or `bin/cc-claude` by absolute path from the target project.
These wrappers use the checkout for that invocation. The Claude Code plugin
also includes a [session export command](../commands/session-export.md).
