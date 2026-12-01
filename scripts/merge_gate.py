"""The Merge gate: one required check that accepts a single Kody review for a whole PR.

Kody reviews a PR's first head and posts no "Kody Code Review" check on later pushes, so a
required check of that name leaves every later head BLOCKED. This script reads every commit of
the PR and passes when any of them has a completed Kody check run that succeeded or was neutral.
It uses only the standard library and fails closed: any API error, truncated page or malformed
answer is a failure, never a pass.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

KODY_CHECK = "Kody Code Review"
# The numeric GitHub App id that branch protection pins for the Kody check. A check of the same
# name from any other app does not count.
KODY_APP_ID = 5822892
ACCEPTED_CONCLUSIONS = frozenset({"SUCCESS", "NEUTRAL"})
DOC_PREFIXES = ("_bmad-output/", "docs/")
DOC_SUFFIXES = (".md",)
PAGE = 100
MAX_PAGES = 30
TIMEOUT_SECONDS = 30

GraphQL = Callable[[str, Mapping[str, Any]], dict[str, Any]]
Rest = Callable[[str], Any]

QUERY = """
query($owner: String!, $repo: String!, $pr: Int!, $after: String, $check: String!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $pr) {
      number
      state
      baseRefOid
      commits(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          commit {
            oid
            checkSuites(first: 50) {
              pageInfo { hasNextPage }
              nodes {
                app { databaseId }
                checkRuns(first: 50, filterBy: {checkName: $check}) {
                  pageInfo { hasNextPage }
                  nodes { name status conclusion }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


class GateError(Exception):
    """The gate could not reach a trustworthy verdict, so it fails."""


@dataclass(frozen=True)
class Verdict:
    passed: bool
    reason: str


def is_doc(path: str) -> bool:
    """True for paths that carry no code: the ticket tree, docs and Markdown files."""
    return path.startswith(DOC_PREFIXES) or path.endswith(DOC_SUFFIXES)


def _mapping(value: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise GateError(f"unexpected GitHub answer: {what} is not an object")
    return cast("Mapping[str, Any]", value)


def _nodes(value: Any, what: str) -> list[Mapping[str, Any]]:
    container = _mapping(value, what)
    nodes = container.get("nodes")
    if not isinstance(nodes, list):
        raise GateError(f"unexpected GitHub answer: {what} has no node list")
    page = _mapping(container.get("pageInfo"), f"{what} pageInfo")
    if page.get("hasNextPage") is not False:
        raise GateError(f"{what} is truncated; refusing to guess")
    return [_mapping(node, f"{what} node") for node in cast("list[Any]", nodes)]


def reviewed_commits(
    graphql: GraphQL, owner: str, repo: str, pr: int, app_id: int = KODY_APP_ID
) -> tuple[str, list[str], list[str]]:
    """Return (base oid, all commit oids, oids with an accepted Kody check run), oldest first."""
    commits: list[str] = []
    reviewed: list[str] = []
    base = ""
    after: str | None = None
    for _ in range(MAX_PAGES):
        data = graphql(
            QUERY, {"owner": owner, "repo": repo, "pr": pr, "after": after, "check": KODY_CHECK}
        )
        repository = _mapping(_mapping(data.get("data"), "data").get("repository"), "repository")
        pull = _mapping(repository.get("pullRequest"), "pullRequest")
        if pull.get("number") != pr:
            raise GateError(f"GitHub answered for pull request {pull.get('number')}, not {pr}")
        base_oid = pull.get("baseRefOid")
        if not isinstance(base_oid, str) or not base_oid:
            raise GateError("the pull request has no base commit")
        base = base_oid
        block = _mapping(pull.get("commits"), "commits")
        for node in cast("list[Any]", block.get("nodes") or []):
            commit = _mapping(_mapping(node, "commit node").get("commit"), "commit")
            oid = commit.get("oid")
            if not isinstance(oid, str) or not oid:
                raise GateError("a commit has no oid")
            commits.append(oid)
            if any(
                _accepted_run(suite, run, app_id)
                for suite in _nodes(commit.get("checkSuites"), f"checkSuites of {oid}")
                for run in _nodes(suite.get("checkRuns"), f"checkRuns of {oid}")
            ):
                reviewed.append(oid)
        page = _mapping(block.get("pageInfo"), "commits pageInfo")
        if page.get("hasNextPage") is False:
            break
        cursor = page.get("endCursor")
        if page.get("hasNextPage") is not True or not isinstance(cursor, str):
            raise GateError("malformed commit paging")
        after = cursor
    else:
        raise GateError("too many commit pages; refusing to guess")
    if not commits:
        raise GateError("the pull request has no commits")
    return base, commits, reviewed


def _accepted_run(suite: Mapping[str, Any], run: Mapping[str, Any], expected_app: int) -> bool:
    app = suite.get("app")
    app_id = app.get("databaseId") if isinstance(app, dict) else None
    return (
        app_id == expected_app
        and run.get("name") == KODY_CHECK
        and run.get("status") == "COMPLETED"
        and run.get("conclusion") in ACCEPTED_CONCLUSIONS
    )


def _paths(rest: Rest, path: str, key: str | None) -> list[str]:
    """Collect file paths from a paged REST list, failing closed when the pages run out."""
    found: list[str] = []
    for page in range(1, MAX_PAGES + 1):
        sep = "&" if "?" in path else "?"
        body = rest(f"{path}{sep}per_page={PAGE}&page={page}")
        items = _mapping(body, path).get(key) if key else body
        if not isinstance(items, list):
            raise GateError(f"unexpected GitHub answer for {path}")
        for item in cast("list[Any]", items):
            name = _mapping(item, "file").get("filename")
            if not isinstance(name, str):
                raise GateError("a changed file has no name")
            found.append(name)
        if len(cast("list[Any]", items)) < PAGE:
            return found
    raise GateError(f"too many changed files in {path}; refusing to guess")


def evaluate(
    graphql: GraphQL, rest: Rest, owner: str, repo: str, pr: int, app_id: int = KODY_APP_ID
) -> Verdict:
    """Apply the Kody rule and the code guard to one PR."""
    base_oid, commits, reviewed = reviewed_commits(graphql, owner, repo, pr, app_id)
    if not reviewed:
        return Verdict(
            False,
            f"no commit of #{pr} ({len(commits)} checked) has a completed success or neutral "
            f'"{KODY_CHECK}" check run',
        )
    api = f"/repos/{owner}/{repo}"
    final = _paths(rest, f"{api}/pulls/{pr}/files", None)
    if any(not is_doc(path) for path in final):
        # Kody reviews the PR's diff as of the commit it ran on, so what counts is everything the
        # PR changed up to that commit, not only what that one commit touched.
        for oid in reviewed:
            diff = _paths(rest, f"{api}/compare/{base_oid}...{oid}", "files")
            if any(not is_doc(path) for path in diff):
                break
        else:
            return Verdict(
                False,
                f"#{pr} changes code, but the diff at every Kody-reviewed commit "
                f"({', '.join(oid[:7] for oid in reviewed)}) held only the ticket tree or docs",
            )
    return Verdict(
        True,
        f"#{pr}: Kody reviewed {', '.join(oid[:7] for oid in reviewed)} of {len(commits)} commits",
    )


def client(token: str, api_url: str) -> tuple[GraphQL, Rest]:
    """Build the two API callers. Any transport or protocol problem raises GateError."""

    def call(url: str, body: bytes | None) -> Any:
        request = urllib.request.Request(  # noqa: S310 - https GitHub API only
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "plotroom-merge-gate",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
                return json.load(response)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as error:
            raise GateError(f"GitHub API call failed: {error}") from error

    def graphql(query: str, variables: Mapping[str, Any]) -> dict[str, Any]:
        body = json.dumps({"query": query, "variables": dict(variables)}).encode()
        answer = call(f"{api_url}/graphql", body)
        if not isinstance(answer, dict) or answer.get("errors") or "data" not in answer:
            raise GateError(f"GitHub GraphQL error: {json.dumps(answer)[:300]}")
        return cast("dict[str, Any]", answer)

    def rest(path: str) -> Any:
        return call(f"{api_url}{path}", None)

    return graphql, rest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--pr", type=int, required=True)
    args = parser.parse_args(argv)
    owner, _, repo = args.repo.partition("/")
    token = os.environ.get("GITHUB_TOKEN", "")
    if not owner or not repo or not token:
        print("::error::Merge gate needs --repo owner/name and GITHUB_TOKEN", file=sys.stderr)
        return 1
    graphql, rest = client(token, os.environ.get("GITHUB_API_URL", "https://api.github.com"))
    try:
        verdict = evaluate(
            graphql, rest, owner, repo, args.pr, int(os.environ.get("KODY_APP_ID", KODY_APP_ID))
        )
    except GateError as error:
        print(f"::error::Merge gate failed closed: {error}", file=sys.stderr)
        return 1
    print(verdict.reason)
    if not verdict.passed:
        print(f"::error::{verdict.reason}", file=sys.stderr)
    return 0 if verdict.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
