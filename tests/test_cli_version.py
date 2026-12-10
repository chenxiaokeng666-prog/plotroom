"""Exercise the installed console script without a daemon or config."""

import shutil
import subprocess
import sysconfig
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import pytest

from conftest import CHILD_TIMEOUT, child_env
from plotroom.app import cli


def test_version_flag_reports_installed_version(tmp_path: Path) -> None:
    executable = shutil.which("plotroom", path=sysconfig.get_path("scripts"))
    assert executable is not None
    result = subprocess.run(
        [executable, "--version"],
        cwd=tmp_path,
        env={**child_env(), "PLOTROOM_CONFIG": str(tmp_path / "missing.toml")},
        capture_output=True,
        text=True,
        timeout=CHILD_TIMEOUT,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"plotroom {version('plotroom')}"


@pytest.mark.parametrize(
    ("option", "output"), [("--help", "usage: plotroom"), ("--version", "plotroom unknown")]
)
def test_cli_without_installed_metadata(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], option: str, output: str
) -> None:
    def missing_version(distribution_name: str) -> str:
        raise PackageNotFoundError(distribution_name)

    monkeypatch.setattr(cli, "version", missing_version)
    with pytest.raises(SystemExit) as stopped:
        cli.main([option])
    assert stopped.value.code == 0
    assert capsys.readouterr().out.startswith(output)
