"""Keep the ruleset file, ci.yml and the update-behind workflow in step with each other."""

import json
import os
import shutil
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


# A stand-in `gh` that answers from JSON files in $GH_FIXTURES and runs the script's own --jq
# filters through jq, so the identity and comment filters in update_behind.sh are what is tested.
# A file named fail-<key> makes that call exit 1; every call is logged to $GH_LOG.
FAKE_GH = r"""#!/bin/bash
echo "$*" >> "$GH_LOG"
filter=""
fields=""
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
    [ "${args[i]}" = --jq ] && filter=${args[i + 1]}
    [ "${args[i]}" = --json ] && fields=${args[i + 1]}
done
emit() {
    [ -e "$GH_FIXTURES/fail-${1%.json}" ] && exit 1
    local data
    # Like `gh pr list --json a,b`: an object holds only the fields that were asked for.
    if [ -n "$fields" ]; then
        data=$(jq -c --arg f "$fields" '($f | split(",")) as $k | map(with_entries(select(.key as $x | $k | index($x))))' "$GH_FIXTURES/$1")
    else
        data=$(cat "$GH_FIXTURES/$1")
    fi
    if [ -n "$filter" ]; then jq -r "$filter" <<< "$data"; else echo "$data"; fi
}
case "$*" in
    "pr list "*) emit prs.json ;;
    "api -X PUT repos/o/r/pulls/"*) [ -e "$GH_FIXTURES/fail-put-$(basename "$(dirname "$4")")" ] && exit 1; exit 0 ;;
    "api -X POST repos/o/r/issues/"*) [ -e "$GH_FIXTURES/fail-post-$(basename "$(dirname "$4")")" ] && exit 1; exit 0 ;;
    *"repos/o/r/compare/main..."*) emit "compare-$(echo "$*" | sed 's|.*main\.\.\.\([^ ]*\).*|\1|').json" ;;
    *"repos/o/r/commits/"*) emit "commit-$(echo "$*" | sed 's|.*repos/o/r/commits/\([^ ]*\).*|\1|').json" ;;
    *"repos/o/r/issues/"*"/comments"*) emit "comments-$(echo "$*" | sed 's|.*issues/\([0-9]*\)/comments.*|\1|').json" ;;
esac
"""

HEAD_DATE = "2026-12-03T10:00:00Z"
DEPENDABOT = {"is_bot": True, "login": "app/dependabot"}
PERSON = {"is_bot": False, "login": "mgd43b"}


def pr(number: int, author: dict[str, Any] = PERSON, auto_merge: bool = True) -> dict[str, Any]:
    return {
        "number": number,
        "headRefOid": f"sha{number}",
        "autoMergeRequest": {"mergeMethod": "SQUASH"} if auto_merge else None,
        "author": author,
        "headRefName": f"dependabot/docker/pin-{number}",  # the name proves nothing: only the author counts
    }


