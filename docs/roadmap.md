# Session portability for v0.5.0

See the [CLI](cli.md), [Python](python.md), [MCP](mcp.md), [agent tools](agents.md)
and [remote transfer](remote.md) guides for setup. This document records
the design, implementation milestones and release checks.

> Continue this Claude Code conversation in Codex on my desktop. Pick up
> where we left off and finish the tests.

The user should make that request once. The host identifies the conversation,
shows what will move and asks for approval. The destination opens in the
right checkout. The original conversation stays available.

## What the user sees

A host application could present the review like this. The CLI provides a
text prompt. The desktop and its project directory are already configured.

```text
Claude Code → Codex on desktop
Project     payments · revision 84c1e9a
History     42 messages · 1 pending tool call · 68 KB
Workspace   2 modified files stay here
Next step   Finish the tests
Mode        Open an interactive terminal

[Review history]  [Review changes]  [Open in Codex]  [Cancel]
```

If the user leaves the files behind, tell the receiving agent which workspace
state is missing. If they choose changes, show the exact diff before approval.
After delivery, report where the conversation landed and whether the agent
opened. If launch fails, offer to open the saved handoff again.

### What counts as the session?

Carry the entire **active, filtered conversation**. Preserve message order,
summaries, prompts, answers, tool arguments, results and unanswered calls.
Show warnings for unreadable records, omitted attachments and incomplete
compaction history. Filtering masks common credentials but sensitive text
can remain. Let the user inspect the actual outgoing content.

Exclude discarded branches, internal instructions, reasoning, credentials
used for authentication, native session state and live processes. Each
destination uses its own account, tools and permissions. Never automatically
retry a recorded call. A large conversation can travel intact even when a
model needs to read it in pages. Clearly distinguish history available to
the agent from history already loaded into its context.

## One operation across interfaces

These interfaces require v0.5.0 or later.

| Intent | Interface |
| --- | --- |
| Take a session offline | `cc-session save task.ccsession` |
| Inspect a received file | `cc-session task.ccsession --handoff` |
| Open a local terminal | `cc-session open codex` or `cc-session open claude` |
| Open on a configured machine | `cc-session transfer desktop --to codex --interactive` |
| Ask an agent to arrange it | `transfer_session(destination="codex", host="desktop", interactive=True)` |
| Give history to an existing chat | Use the existing `handoff_session` MCP tool with the selected history |
| Run a configured agent | `await session.transfer(reviewer, prompt="Review the changes")` |

Python applications should be able to save a session, move the file by their
own means, and load it without the original transcript or provider account.

```python
import asyncio

from cc_session_core import Session

session = Session.latest(project=".")
asyncio.run(session.save("task.ccsession"))
```

On the receiving computer, run the following example from a trusted workspace.

```python
import asyncio

from cc_session_core import Session

session = Session.load("task.ccsession")
asyncio.run(session.transfer("claude", interactive=True))
```

Retain `continue_with` for callers that expect an SDK result. Reuse its runner
for execution. Keep `handoff_session` read-only. Register the new action tool
only when the host explicitly enables it and can enforce approval.

## How a transfer works

1. **Identify the source.** For “this conversation”, use the host's bound
   session or supplied history at a completed turn. If unavailable, show a
   picker. Never silently substitute the newest file. An explicit “latest”
   request may use project discovery. Freeze the selection before the tool
   call can appear in its own history.
2. **Prepare locally.** Use the existing replay and filtering code once.
   Create a versioned JSON file containing the filtered `Replay`, a transfer
   ID, optional project revision, warnings and a content digest. Keep the
   next instruction distinct from historical messages. Existing snapshot
   tokens identify local history and cannot transport it.
3. **Review and approve.** Bind the decision to the content, instruction,
   destination, workspace and action. Changed inputs require fresh review.
   A host or user grants permission outside model-generated arguments.
   Show possible model charges and edits. Cancellation sends nothing.
4. **Deliver.** Start with a private local file. For remote delivery, reuse
   an existing authenticated transport such as SSH with a configured host
   alias and project mapping. Require a compatible receiver. Validate format,
   size, version and digest before use. A digest detects corruption and
   cannot establish sender identity. Keep private payloads out of command
   arguments, logs and source control.
