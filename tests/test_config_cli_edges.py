"""Configuration, the CLI and the install docs at their edges: home paths, clerk headings, SQLite."""

from pathlib import Path

import pytest

from plotroom.app.clerk_import import parse_ledger
from plotroom.app.config import ConfigError, load_config
from plotroom.app.daemon_start import daemon_env
from plotroom.app.sqlite_floor import floor_problem

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
LEDGER = (Path(__file__).parent / "fixtures" / "clerk_import" / "ledger.md").read_text()
UNKNOWN_HOME = "~plotroom-nonexistent-user/plotroom"


# The quick-start Python selector can leave the daemon unready.
# `--managed-python` only requires a uv-managed interpreter; an older managed 3.14 patch release
# (3.14.4 bundles SQLite 3.50.4) satisfies it, and uv does not upgrade it.


def test_the_sqlite_floor_diagnostic_says_how_to_upgrade_a_managed_python() -> None:
    problem = floor_problem("3.50.4")
    assert problem is not None
    assert "uv python install" in problem, problem
    assert "--upgrade" in problem, problem


def test_the_quick_start_upgrades_an_older_managed_python_before_installing() -> None:
    start = README.index("## Quick start")
    quick_start = README[start : README.index("<details>", start)]
    assert "uv python install 3.14 --upgrade" in quick_start


# Clerk import silently drops open PRs under a valid Markdown heading.


def test_an_open_prs_heading_with_closing_hashes_is_imported() -> None:
    _, pulls, skips = parse_ledger(LEDGER)
    assert [row["pr"] for row in pulls] == [41, 42, 43]
    decorated = LEDGER.replace("## Open PRs\n", "## Open PRs ##\n", 1)
    assert decorated != LEDGER
    _, decorated_pulls, decorated_skips = parse_ledger(decorated)
    assert decorated_skips == skips
    assert [row["pr"] for row in decorated_pulls] == [41, 42, 43]


# An unknown home directory in daemon configuration causes a traceback.


@pytest.mark.parametrize("setting", ["data_dir", "backup_dir"])
def test_an_unknown_home_directory_is_a_configuration_error(tmp_path: Path, setting: str) -> None:
    lines = [f'data_dir = "{(tmp_path / "data").as_posix()}"', "[projects.demo]"]
    if setting == "data_dir":
        lines[0] = f'data_dir = "{UNKNOWN_HOME}"'
    else:
        lines.insert(1, f'backup_dir = "{UNKNOWN_HOME}"')
    config = tmp_path / "config.toml"
    config.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=setting):
        load_config(config, {})


def test_a_home_name_with_a_nul_is_a_configuration_error(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('data_dir = "~a\\u0000b/data"\n[projects.demo]\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="data_dir"):
        load_config(config, {})


def test_an_on_demand_daemon_refuses_an_unknown_home_in_its_config_path() -> None:
    with pytest.raises(ConfigError, match="PLOTROOM_CONFIG"):
        daemon_env({"PLOTROOM_CONFIG": f"{UNKNOWN_HOME}/config.toml"})
