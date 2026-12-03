"""The Merge gate check: one required check that accepts a single Kody review for a whole PR.

    scripts/merge_gate.py --pr <number>        needs GITHUB_TOKEN and GITHUB_REPOSITORY (or --repo)

It prints one `::error title=Merge gate::` line per refusal and exits 1, or prints `ok` and exits 0.
It reads the live state of the pull request each time, never an event, so a re-run of just this job
(.github/workflows/merge-gate-rerun.yml) is always current.

Kody reviews a PR's first head and posts no "Kody Code Review" check on later pushes, so a required
check of that name leaves every later head BLOCKED. The rule here:

  kody   some commit of the PR has a "Kody Code Review" check run (from the Kody app, when GitHub shows the app) that is
         COMPLETED with success or neutral. A later commit with no Kody run, or a skipped one, is
         fine once a qualifying review has completed. When the final diff touches code (a file
         outside the ticket tree, `_bmad-output/`), the PR's diff as of at least one reviewed
         commit must touch code too: Kody reviews the whole PR as of the commit it ran on, so a
         review made while the PR held only ticket files does not cover code added later.

  release a PR that Release Please opened needs no Kody review (Kody skips PRs the Actions app opens)
         when it is provably the version bump: head branch `release-please--branches--main--components--
         plotroom` of this repository, base `main`, and a diff of only the version files and
         `CHANGELOG.md`, the version files changing nothing but their version line.

  dependabot a Dependabot version bump needs no Kody review either (Kody never reviews Dependabot's
         PRs), and only when it is provably nothing but a version change: the PR's author is the
         Dependabot app (by identity, never by branch name), the head is in this repository, the
         base is `main`, and every commit is Dependabot's own (authored by `dependabot[bot]`,
         committed by GitHub, signed by GitHub). The final diff must be only version changes in the
         two kinds of manifest the repository's Dependabot config updates and the gate can check
         strictly: a `Dockerfile` `FROM` line whose image, platform and stage stay and whose tag
         changes, and a workflow `uses:` line whose action stays and whose tag or commit SHA
         changes (neighboring lines bumped together pair up in order), in a patch that holds
         every line GitHub counts for the file and leaves the final newline alone. `uv.lock` and
         `pyproject.toml` are deliberately left out (the uv ecosystem is disabled here, and a lock
         or specifier change cannot be proved version-only from a patch), so they, digest-pinned
         images, and any commit by anyone else (a merge of `main` included; `update-behind` asks
         Dependabot to rebase instead) fall back to needing Kody. The pass prints
         `ok (accepted as a Dependabot version bump)`.

One GraphQL query reads the PR, its commits and their Kody runs. The changed files come from the
REST file lists, and the diff at a reviewed commit from the compare endpoint. It uses only the
standard library and fails closed: a failed read, a truncated list or an unexpected answer refuses
the PR, because a gate that cannot read the PR must not pass it. The pure rule function takes plain
data (tests/test_merge_gate.py feeds it); `read_commits` and `kody_coverage` read the data.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any, cast

KODY = "Kody Code Review"
KODY_OK = frozenset({"success", "neutral"})
# The numeric GitHub App id of the Kody check. A same-named run from a different app is rejected
# when GitHub shows its app; the Actions token does not show other apps, so there the name decides
# (override with KODY_APP_ID).
KODY_APP_ID = 5822892
TICKET_TREE = "_bmad-output/"
RELEASE_BRANCH = "release-please--branches--main--components--plotroom"
RELEASE_FILES = frozenset(
    {"pyproject.toml", "uv.lock", ".release-please-manifest.json", "CHANGELOG.md"}
)
VERSION = r'"\d+\.\d+\.\d+"'
VERSION_LINE = re.compile(rf"^[+-]version = {VERSION}$")
MANIFEST_LINE = re.compile(rf'^[+-](?:\{{"\.":\s*{VERSION}\}}|\s*"\.":\s*{VERSION},?)$')
# The Dependabot app, as GraphQL names it (`dependabot`) and as REST does (`dependabot[bot]`).
DEPENDABOT_APP = frozenset({"dependabot", "dependabot[bot]"})
DEPENDABOT_USER = "dependabot[bot]"
# Dependabot's own commits are made by GitHub itself and signed with its web-flow key.
GITHUB_COMMITTER_EMAIL = "noreply@github.com"
GITHUB_SIGNER = "web-flow"
DEPENDABOT_NOTE = "accepted as a Dependabot version bump"
WORKFLOW_PATH = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
DOCKER_FROM = re.compile(
    r"^FROM (?:--platform=(?P<platform>\S+) )?"
    r"(?P<image>[a-z0-9][a-z0-9._/-]*):(?P<tag>v?\d[A-Za-z0-9_.-]*)(?: AS (?P<stage>\S+))?$"
)
ACTION_USES = re.compile(
    r"^(?P<indent> *)(?P<dash>- )?uses: "
    r"(?P<action>[A-Za-z0-9][\w-]*/[\w.-]+(?:/[\w./-]+)?)"
    r"@(?P<ref>[\w.-]+)(?P<comment> +# ?v?\d+(?:\.\d+)*)?$"
)
SHA_REF = re.compile(r"[0-9a-f]{40}")
TAG_REF = re.compile(r"v?\d+(?:\.\d+)*")
PAGE = 100
FILES_MAX = 3000
COMPARE_FILES_CAP = 300  # GitHub lists at most this many files in a compare
MAX_PAGES = 30
RATE_LIMIT_WAITS = 8
RATE_LIMIT_SLEEP = 30
TIMEOUT_SECONDS = 30

GraphQL = Callable[[str, Mapping[str, Any]], dict[str, Any]]
Rest = Callable[[str], Any]

QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String, $check: String!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number
      headRefOid
      baseRefOid
      headRefName
      baseRefName
      isCrossRepository
      author { __typename login }
      commits(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          commit {
            oid
            authors(first: 5) { totalCount nodes { name email user { login } } }
            committer { email user { login } }
            signature { isValid wasSignedByGitHub signer { login } }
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
    """The gate could not read what it needs, so it refuses."""


def outside_ticket_tree(path: str) -> bool:
    return not path.startswith(TICKET_TREE)


def rule_kody(reviewed: list[str], final_has_code: bool, reviewed_has_code: bool) -> list[str]:
    if not reviewed:
        return [
            f"no '{KODY}' run finished with success or neutral on any commit of this PR "
            "(skipped runs on later commits are fine); wait for Kody"
        ]
    if final_has_code and not reviewed_has_code:
        commits = ", ".join(sha[:12] for sha in reviewed)
        return [
            f"Kody-reviewed commits ({commits}) have no changes outside {TICKET_TREE}, but the "
            "final diff does; wait for Kody to review a commit that carries code"
        ]
    return []


def _mapping(value: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise GateError(f"unexpected GitHub answer: {what} is not an object")
    return cast("Mapping[str, Any]", value)


def _nodes(value: Any, what: str) -> list[Mapping[str, Any]]:
    """A connection's nodes, refusing a list longer than the page read."""
    container = _mapping(value, what)
    nodes = container.get("nodes")
    if not isinstance(nodes, list):
        raise GateError(f"unexpected GitHub answer: {what} has no node list")
    page = _mapping(container.get("pageInfo"), f"{what} pageInfo")
    if page.get("hasNextPage") is not False:
        raise GateError(f"{what} is longer than one page; refusing to guess")
    return [_mapping(node, f"{what} node") for node in cast("list[Any]", nodes)]


