"""Exercise the installed console script without a daemon or config."""

import shutil
import subprocess
import sysconfig
from importlib.metadata import version
from pathlib import Path

from conftest import CHILD_TIMEOUT, child_env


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
