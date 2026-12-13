"""Exercise the CLI entry points shown in the quickstart."""

from pathlib import Path

import pytest

from cc_session_core.interface.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "codex_rollout.jsonl"


@pytest.mark.parametrize("prefix", [[], ["continue"]])
def test_help(prefix: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    """Show examples and only the flags accepted by the command."""
    with pytest.raises(SystemExit) as exit_info:
        main([*prefix, "--help"])
    assert exit_info.value.code == 0
    help_text = capsys.readouterr().out
    assert "Examples" in help_text
    assert "--to" in help_text
    for option in ("--export", "--investigate", "--select"):
        assert (option in help_text) == (not prefix)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--max-chars", "2048"], "--max-chars requires"),
        (["--list", "--export", "json"], "choose one"),
        (["--tools", "--json"], "use --json"),
        (["--out", "notes.md"], "--out requires"),
        (["--select", "parts=text"], "--select requires"),
        (["--export", "text", "--select"], "expected at least one argument"),
        (["continue", "--export", "text"], "unrecognized arguments"),
    ],
)
def test_misplaced_options(
    arguments: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reject unsupported flags before selecting a session or starting an agent."""
    with pytest.raises(SystemExit) as exit_info:
        main(arguments)
    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err


def test_export_example(tmp_path: Path) -> None:
    """Verify the documented Markdown export with multiple filters."""
    output = tmp_path / "notes.md"
    args = [str(FIXTURE), "--export", "markdown", "--select", "parts=text", "main_only=true"]
    assert main([*args, "-o", str(output)]) == 0
    assert "Implement the Codex parser" in output.read_text()
