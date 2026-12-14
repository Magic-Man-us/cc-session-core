# Let an agent request a transfer

**Unreleased.** Bind the conversation in your host application. The agent
can suggest a destination, next instruction, configured SSH host and
interactive mode. Your application owns consent. Pick the source explicitly
when you have more than one active conversation.

> Ask Codex on my desktop to review the failing tests in this conversation.
> Show me the transfer before starting.

Use a trusted host. A transfer can disclose sensitive text, edit files and
incur charges. Review the full filtered history when needed. A preview may
be shorter than the outgoing history. Never approve from model output.

## Custom Python agent

Register the returned async callable with your agent. This example binds a
portable file and asks the user for each decision. Run from the desired
workspace in an interactive terminal.

```python
from cc_session_core import Session
from cc_session_core.transfer import Review, transfer_tool


async def confirm(review: Review) -> bool:
    """Ask a human to review this exact request."""
    print(review.summary())
    if input("Show the outgoing history? [y/N] ").lower() == "y":
        print(review.history.model_dump_json(indent=2))
    return input("Type send to approve. ") == "send"


session = Session.load("task.ccsession")
transfer_session = transfer_tool(session, confirm)
```

For example, an async host can call
`await transfer_session("codex", "Review the tests.", host="desktop")`.
The callable captures the working directory at creation. The host can
supply `cwd=` when registering it. The model cannot replace the source,
workspace or approval callback.

## Pydantic AI

Use the existing capability with `allow_transfer=True`. Keep the returned
approval metadata tied to the original tool call. The host must pass it back
when resuming. A changed request fails the fingerprint check.

This example uses a local test model to request a transfer. It **denies**
the request so no destination starts.

```python
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults
from pydantic_ai.models.test import TestModel

from cc_session_core import Session

session = Session.load("task.ccsession")
agent = Agent(
    TestModel(call_tools=["transfer_session"], custom_output_text="Finished"),
    capabilities=[session.as_capability(allow_transfer=True, defer_loading=False)],
    output_type=[str, DeferredToolRequests],
)
result = agent.run_sync("Request a transfer.")
pending = result.output
if isinstance(pending, DeferredToolRequests):
    decisions = {}
    for call in pending.approvals:
        key = call.tool_call_id
        print(pending.metadata[key]["summary"])
        decisions[key] = False
    agent.run_sync(
        message_history=result.all_messages(),
        deferred_tool_results=DeferredToolResults(approvals=decisions, metadata=pending.metadata),
    )
```

Replace the fixed denial with a user decision in your host UI. Preserve
the bound session and capability while the request is pending. The default
`session.as_capability()` still exposes read-only tools.

## MCP clients

For a client that displays MCP elicitation forms to a person, register the
following command as a **separate** stdio server. Use absolute paths and
set the server's working directory to the destination project for local
runs or the mapped source checkout for SSH.

```bash
cc-session-mcp --transfer-source /path/to/task.ccsession
```

This server loads one file at startup and exposes `read_session_history` and
`transfer_session`. Restart it to bind a different conversation. The client
must present the approval request to the user. Only enable this mode with
a trusted client that requires a human decision. Declining, cancelling or
lacking elicitation support prevents the run. The default [MCP server](mcp.md)
remains read-only.

## Include workspace changes

For an explicitly requested remote handoff, `include_changes=True` includes
the [reviewed text patch](remote.md#bring-reviewed-text-edits) in the host
approval summary. It can contain secrets. Keep approval metadata private and
show the whole diff before granting consent. The default leaves all files
in place.

## Open a terminal or switch computers

- Omit `host` to run locally. Use a [configured host](remote.md) to transfer
  over SSH. The SDK result or remote receipt goes back to the calling agent.
- Set `interactive=True` to use a terminal. A Python host with a terminal
  waits for the client to exit. For stdio hosts, run the host inside tmux
  with `TMUX` available to its subprocesses. The tool opens a separate window.
  Its acknowledgement confirms that the window accepted the request.
  Check the window for client startup and the eventual result.
- If there is no terminal or tmux, open the file from a terminal with
  [cc-session open](cli.md#open-an-interactive-agent). There is no fallback
  to an unattended SDK call.