def _accepted_run(suite: Mapping[str, Any], run: Mapping[str, Any], app_id: int) -> bool:
    # An installation token (the Actions GITHUB_TOKEN) cannot see another app's identity, so the
    # suite's app is null there. A run is rejected only when GitHub shows a different app.
    app = suite.get("app")
    shown = cast("Mapping[str, Any]", app).get("databaseId") if isinstance(app, dict) else None
    conclusion = run.get("conclusion")
    return (
        shown in (None, app_id)
        and run.get("name") == KODY
        and run.get("status") == "COMPLETED"
        and isinstance(conclusion, str)
        and conclusion.lower() in KODY_OK
    )


def read_commits(
    graphql: GraphQL, owner: str, name: str, number: int, app_id: int = KODY_APP_ID
) -> tuple[str, str, list[str], list[str], list[str], Mapping[str, Any]]:
    """Return (base oid, head oid, commit oids, reviewed oids, runs seen, PR facts).

    The reviewed oids are those with an accepted Kody run. The PR facts are the head and base
    branch names, whether the head is in a fork, the PR's author and each commit's authorship and
    signature (None where the answer lacks them)."""
    seen: list[str] = []
    base = head = ""
    commits: list[str] = []
    reviewed: list[str] = []
    pull_facts: dict[str, Any] = {}
    commit_facts: list[Mapping[str, Any]] = []
    after: str | None = None
    for _ in range(MAX_PAGES):
        data = graphql(
            QUERY,
            {"owner": owner, "name": name, "number": number, "after": after, "check": KODY},
        )
        repository = _mapping(_mapping(data.get("data"), "data").get("repository"), "repository")
        pull = _mapping(repository.get("pullRequest"), "pullRequest")
        if pull.get("number") != number:
            raise GateError(f"GitHub answered for pull request {pull.get('number')}, not {number}")
        base_oid, head_oid = pull.get("baseRefOid"), pull.get("headRefOid")
        if not (
            isinstance(base_oid, str) and base_oid and isinstance(head_oid, str) and head_oid
        ):
            raise GateError("the pull request has no base or head commit")
        base, head = base_oid, head_oid
        pull_facts = {
            "head_ref": pull.get("headRefName"),
            "base_ref": pull.get("baseRefName"),
            "cross_repository": pull.get("isCrossRepository"),
            "author": pull.get("author"),
        }
        block = _mapping(pull.get("commits"), "commits")
        for node in cast("list[Any]", block.get("nodes") or []):
            commit = _mapping(_mapping(node, "commit node").get("commit"), "commit")
            oid = commit.get("oid")
            if not isinstance(oid, str) or not oid:
                raise GateError("a commit has no oid")
            commits.append(oid)
            commit_facts.append(
                {
                    "authors": commit.get("authors"),
                    "committer": commit.get("committer"),
                    "signature": commit.get("signature"),
                }
            )
            accepted = False
            for suite in _nodes(commit.get("checkSuites"), f"checkSuites of {oid[:7]}"):
                for run in _nodes(suite.get("checkRuns"), f"checkRuns of {oid[:7]}"):
                    app = suite.get("app")
                    app_seen = app.get("databaseId") if isinstance(app, dict) else None
                    seen.append(
                        f"{oid[:7]} app={app_seen} {run.get('status')}/{run.get('conclusion')}"
                    )
                    accepted = accepted or _accepted_run(suite, run, app_id)
            if accepted:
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
    return base, head, commits, reviewed, seen, {**pull_facts, "commits": commit_facts}


