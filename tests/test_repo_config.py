"""Keep the ruleset file, ci.yml and the update-behind workflow in step with each other."""

import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ACTIONS_APP = 15368


def ruleset() -> dict[str, Any]:
    return cast("dict[str, Any]", json.loads((ROOT / ".github/rulesets/main.json").read_text()))


def ci_check_names() -> set[str]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    names: set[str] = set()
    for job in workflow["jobs"].values():
        name = str(job.get("name", ""))
        matrix = job.get("strategy", {}).get("matrix", {})
        if "${{ matrix.python }}" in name:
            names.update(name.replace("${{ matrix.python }}", v) for v in matrix["python"])
        else:
            names.add(name)
    return names


def rule(kind: str) -> dict[str, Any]:
    return next(r for r in ruleset()["rules"] if r["type"] == kind)


def test_required_checks_are_ci_jobs_and_never_the_kody_check() -> None:
    checks = rule("required_status_checks")["parameters"]["required_status_checks"]
    contexts = [c["context"] for c in checks]
    assert contexts == ["check (python 3.14)", "check (python 3.15)", "Merge gate"]
    assert set(contexts) <= ci_check_names()
    assert all(c["integration_id"] == ACTIONS_APP for c in checks)
    assert "Kody Code Review" not in contexts


def test_ruleset_is_public_safe_and_matches_the_documented_policy() -> None:
    data = ruleset()
    assert data["bypass_actors"] == []
    assert data["enforcement"] == "active"
    assert data["conditions"]["ref_name"]["include"] == ["~DEFAULT_BRANCH"]
    pull = rule("pull_request")["parameters"]
    assert pull["required_approving_review_count"] == 0
    assert pull["required_review_thread_resolution"] is True
    assert pull["allowed_merge_methods"] == ["merge"]
    assert {r["type"] for r in data["rules"]} >= {"deletion", "non_fast_forward"}


def test_strict_policy_comes_with_the_update_behind_workflow() -> None:
    assert rule("required_status_checks")["parameters"]["strict_required_status_checks_policy"]
    workflow = yaml.safe_load((ROOT / ".github/workflows/update-behind.yml").read_text())
    assert workflow["permissions"] == {"contents": "read"}
    checkout = workflow["jobs"]["update"]["steps"][0]
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert checkout["with"]["sparse-checkout"] == "scripts/update_behind.sh"
    assert "pull_request_target" not in workflow[True]


@pytest.fixture
def fake_gh(tmp_path: Path) -> Path:
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/bin/bash\n"
        'echo "$*" >> "$GH_LOG"\n'
        'case "$1 $2" in\n'
        '  "pr list") printf "5 aaa\\n6 bbb\\n" ;;\n'
        '  "api repos/o/r/compare/main...aaa") echo 0 ;;\n'
        '  "api repos/o/r/compare/main...bbb") echo 3 ;;\n'
        "esac\n"
    )
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    return tmp_path


def run_update(tmp_path: Path, token: str) -> tuple[str, str]:
    log = tmp_path / "log"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GH_LOG": str(log),
        "GITHUB_REPOSITORY": "o/r",
        "GH_TOKEN": token,
    }
    done = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/update_behind.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout, log.read_text() if log.exists() else ""


def test_update_behind_updates_only_behind_pull_requests(fake_gh: Path) -> None:
    out, calls = run_update(fake_gh, "t")
    assert "#5: up to date" in out
    assert "#6: 3 commits behind; branch updated" in out
    assert "api -X PUT repos/o/r/pulls/6/update-branch -f expected_head_sha=bbb" in calls
    assert "pulls/5/update-branch" not in calls


def test_update_behind_without_its_secret_updates_nothing_and_passes(fake_gh: Path) -> None:
    out, calls = run_update(fake_gh, "")
    assert "UPDATE_BEHIND_TOKEN is not set" in out
    assert calls == ""
