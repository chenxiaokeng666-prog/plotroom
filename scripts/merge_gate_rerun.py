"""Re-run the failed Merge gate job of a PR once the Kody review it was waiting for exists.

The Merge gate job runs when CI runs, which is before Kody finishes its one review. This script
runs from the default branch (never from PR code) when Kody finishes, a review is submitted or
CI completes. For each open PR it re-evaluates the Kody rule itself and re-runs only the gate job
when the verdict would now be a pass and the job's other inputs (the `check` jobs) succeeded, so
a rerun cannot loop on a PR that stays red for another reason.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, cast

from merge_gate import KODY_APP_ID, GateError, Rest, client, evaluate

GATE_JOB = "Merge gate"
CI_WORKFLOW = "ci.yml"
INPUT_JOB_PREFIX = "check (python "
MAX_ATTEMPTS = 5

Post = Callable[[str], None]


def open_prs(rest: Rest, repo: str, pr: int | None, sha: str | None) -> list[dict[str, Any]]:
    """The open PRs to look at: the named one, or those that contain the commit."""
    base = f"/repos/{repo}"
    if pr is not None:
        found = [rest(f"{base}/pulls/{pr}")]
    elif sha:
        found = rest(f"{base}/commits/{sha}/pulls?per_page=100")
    else:
        raise GateError("need --pr or --sha")
    if not isinstance(found, list):
        raise GateError("unexpected GitHub answer for the pull request lookup")
    return [p for p in cast("list[dict[str, Any]]", found) if p.get("state") == "open"]


def decide(rest: Rest, repo: str, pull: dict[str, Any]) -> tuple[str, str | None]:
    """Return (message, job id to re-run or None)."""
    number = pull["number"]
    head = pull["head"]["sha"]
    base = f"/repos/{repo}"
    runs = rest(
        f"{base}/actions/workflows/{CI_WORKFLOW}/runs?head_sha={head}&event=pull_request&per_page=1"
    )
    items = runs.get("workflow_runs") if isinstance(runs, dict) else None
    if not isinstance(items, list) or not items:
        return f"#{number}: no {CI_WORKFLOW} run for {head[:7]} yet", None
    run = cast("dict[str, Any]", items[0])
    if run.get("status") != "completed":
        return f"#{number}: CI is still running; its completion will trigger another look", None
    if int(run.get("run_attempt", 1)) >= MAX_ATTEMPTS:
        return f"#{number}: the gate was already re-run {MAX_ATTEMPTS - 1} times; leaving it", None
    jobs = rest(f"{base}/actions/runs/{run['id']}/jobs?per_page=100").get("jobs")
    if not isinstance(jobs, list):
        raise GateError("unexpected GitHub answer for the run's jobs")
    named = {j.get("name"): j for j in cast("list[dict[str, Any]]", jobs)}
    gate = named.get(GATE_JOB)
    if gate is None:
        return f"#{number}: the CI run has no {GATE_JOB!r} job", None
    if gate.get("conclusion") == "success":
        return f"#{number}: {GATE_JOB} already passed", None
    inputs = [j for name, j in named.items() if str(name).startswith(INPUT_JOB_PREFIX)]
    if not inputs or any(j.get("conclusion") != "success" for j in inputs):
        return f"#{number}: the check jobs did not all succeed; a re-run would only fail", None
    return f"#{number}: Kody review found; re-running {GATE_JOB}", str(gate["id"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--pr", type=int)
    parser.add_argument("--sha")
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN", "")
    owner, _, name = args.repo.partition("/")
    if not owner or not name or not token:
        print("::error::need --repo owner/name and GITHUB_TOKEN", file=sys.stderr)
        return 1
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    graphql, rest = client(token, api_url)
    app_id = int(os.environ.get("KODY_APP_ID", KODY_APP_ID))
    try:
        for pull in open_prs(rest, args.repo, args.pr, args.sha):
            number = pull["number"]
            message, job = decide(rest, args.repo, pull)
            if job is not None:
                verdict = evaluate(graphql, rest, owner, name, number, app_id)
                if not verdict.passed:
                    message, job = f"#{number}: still failing ({verdict.reason})", None
            print(message)
            if job is not None:
                request = urllib.request.Request(  # noqa: S310 - https GitHub API only
                    f"{api_url}/repos/{args.repo}/actions/jobs/{job}/rerun",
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
    except (GateError, urllib.error.URLError, OSError) as error:
        print(f"::error::Merge gate rerun failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