def _changed_paths(files: list[Any]) -> list[list[str]]:
    """Each changed file's paths: its name, and its previous name when it was renamed."""
    out: list[list[str]] = []
    for item in files:
        entry = _mapping(item, "file")
        name = entry.get("filename")
        if not isinstance(name, str) or not name:
            raise GateError("a changed file has no name")
        paths = [name]
        previous = entry.get("previous_filename")
        if isinstance(previous, str) and previous:
            paths.append(previous)
        out.append(paths)
    return out


def final_has_code(rest: Rest, owner: str, name: str, number: int) -> bool:
    """Whether the PR's final diff changes a file outside the ticket tree (rename sources count)."""
    found = 0
    for page in range(1, MAX_PAGES + 1):
        body = rest(f"/repos/{owner}/{name}/pulls/{number}/files?per_page={PAGE}&page={page}")
        if not isinstance(body, list):
            raise GateError("unexpected GitHub answer for the PR's files")
        files = cast("list[Any]", body)
        if any(outside_ticket_tree(p) for paths in _changed_paths(files) for p in paths):
            return True
        found += len(files)
        if len(files) < PAGE:
            return False
        if found >= FILES_MAX:
            raise GateError(f"more than {FILES_MAX} changed files; refusing to guess")
    raise GateError("too many file pages; refusing to guess")


