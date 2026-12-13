# Contributing

Use Python 3.12+ and uv. Run these from a terminal with Git installed.

```bash
git clone https://github.com/Magic-Man-us/cc-session-core.git
cd cc-session-core
uv sync --all-groups
uv run cc-session tests/fixtures/codex_rollout.jsonl --handoff
```

The fixture works without a local agent account. To reproduce a problem,
start with a small synthetic transcript in `tests/fixtures/` and add a test
under `tests/`. Include the agent, package version, command, expected result
and observed behavior in an [issue](https://github.com/Magic-Man-us/cc-session-core/issues).
Keep private transcripts, paths, credentials and tool output out of reports
and commits. Review generated fixtures manually.

## Where to make changes

Start in [src/cc_session_core](src/cc_session_core).

- `session.py` provides the public API and discovery.
- `replay/` reconstructs active history. `agents.py` delegates runs to SDKs.
- `interface/` contains CLI and MCP entry points. `report/` renders local views.

For shared behavior, exercise both Claude Code and Codex inputs. Update the
relevant [guide](README.md) and [changelog](CHANGELOG.md).

## Check your change

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv build
```

Optional corpus tests use `CC_SESSION_CORPUS` pointing to a local Claude Code
transcript directory. Leave it unset for the fixture suite.
