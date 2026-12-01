"""Re-run the failed Merge gate job of a PR once the rule would pass.

That is once the Kody review it was waiting for exists or the release hold has ended.

    scripts/merge_gate_rerun.py --pr <number> | --sha <commit> | --all-open

The Merge gate job runs when CI runs, which is before Kody finishes its one review. This runs from
the default branch (never from PR code) when Kody finishes, a review is submitted, a PR is opened
or edited, or main's CI completes. For each open PR it reads the latest completed pull-request CI
run, and re-runs only the `Merge gate` job when that job did not succeed and the rule would now
pass (`scripts/merge_gate.py`), so a rerun cannot loop on a PR that stays refused. A run that is
still going is left alone: its gate job reads the live state when it gets there, and the run's
completion raises another look. A PR with no CI run yet is skipped: its push starts one.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, cast

from merge_gate import KODY_APP_ID, GateError, Rest, client, evaluate

GATE_JOB = "Merge gate"
CI_WORKFLOW = "ci.yml"
MAX_ATTEMPTS = 5


def open_prs(
    rest: Rest, repo: str, pr: int | None, sha: str | None, all_open: bool
) -> list[dict[str, Any]]:
    """The open PRs to look at: the named one, those that contain the commit, or all of them."""
    base = f"/repos/{repo}"
    if pr is not None:
        found: Any = [rest(f"{base}/pulls/{pr}")]
    elif sha:
        found = rest(f"{base}/commits/{sha}/pulls?per_page=100")
    elif all_open:
        found = rest(f"{base}/pulls?state=open&per_page=100")
    else:
        raise GateError("need --pr, --sha or --all-open")
    if not isinstance(found, list):
        raise GateError("unexpected GitHub answer for the pull request lookup")
    return [p for p in cast("list[dict[str, Any]]", found) if p.get("state") == "open"]


def decide(rest: Rest, repo: str, pull: dict[str, Any]) -> tuple[str, str | None]:
    """Return (message, job id to re-run or None)."""
    number = pull["number"]
    head = pull["head"]["sha"]
    base = f"/repos/{repo}"
    runs = rest(
        f"{base}/actions/workflows/{CI_WORKFLOW}/runs?head_sha={head}&event=pull_request&per_page=100"
    )
    items = runs.get("workflow_runs") if isinstance(runs, dict) else None
    if not isinstance(items, list):
        raise GateError("unexpected GitHub answer for the CI runs")
    # Two pull requests can share a head sha: take the newest run that belongs to this one.
    mine = [
        r
        for r in cast("list[dict[str, Any]]", items)
        if any(
            isinstance(p, dict) and p.get("number") == number for p in r.get("pull_requests") or []
        )
    ]
    if not mine:
        return f"#{number}: no {CI_WORKFLOW} run of this pull request on {head[:8]}; skipped", None
    run = mine[0]
    if run.get("status") != "completed":
        return f"#{number}: CI run {run.get('id')} is {run.get('status')}; its gate job reads the state when it runs", None
    if int(run.get("run_attempt", 1)) >= MAX_ATTEMPTS:
        return f"#{number}: the gate was already re-run {MAX_ATTEMPTS - 1} times; leaving it", None
    jobs = rest(f"{base}/actions/runs/{run['id']}/jobs?per_page=100").get("jobs")
    if not isinstance(jobs, list):
        raise GateError("unexpected GitHub answer for the run's jobs")
    gate = next((j for j in cast("list[dict[str, Any]]", jobs) if j.get("name") == GATE_JOB), None)
    if gate is None:
        return f"#{number}: CI run {run['id']} has no {GATE_JOB} job; skipped", None
    if gate.get("conclusion") == "success":
        return f"#{number}: {GATE_JOB} already passed", None
    return f"#{number}: {GATE_JOB} did not pass in CI run {run['id']}", str(gate["id"])


def post(token: str, api_url: str, repo: str, job: str) -> None:
    request = urllib.request.Request(  # noqa: S310 - https GitHub API only
        f"{api_url}/repos/{repo}/actions/jobs/{job}/rerun",
        data=json.dumps({}).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "plotroom-merge-gate",
        },
    )
    urllib.request.urlopen(request, timeout=30).close()  # noqa: S310


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--pr", type=int)
    parser.add_argument("--sha")
    parser.add_argument("--all-open", action="store_true")
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN", "")
    owner, _, name = args.repo.partition("/")
    if not owner or not name or not token:
        print("::error title=Merge gate re-run::need --repo owner/name and GITHUB_TOKEN")
        return 1
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    graphql, rest = client(token, api_url)
    failed = False
    try:
        app_id = int(os.environ.get("KODY_APP_ID", KODY_APP_ID))
        for pull in open_prs(rest, args.repo, args.pr, args.sha, args.all_open):
            number = pull["number"]
            try:
                message, job = decide(rest, args.repo, pull)
                if job is not None:
                    reasons = evaluate(
                        graphql, rest, owner, name, number, app_id, pull["head"]["sha"]
                    )
                    if reasons:
                        message, job = f"#{number}: still refused: {reasons[0]}", None
                    else:
                        message = f"#{number}: the gate now passes; re-running"
                print(message)
                if job is not None:
                    post(token, api_url, args.repo, job)
            except (GateError, urllib.error.URLError, OSError) as error:
                failed = True
                print(f"::warning title=Merge gate re-run::#{number}: {error}")
    except (GateError, urllib.error.URLError, OSError) as error:
        print(f"::error title=Merge gate re-run::{error}")
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