5. **Open or run.** Resolve the workspace on the receiver. Compare the
   receiver's currently visible tools with `Session.capabilities`. Report
   unknown availability separately from missing tools. Dispatch to the
   existing SDK runner or open an interactive client with access scoped to
   this one handoff. Use a short startup request and paged history when
   needed. Never fabricate a native transcript or overwrite an open chat.
6. **Confirm.** Return a receipt with transfer ID, destination, status and
   recovery action. Distinguish saved, delivered, opened and completed.
   On connection loss, check the receipt before retrying. If launch status
   is unknown, ask the user to check the destination before starting again.
   Provide explicit cleanup of retained handoffs.

## Milestones

Land each step independently. Keep the base package usable with Pydantic
alone. Add optional dependencies only for the integrations that need them.

- [x] **1. Portable file.** Implement save, load and CLI preview for
  `.ccsession`. Reuse `replay/portable.py` and `replay/models.py`. Validate
  incoming content against the portable subset. Reject malformed, oversized,
  unsupported or altered files before any action. No raw transcript fallback.
  **Pass when** both fixture providers round-trip after deleting the original
  in a temporary directory. Compare every filtered part and pending call.
- [x] **2. Local transfer.** Route Python and CLI through one operation over
  `agents.py` and existing Pydantic AI encoders. Support native SDKs,
  Pydantic AI, OpenAI Agents and async callables. **Pass when** a restored
  file works with each receiver, the original return contract still works
  and a context limit produces an actionable error before a paid run.
- [x] **3. Interactive terminals.** Prove both clients can read one selected
  handoff through supported launch options. Test in a real terminal early.
  **Pass when** Claude Code → Codex and Codex → Claude Code both leave a
  usable interactive prompt. If unavailable, offer a saved file and explicit
  instructions for the existing chat. Never silently switch to a paid SDK run.
- [x] **4. Another computer.** Add configured remote delivery and receipts.
  **Pass when** two isolated machines with different home directories and
  project paths can transfer both ways. Cover offline hosts, wrong checkout,
  version mismatch, interrupted delivery and duplicate requests. Confirm
  that a retry cannot launch a second agent accidentally.
- [x] **5. Agent tools.** Expose the operation via opt-in MCP and native
  Pydantic AI approval hooks. Use the same Python callable for custom agents.
  **Pass when** two concurrent conversations select the intended source,
  cancellation has no side effects, and changing the destination or payload
  invalidates approval. Keep default MCP access read-only.
- [x] **6. Optional workspace changes.** Start with explicitly reviewed
  tracked text changes against a known Git revision. Exclude untracked,
  ignored and binary files by default. List omissions. **Pass when** a
  matching checkout can apply the reviewed patch after consent and a dirty,
  conflicting or mismatched checkout remains untouched.
- [x] **7. Release verification.** Exercise the full journey below, check
  clean wheel installs, update the three guides and run repository CI.
  Publish only through the authorized release workflow.

## End-to-end release check

Start in Claude Code with a unique task, a local edit, a pending tool call
and enough history to require paging. Ask for Codex on another machine.
Review the outgoing data and explicitly include the edit. Confirm the
receiving agent can find the earliest task detail, see the edit, identify
the unanswered call and continue after a second user turn. Return the
updated conversation to Claude Code and verify the new turn appears once.
Repeat with Codex as the original source and with workspace transfer disabled.

Record which checks used fixtures, scripted SDK responses, actual interactive
clients and separate computers. A simulated run alone cannot establish
terminal or remote parity. Use paid services only with authorization.


### v0.5.0 verification record

- Automated tests exercised both fixture formats, corrupted archives, native
  Pydantic AI approval, MCP elicitation, concurrent retries, interrupted
  launches, changed approvals, incompatible versions and conflicting diffs.
- Two Linux containers with separate homes and Git checkouts communicated
  over OpenSSH on an isolated network. Both the Claude Code and Codex
  interactive clients received the opposite agent's conversation and accepted
  a second turn. Native SDK runs returned the follow-up exactly once.
- The long Claude Code source included a pending tool call. Codex read a
  numbered page and inspected the reviewed edit via a read-only fixture tool.
  The reverse handoff omitted workspace changes. A return-trip regression test
  covers Claude's handling of the two incoming file references.
- Local scripted model responses exercised real clients without paid inference.
  These tests cover separate container hosts on one physical computer. They
  do not measure model reasoning or establish compatibility with every terminal.