def comparison_has_code(rest: Rest, owner: str, name: str, base: str, sha: str) -> bool:
    """Whether the diff from the PR's base to `sha` changes code. GitHub lists up to 300 files."""
    data = rest(f"/repos/{owner}/{name}/compare/{base}...{sha}?per_page=1")
    files = _mapping(data, "compare").get("files")
    if not isinstance(files, list):
        raise GateError(f"could not read the compared files for {sha[:12]}")
    listed = cast("list[Any]", files)
    if any(outside_ticket_tree(p) for paths in _changed_paths(listed) for p in paths):
        return True
    if len(listed) >= COMPARE_FILES_CAP:
        raise GateError(
            f"the comparison for {sha[:12]} reached GitHub's {COMPARE_FILES_CAP}-file limit "
            "without a code change"
        )
    return False


def kody_coverage(
    rest: Rest,
    owner: str,
    name: str,
    base: str,
    head: str,
    reviewed: list[str],
    has_code: bool,
) -> tuple[list[str], bool, bool]:
    """(reviewed commits, final diff has code, a reviewed commit's diff has code)."""
    if not reviewed:
        return [], False, False
    if not has_code or head in reviewed:
        return reviewed, has_code, has_code
    unreadable: GateError | None = None
    for sha in reversed(reviewed):
        try:
            if comparison_has_code(rest, owner, name, base, sha):
                return reviewed, True, True
        except GateError as error:
            unreadable = error
    if unreadable is not None:
        raise unreadable
    return reviewed, True, False


def changed_lines(patch: str) -> list[tuple[str, str]]:
    """The +/- lines of a file's patch, each with the line before it (a context line or a change)."""
    out: list[tuple[str, str]] = []
    previous = ""
    for line in patch.split("\n"):
        if line.startswith(("@@", "\\")):
            previous = ""
            continue
        if line[:1] in ("+", "-"):
            out.append((line, previous))
        previous = line
    return out


def version_only(name: str, patch: str) -> bool:
    """One version line replaced, in the plotroom project's own table or the manifest."""
    changes = changed_lines(patch)
    if len(changes) != 2:
        return False
    (old, before), (new, after) = changes
    # One replacement at one place: the added line directly follows the removed one.
    if not (old.startswith("-") and new.startswith("+") and after == old):
        return False
    if name == ".release-please-manifest.json":
        return bool(MANIFEST_LINE.match(old) and MANIFEST_LINE.match(new))
    return bool(
        VERSION_LINE.match(old) and VERSION_LINE.match(new) and before == ' name = "plotroom"'
    )


def release_please_only(
    rest: Rest, owner: str, name: str, number: int, facts: Mapping[str, Any]
) -> bool:
    """Whether the PR is the Release Please version bump, which Kody never reviews.

    Same-repository head branch and base `main`, and a final diff of only the release files: each
    modified in place, the three version files changing one version line and nothing else
    (`CHANGELOG.md` may change freely: the release PR can carry hand edits there). Anything else is
    False and the PR needs Kody. An unreadable or over-long file list raises."""
    if (
        facts.get("head_ref") != RELEASE_BRANCH
        or facts.get("base_ref") != "main"
        or facts.get("cross_repository") is not False
    ):
        return False
    seen: set[str] = set()
    found = 0
    for page in range(1, MAX_PAGES + 1):
        body = rest(f"/repos/{owner}/{name}/pulls/{number}/files?per_page={PAGE}&page={page}")
        if not isinstance(body, list):
            raise GateError("unexpected GitHub answer for the PR's files")
        entries = cast("list[Any]", body)
        for item in entries:
            entry = _mapping(item, "file")
            path = entry.get("filename")
            patch = entry.get("patch")
            if (
                path not in RELEASE_FILES
                or path in seen
                or entry.get("status") != "modified"
                or entry.get("previous_filename")
            ):
                return False
            seen.add(cast("str", path))
            if path != "CHANGELOG.md" and not (
                isinstance(patch, str) and version_only(cast("str", path), patch)
            ):
                return False
        found += len(entries)
        if len(entries) < PAGE:
            return seen == RELEASE_FILES
        if found >= FILES_MAX:
            raise GateError(f"more than {FILES_MAX} changed files; refusing to guess")
    raise GateError("too many file pages; refusing to guess")


