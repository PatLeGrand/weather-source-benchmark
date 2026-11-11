from click import unstyle
from typer.testing import CliRunner

import wsb
from wsb.cli import app

runner = CliRunner()


def test_help() -> None:
    assert runner.invoke(app, ["--help"]).exit_code == 0


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == wsb.__version__


def test_normalize_options_invalides() -> None:
    for args in (["--replay"], ["--since", "2026-01-01"], ["--replay", "--since", "invalide"]):
        result = runner.invoke(app, ["normalize", *args])
        assert result.exit_code == 2


def test_normalize_help() -> None:
    result = runner.invoke(app, ["normalize", "--help"], color=False)
    assert result.exit_code == 0
    output = unstyle(result.output)
    assert "--replay" in output
    assert "--since" in output
