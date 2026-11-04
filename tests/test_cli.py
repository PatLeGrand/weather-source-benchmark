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