class Gh:
    """The fixture files behind the fake `gh`, and the way to run the script against them."""

    def __init__(self, root: Path) -> None:
        self.dir = root / "fixtures"
        self.dir.mkdir()
        self.log = root / "log"
        (root / "bin").mkdir()
        gh = root / "bin" / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        self.root = root

    def put(self, name: str, data: Any) -> None:
        (self.dir / name).write_text(json.dumps(data))

    def prs(
        self,
        *prs: dict[str, Any],
        behind: int = 3,
        head_date: str | None = HEAD_DATE,
        up_to_date: tuple[int, ...] = (5,),
    ) -> None:
        self.put("prs.json", list(prs))
        for p in prs:
            self.put(
                f"compare-{p['headRefOid']}.json",
                {"behind_by": 0 if p["number"] in up_to_date else behind},
            )
            self.put(
                f"commit-{p['headRefOid']}.json", {"commit": {"committer": {"date": head_date}}}
            )
            self.put(f"comments-{p['number']}.json", [])

    def comments(self, number: int, *comments: tuple[str, str], by: str = "OWNER") -> None:
        self.put(
            f"comments-{number}.json",
            [{"body": b, "created_at": d, "author_association": by} for b, d in comments],
        )

    def fail(self, key: str) -> None:
        (self.dir / f"fail-{key}").write_text("")

    def run(self, token: str = "t") -> tuple[str, str]:
        env = {
            **os.environ,
            "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
            "GH_LOG": str(self.log),
            "GH_FIXTURES": str(self.dir),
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
        return done.stdout, self.log.read_text() if self.log.exists() else ""


@pytest.fixture
def gh(tmp_path: Path) -> Gh:
    if shutil.which("jq") is None:
        pytest.skip("the stand-in gh runs the script's --jq filters through jq")
    return Gh(tmp_path)


def test_update_behind_updates_only_behind_pull_requests(gh: Gh) -> None:
    gh.prs(pr(5), pr(6), pr(7, auto_merge=False))
    out, calls = gh.run()
    assert "#5: up to date" in out
    assert "#6: 3 commits behind; branch updated" in out
    assert "api -X PUT repos/o/r/pulls/6/update-branch -f expected_head_sha=sha6" in calls
    assert "pulls/5/update-branch" not in calls
    assert "#7" not in out


def test_update_behind_without_its_secret_updates_nothing_and_passes(gh: Gh) -> None:
    gh.prs(pr(6))
    out, calls = gh.run("")
    assert "UPDATE_BEHIND_TOKEN is not set" in out
    assert calls == ""


def test_update_behind_asks_dependabot_to_rebase_instead_of_updating_its_branch(gh: Gh) -> None:
    """The defect: update-branch added a commit that is not Dependabot's and voided rule 4."""
    gh.prs(pr(6, DEPENDABOT))
    out, calls = gh.run()
    assert "#6: 3 commits behind; asked Dependabot to rebase" in out
    assert "api -X POST repos/o/r/issues/6/comments -f body=@dependabot rebase" in calls
    assert "update-branch" not in calls
    assert " -X PUT" not in calls


@pytest.mark.parametrize("login", ["dependabot", "dependabot[bot]", "app/dependabot"])
def test_update_behind_knows_the_dependabot_app_by_every_name_the_apis_give_it(
    gh: Gh, login: str
) -> None:
    gh.prs(pr(6, {"is_bot": True, "login": login}))
    out, calls = gh.run()
    assert "asked Dependabot to rebase" in out
    assert "update-branch" not in calls


def test_update_behind_does_not_ask_again_while_a_request_is_pending(gh: Gh) -> None:
    gh.prs(pr(6, DEPENDABOT))
    gh.comments(6, ("@dependabot rebase", "2026-12-03T10:05:00Z"))
    out, calls = gh.run()
    assert "#6: 3 commits behind; a Dependabot rebase is already requested" in out
    assert "-X POST" not in calls
    assert "update-branch" not in calls


@pytest.mark.parametrize(
    ("body", "stamp", "by"),
    [
        ("@dependabot rebase", "2026-12-03T09:00:00Z", "OWNER"),  # before the head: stale
        ("@dependabot rebase", HEAD_DATE, "OWNER"),  # the same second is not newer
        ("thanks, @dependabot rebase later", "2026-12-03T10:05:00Z", "OWNER"),  # not a command
        ("@dependabot recreate", "2026-12-03T10:05:00Z", "OWNER"),  # another command
        ("@dependabot rebase-not", "2026-12-03T10:05:00Z", "OWNER"),  # another command token
        ("@dependabot rebase", "2026-12-03T10:05:00Z", "NONE"),  # a stranger: Dependabot ignores it
    ],
)
def test_update_behind_asks_again_unless_a_request_that_counts_is_newer_than_the_head(
    gh: Gh, body: str, stamp: str, by: str
) -> None:
    gh.prs(pr(6, DEPENDABOT))
    gh.comments(6, (body, stamp), by=by)
    out, calls = gh.run()
    assert "#6: 3 commits behind; asked Dependabot to rebase" in out
    assert "api -X POST repos/o/r/issues/6/comments" in calls


@pytest.mark.parametrize("by", ["OWNER", "MEMBER", "COLLABORATOR"])
def test_update_behind_counts_a_request_with_a_trailing_word_from_a_writer(gh: Gh, by: str) -> None:
    gh.prs(pr(6, DEPENDABOT))
    gh.comments(6, ("@dependabot rebase please", "2026-12-03T10:05:00Z"), by=by)
    out, calls = gh.run()
    assert "a Dependabot rebase is already requested" in out
    assert "-X POST" not in calls


def test_update_behind_asks_again_when_dependabot_pushed_a_head_newer_than_its_request(
    gh: Gh,
) -> None:
    gh.prs(pr(6, DEPENDABOT), head_date="2026-12-03T11:00:00Z")
    gh.comments(6, ("@dependabot rebase", "2026-12-03T10:05:00Z"))
    out, _ = gh.run()
    assert "#6: 3 commits behind; asked Dependabot to rebase" in out


def test_update_behind_keeps_updating_every_other_pull_request(gh: Gh) -> None:
    # A person's PR on a dependabot/ branch (see pr()) and a bot that is not Dependabot are
    # updated as before; the Dependabot one is asked to rebase.
    gh.prs(pr(6, PERSON), pr(7, {"is_bot": True, "login": "app/renovate"}), pr(8, DEPENDABOT))
    out, calls = gh.run()
    assert "#6: 3 commits behind; branch updated" in out
    assert "#7: 3 commits behind; branch updated" in out
    assert "#8: 3 commits behind; asked Dependabot to rebase" in out
    assert "pulls/6/update-branch" in calls
    assert "pulls/7/update-branch" in calls
    assert "pulls/8/update-branch" not in calls
    assert "issues/6/comments" not in calls
    assert "issues/7/comments" not in calls


def test_update_behind_leaves_an_up_to_date_dependabot_pull_request_alone(gh: Gh) -> None:
    gh.prs(pr(5, DEPENDABOT))
    out, calls = gh.run()
    assert "#5: up to date" in out
    assert "-X" not in calls
    assert "issues/5" not in calls


@pytest.mark.parametrize("head_date", [None, "not a date"])
def test_update_behind_makes_no_request_when_the_head_date_is_unusable(
    gh: Gh, head_date: str | None
) -> None:
    gh.prs(pr(6, DEPENDABOT), head_date=head_date)  # None: gh prints `null` for the missing field
    out, calls = gh.run()
    assert "::warning::#6: 3 commits behind, and the Dependabot rebase request was not made" in out
    assert "-X POST" not in calls
    assert "update-branch" not in calls


def test_update_behind_warns_and_goes_on_when_a_dependabot_pr_cannot_be_read_or_commented_on(
    gh: Gh,
) -> None:
    gh.prs(pr(6, DEPENDABOT), pr(7, DEPENDABOT), pr(8, DEPENDABOT), pr(9))
    gh.fail("comments-6")
    gh.fail("commit-sha7")
    gh.fail("post-8")
    out, calls = gh.run()
    assert "::warning::#6: 3 commits behind, and the Dependabot rebase request was not made" in out
    assert "::warning::#7: 3 commits behind, and the Dependabot rebase request was not made" in out
    assert (
        "::warning::#8: 3 commits behind, and the comment asking Dependabot to rebase failed" in out
    )
    assert "#9: 3 commits behind; branch updated" in out
    assert "api -X POST repos/o/r/issues/6/comments" not in calls
    assert "api -X POST repos/o/r/issues/7/comments" not in calls
    assert "pulls/9/update-branch" in calls