def _get(value: Any, key: str) -> Any:
    """`value[key]` when `value` is an object, else None: facts missing from the answer mean no."""
    return cast("Mapping[str, Any]", value).get(key) if isinstance(value, dict) else None


def _dependabot_commit(item: Any) -> bool:
    """Whether one commit is Dependabot's own: made by GitHub for the app, and signed by GitHub.

    A commit's author is whatever the pusher says, so the author alone proves nothing: a person can
    push as `dependabot[bot]` (unsigned) or write through the contents API (then the committer is
    that person). Dependabot's commits have one author, `dependabot[bot]`, GitHub as committer
    with no user of its own, and a valid signature from GitHub's web-flow key."""
    authors = _get(item, "authors")
    nodes = _get(authors, "nodes")
    total = _get(authors, "totalCount")
    committer = _get(item, "committer")
    signature = _get(item, "signature")
    return (
        type(total) is int
        and total == 1
        and isinstance(nodes, list)
        and len(cast("list[Any]", nodes)) == 1
        and _get(_get(cast("list[Any]", nodes)[0], "user"), "login") == DEPENDABOT_USER
        and isinstance(committer, dict)
        and _get(committer, "email") == GITHUB_COMMITTER_EMAIL
        and "user" in committer
        and committer["user"] is None
        and _get(signature, "isValid") is True
        and _get(signature, "wasSignedByGitHub") is True
        and _get(_get(signature, "signer"), "login") == GITHUB_SIGNER
    )


def dependabot_authored(facts: Mapping[str, Any]) -> bool:
    """Whether the PR is Dependabot's, end to end, by identity and not by branch name.

    Base `main`, a head in this repository, the Dependabot app as the PR's author, and every commit
    Dependabot's own. Any missing or odd field is False."""
    author = facts.get("author")
    commits: Any = facts.get("commits")
    return (
        facts.get("base_ref") == "main"
        and facts.get("cross_repository") is False
        and _get(author, "__typename") == "Bot"
        and isinstance(login := _get(author, "login"), str)
        and login in DEPENDABOT_APP
        and isinstance(commits, list)
        and len(cast("list[Any]", commits)) > 0
        and all(_dependabot_commit(item) for item in cast("list[Any]", commits))
    )


def paired_changes(patch: str) -> list[tuple[str, str]]:
    """The patch as (old, new) line pairs, or [] unless it holds only whole replacements.

    A change is a run of adjacent changed lines (no context line or end-of-file marker inside it):
    n removals directly followed by n additions, the i-th addition replacing the i-th removal. So
    two neighboring lines bumped together (Dependabot's grouped updates) pair up, and any other
    shape (a lone removal or addition, more of one than the other, a mixed run) is []. A patch with
    a "\\ No newline at end of file" marker is [] too: a version bump that also adds or removes the
    final newline is not version-only."""
    if any(line.startswith("\\") for line in patch.split("\n")):
        return []
    runs: list[list[str]] = []
    for line, previous in changed_lines(patch):
        if runs and previous == runs[-1][-1]:
            runs[-1].append(line)
        else:
            runs.append([line])
    pairs: list[tuple[str, str]] = []
    for run in runs:
        half, odd = divmod(len(run), 2)
        removed, added = run[:half], run[half:]
        if odd or not (
            all(line.startswith("-") for line in removed)
            and all(line.startswith("+") for line in added)
        ):
            return []
        pairs.extend((old[1:], new[1:]) for old, new in zip(removed, added, strict=True))
    return pairs


