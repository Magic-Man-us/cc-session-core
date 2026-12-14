# Continue on another computer

**Unreleased.** Install the same development build on both computers.
This guide assumes a trusted SSH account and a Git checkout on each side.
For a manual transfer without SSH, use [a portable file](cli.md#move-a-conversation-offline).

## Connect your checkouts

1. On the sending computer, choose an existing SSH alias such as `office-pc`.
   Confirm `ssh -oBatchMode=yes -oStrictHostKeyChecking=yes office-pc cc-session --help`
   works without a password prompt. The receiver needs `cc-session` on the
   noninteractive SSH path.
2. Install and sign in to the destination agent on the receiving machine.
   SDK runs use the corresponding `codex` or `claude` extra. Interactive
   runs need the agent CLI. Interactive Codex also needs the `mcp` extra.
3. Create `~/.config/cc-session/config.toml` on each machine. Use the same
   project name with each machine's own absolute checkout root.

On the laptop, configure the destination and local project.

```toml
[hosts]
desktop = "office-pc"

[projects]
payments = "/home/alex/work/payments"
```

On the desktop, map the same name to the receiving checkout.

```toml
[projects]
payments = "/srv/projects/payments"
```

For transfers in reverse, add a `[hosts]` mapping on the desktop too.
Check both repositories are at the same commit. Run from the mapped root.
Use a clean receiving checkout. Existing edits there are visible to the
agent. Local uncommitted changes stay on the sender by default.

## Review, then send

To continue Claude Code work in an interactive remote Codex terminal, run

```bash
cc-session transfer desktop --to codex --interactive --pick
```

The picker defaults to the other provider. You can also supply an exact
source file. For example, to continue a saved Codex conversation with the
Claude SDK, run

```bash
cc-session transfer desktop task.ccsession --to claude --prompt "Review the tests."
```

Type `review` to inspect the actual outgoing request. Enter cancels before
any connection. Type `send` to approve. Sensitive content can survive filtering.
The new instruction is sent as written. A run can cost money and change files.
Interactive sessions occupy the current terminal until exit.

## Bring reviewed text edits

From the sending checkout, add `--include-changes` to a remote transfer.

```bash
cc-session transfer desktop --to codex --pick --interactive --include-changes
```

The CLI prints the **unmasked patch** and omitted paths before asking for
approval. Check for sensitive text in both added and removed lines. Cancel
if the review is incomplete. The patch is retained with the remote request
until you remove it. Omitted filenames remain on the sender.

- Includes staged and unstaged modifications to existing tracked UTF-8 text
  files relative to HEAD. The receiver applies them as unstaged changes.
- Excludes new, deleted, renamed, ignored, untracked, binary and symlink
  entries, permission changes and files over 1 MiB. The combined patch
  also has a 1 MiB limit.
- Requires the same Git revision and a clean receiver, including no untracked
  files. A change to the reviewed patch requires fresh approval. The receiver
  checks the entire patch before applying it. No automatic commit or push.
- If the agent fails after application, inspect the receiving checkout.
  The edits remain there. Removing a receipt never reverses file changes.

For a Python host, import `changes` from `cc_session_core.workspace`, capture
`edits = changes()` and show `edits.review()` to the user. After approval,
use `await session.transfer("codex", host="desktop", edits=edits)`.
Agent tools can request `include_changes=True` with a remote host. Only
enable this with clients that can display the complete approval request.

## Check or remove a transfer

Copy the full transfer ID. Replace `ID` in the following commands.

```bash
cc-session receipt desktop ID
cc-session receipt desktop ID --forget
```

| Status | Meaning |
| --- | --- |
| `delivered` | Validated and stored. The receiver has not claimed a launch. |
| `starting` | A run claimed the request. Check the destination before taking action. |
| `opened` | The interactive client process started. |
| `completed` | The SDK returned or the interactive client exited successfully. |
| `uncertain` | The launch or run failed after the receiver claimed it. Inspect the workspace. |
| `forgotten` | The receiver removed the payload and retained a duplicate marker. |

Identical requests share an ID. Repeating a delivered request can start it
once. Repeating a claimed request returns its status. After a disconnect,
check the receipt before retrying. A changed source, instruction, destination,
revision or mode creates a new request and can start another run.

The receiver stores filtered history and the instruction in a private local
SQLite database under `~/.local/share/cc-session`. Use `--forget` to remove
the stored content. This leaves native client history and any running agent
untouched. The receiver's own account, tools and permissions govern execution.

## Python hosts

See [agent tools](agents.md) for host-managed approval.

Inside an async function, use `await session.transfer("codex", host="desktop")`.
Add `interactive=True` when attached to a terminal. The call immediately
authorizes delivery and launch. Obtain user approval in your application
first. The returned receipt has `transfer_id`, `status` and, on the first
successful SDK run, `output`. Use `await remote.receipt("desktop", transfer_id)`
with `from cc_session_core import remote` to check status later.