def docker_version_only(patch: str) -> bool:
    """Every change is a `FROM` line whose image, platform and stage stay and whose tag changes."""
    pairs = paired_changes(patch)
    for old_line, new_line in pairs:
        old, new = DOCKER_FROM.match(old_line), DOCKER_FROM.match(new_line)
        if not (
            old
            and new
            and old.group("platform") == new.group("platform")
            and old.group("image") == new.group("image")
            and old.group("stage") == new.group("stage")
            and old.group("tag") != new.group("tag")
        ):
            return False
    return bool(pairs)


def _ref_kind(ref: str) -> str | None:
    if SHA_REF.fullmatch(ref):
        return "sha"
    return "tag" if TAG_REF.fullmatch(ref) else None


def action_version_only(patch: str) -> bool:
    """Every change is a workflow `uses:` line whose action stays and whose ref changes.

    The ref is a version tag or a full commit SHA, the same kind on both sides, and a trailing
    `# vX` comment (Dependabot's note on a SHA) is on both lines or on neither. A local action or
    a `docker://` reference does not match."""
    pairs = paired_changes(patch)
    for old_line, new_line in pairs:
        old, new = ACTION_USES.match(old_line), ACTION_USES.match(new_line)
        if not (old and new):
            return False
        kind = _ref_kind(old.group("ref"))
        if not (
            kind is not None
            and kind == _ref_kind(new.group("ref"))
            and old.group("ref") != new.group("ref")
            and old.group("indent") == new.group("indent")
            and old.group("dash") == new.group("dash")
            and old.group("action") == new.group("action")
            and (old.group("comment") is None) == (new.group("comment") is None)
        ):
            return False
    return bool(pairs)


def _whole_patch(entry: Mapping[str, Any], patch: str) -> None:
    """Raise unless the patch holds every added and removed line GitHub counts for the file.

    GitHub truncates the patch of a big diff, and a patch cut off after a valid version change would
    hide whatever follows it. The file's `additions` and `deletions` are the totals to match."""
    additions, deletions = entry.get("additions"), entry.get("deletions")
    if not (
        type(additions) is int
        and type(deletions) is int
        and additions == sum(line.startswith("+") for line, _ in changed_lines(patch))
        and deletions == sum(line.startswith("-") for line, _ in changed_lines(patch))
    ):
        raise GateError(
            f"the patch of {entry.get('filename')} does not match its change counts; "
            "refusing to guess"
        )


def dependabot_version_bump(
    rest: Rest, owner: str, name: str, number: int, facts: Mapping[str, Any]
) -> bool:
    """Whether the PR is a Dependabot version bump, which Kody never reviews.

    A PR that is Dependabot's end to end (`dependabot_authored`) whose final diff is only version
    changes: each file modified in place, with a patch, either the `Dockerfile` (a base image tag)
    or a workflow file (an action's tag or SHA). `uv.lock` and `pyproject.toml` are not accepted.
    Anything else is False and the PR needs Kody. An unreadable or over-long file list raises."""
    if not dependabot_authored(facts):
        return False
    seen: set[str] = set()
    found = 0
    for page in range(1, MAX_PAGES + 1):
        body = rest(f"/repos/{owner}/{name}/pulls/{number}/files?per_page={PAGE}&page={page}")
        if not isinstance(body, list):
            raise GateError("unexpected GitHub answer for the PR's files")
        entries = cast("list[Any]", body)
        for item in entries:
            entry = _mapping(item, "file")
            path = entry.get("filename")
            patch = entry.get("patch")
            if (
                not isinstance(path, str)
                or path in seen
                or entry.get("status") != "modified"
                or entry.get("previous_filename")
                or not isinstance(patch, str)
            ):
                return False
            seen.add(path)
            if path != "Dockerfile" and not WORKFLOW_PATH.match(path):
                return False
            _whole_patch(entry, patch)
            check = docker_version_only if path == "Dockerfile" else action_version_only
            if not check(patch):
                return False
        found += len(entries)
        if len(entries) < PAGE:
            return bool(seen)
        if found >= FILES_MAX:
            raise GateError(f"more than {FILES_MAX} changed files; refusing to guess")
    raise GateError("too many file pages; refusing to guess")


def check_snapshot(rest: Rest, owner: str, name: str, number: int, base: str, head: str) -> None:
    """The PR's head and base are still the ones the evidence was read at, or the read is void."""
    pull = _mapping(rest(f"/repos/{owner}/{name}/pulls/{number}"), "pull request")
    now = (
        _mapping(pull.get("head"), "head").get("sha"),
        _mapping(pull.get("base"), "base").get("sha"),
    )
    if now != (head, base):
        raise GateError("the pull request's head or base moved while it was being read")


def evaluate(
    graphql: GraphQL,
    rest: Rest,
    owner: str,
    name: str,
    number: int,
    app_id: int = KODY_APP_ID,
    expected_head: str | None = None,
    accepted: list[str] | None = None,
) -> list[str]:
    """Refusal reasons for one PR; an empty list is a pass. Raises GateError when it cannot read.

    `expected_head` is the commit this run was started for: a run for an older head must not report
    a verdict for a newer one. The evidence (commits, files, comparisons) is also checked to belong
    to one head and base. A pass by an exemption from the Kody rule that deserves a note (the
    Dependabot version bump) appends it to `accepted` when given.
    """
    base, head, _commits, reviewed, seen, facts = read_commits(
        graphql, owner, name, number, app_id
    )
    if expected_head is not None and head != expected_head:
        raise GateError(f"the pull request's head is {head[:12]}, not {expected_head[:12]}")
    if not reviewed:
        if release_please_only(rest, owner, name, number, facts):
            check_snapshot(rest, owner, name, number, base, head)
            return []
        if dependabot_version_bump(rest, owner, name, number, facts):
            check_snapshot(rest, owner, name, number, base, head)
            if accepted is not None:
                accepted.append(DEPENDABOT_NOTE)
            return []
        found = "; ".join(seen[:10]) or "none"
        kody = [f"{reason} (check runs named '{KODY}' seen: {found})" for reason in rule_kody([], False, False)]
        return kody
    has_code = final_has_code(rest, owner, name, number)
    coverage = kody_coverage(rest, owner, name, base, head, reviewed, has_code)
    check_snapshot(rest, owner, name, number, base, head)
    return rule_kody(*coverage)


def client(token: str, api_url: str) -> tuple[GraphQL, Rest]:
    """Build the two API callers. A rate limit is waited out; any other problem raises GateError."""

    def call(url: str, body: bytes | None) -> Any:
        for attempt in range(RATE_LIMIT_WAITS + 1):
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
            except urllib.error.HTTPError as error:
                if error.code not in (403, 429) or attempt == RATE_LIMIT_WAITS:
                    raise GateError(f"GitHub API call failed: {error}") from error
                time.sleep(RATE_LIMIT_SLEEP)
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as error:
                raise GateError(f"GitHub API call failed: {error}") from error
        raise GateError("GitHub API call failed")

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
    parser.add_argument("--head-sha", help="the commit this run is for; refuse if the PR moved on")
    args = parser.parse_args(argv)
    owner, _, name = args.repo.partition("/")
    token = os.environ.get("GITHUB_TOKEN", "")
    if not owner or not name or not token:
        print("::error title=Merge gate::needs --repo owner/name and GITHUB_TOKEN")
        return 1
    graphql, rest = client(token, os.environ.get("GITHUB_API_URL", "https://api.github.com"))
    accepted: list[str] = []
    try:
        app_id = int(os.environ.get("KODY_APP_ID", KODY_APP_ID))
        reasons = evaluate(graphql, rest, owner, name, args.pr, app_id, args.head_sha, accepted)
    except Exception as error:  # a gate that cannot read the PR must not pass it
        print(f"::error title=Merge gate::could not read the pull request: {error}")
        return 1
    for reason in reasons:
        print(f"::error title=Merge gate::{reason}")
    print("\n".join(reasons) if reasons else f"ok ({'; '.join(accepted)})" if accepted else "ok")
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
