"""Durable GitHub observations applied by the project's single writer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from plotroom.core.events import FieldSpec, LedgerError, NewEvent
from plotroom.core.lanes import infer_lane

if TYPE_CHECKING:
    from plotroom.core.unit_of_work import UnitOfWork


CHECKS = "checks"
COMMIT_STATUSES = "commit_statuses"
COMMIT_STATUS_BUCKETS = {
    "success": "pass",
    "pending": "pending",
    "failure": "fail",
    "error": "fail",
}
MAIN = "main_runs"
MAIN_CI = "main_ci"
MAIN_CI_WINDOW = 30
TIP_UNFINISHED = "tip_unfinished"  # main CI: the tip's runs still queued or running
TIP_HAS_RUN = "tip_has_run"
TIP_FIRST_SEEN = "tip_first_seen"
THREADS = "review_threads"
KODUS_REVIEW = "kodus_review"
FILES = "pull_files"
LABELS = "pull_labels"
PULL_TEXT = "pull_text"
ISSUES = "issues"
COMMENTS = "issue_comments"
COMMENT_BACKFILL = "issue_comments_backfill"
ASK_COMMENT_HISTORY = "ask_comment_history"
ISSUE_TREE = "issue_tree"
ISSUE_PAGINATION_VERIFIED = "pagination_verified"
ISSUE_RELATION_RETRY = "relationship_retry"
# Attribute of an incomplete resource whose read GitHub refused with HTTP 401 or 403.
REFUSED = "refused"
# Attribute of an incomplete pull comparison that GitHub served but could not be read to the end.
UNREADABLE = "unreadable"
# Attribute of an incomplete resource whose read failed without a refusal: ``since`` (when the
# failing streak began), ``last_seen``, and the last error's class, HTTP status and URL path.
FAILING = "failing"
COMPARISON_CAUSES = {
    "files_cap": (
        "GitHub's compare lists at most 300 changed files and the PR's merge base is that far "
        "behind the default branch; update the branch so the merge base moves"
    ),
    "not_ahead": "GitHub did not report the compared commit as ahead of the merge base",
    "moved": "the PR or the default branch moved while the comparison was read",
    "pull_files_cap": (
        "the PR changes more files than GitHub's pull request file list shows (3,000), so its "
        "own changes cannot be listed; updating the branch does not change that"
    ),
}
_RESOURCE_LABELS = {
    CHECKS: "check runs",
    COMMIT_STATUSES: "commit statuses",
    "pull_comparison": "comparison with the default branch",
}

REPOSITORY = FieldSpec("repository", "str")
NUMBER = FieldSpec("number", "int")
HEAD = FieldSpec("head_sha", "str")
STATUS = FieldSpec("status", "str")
CONCLUSION = FieldSpec("conclusion", "str", required=False)
NAME = FieldSpec("name", "str")
GITHUB_FIELDS = {
    "check_run": (
        FieldSpec("id", "int"),
        HEAD,
        NAME,
        STATUS,
        CONCLUSION,
        FieldSpec("number", "int", required=False),
    ),
    "workflow_run": (
        FieldSpec("id", "int"),
        FieldSpec("attempt", "int"),
        HEAD,
        NAME,
        STATUS,
        CONCLUSION,
        FieldSpec("jobs", "array"),
    ),
    "review_thread": (
        FieldSpec("id", "str"),
        NUMBER,
        FieldSpec("resolved", "bool"),
        FieldSpec("path", "str"),
        FieldSpec("line", "int", required=False),
    ),
    "pull_file": (
        NUMBER,
        HEAD,
        FieldSpec("path", "str"),
        STATUS,
        FieldSpec("previous_path", "str", required=False),
    ),
    "pull_label": (
        NUMBER,
        NAME,
        FieldSpec("actor", "str", required=False),
        FieldSpec("action", "str"),
        FieldSpec("id", "int"),
    ),
    "issue_opened": (NUMBER, FieldSpec("state", "str")),
    "issue_closed": (NUMBER, FieldSpec("state", "str")),
    "issue_reopened": (NUMBER, FieldSpec("state", "str")),
    "issue_assignees": (NUMBER, FieldSpec("assignees", "array")),
    "issue_comment": (
        NUMBER,
        FieldSpec("id", "int"),
        FieldSpec("author", "str", required=False),
        FieldSpec("created_at", "str"),
        FieldSpec("updated_at", "str"),
    ),
    "issue_metadata": (
        NUMBER,
        FieldSpec("labels", "array"),
        FieldSpec("milestone", "int", required=False),
        FieldSpec("sub_issues", "array"),
        FieldSpec("blocked_by", "array"),
    ),
    "milestone": (NUMBER, FieldSpec("state", "str"), FieldSpec("title", "str")),
}


@dataclass(frozen=True)
class GitHubRecord:
    key: str
    kind: str
    fields: dict[str, Any]
    body: str = ""
    # Raw projection fields can evolve without a distinct event (e.g. a workflow's jobs).
    details: dict[str, Any] = field(default_factory=lambda: {})
    fact: str = ""


@dataclass(frozen=True)
class GitHubResource:
    records: tuple[GitHubRecord, ...]
    complete: bool = True
    attributes: dict[str, Any] = field(default_factory=lambda: {})
    generation: int = 0
    as_of: str = ""


def refusal_reason(resource: str, status: object) -> str:
    """Say which resource the credential cannot read and why the operator should care."""
    label = _RESOURCE_LABELS.get(resource, resource.replace("_", " "))
    return f"the credential cannot read the {label} (HTTP {status})"


def recorded_refusal(resource: GitHubResource | None) -> dict[str, Any] | None:
    """Return the recorded refusal of an incomplete resource, if any."""
    if resource is None or resource.complete:
        return None
    refused = resource.attributes.get(REFUSED)
    if isinstance(refused, dict):
        recorded = cast("dict[str, Any]", refused)
        if type(recorded.get("status")) is int:
            return recorded
    return None


def recorded_unreadable(resource: GitHubResource | None) -> str | None:
    """Return the cause of an incomplete comparison that could not be read, if one is recorded."""
    if resource is None or resource.complete:
        return None
    cause = resource.attributes.get(UNREADABLE)
    return cause if isinstance(cause, str) and cause in COMPARISON_CAUSES else None


def recorded_failure(resource: GitHubResource | None) -> dict[str, Any] | None:
    """Return the failing streak of an incomplete resource, if one is recorded."""
    if resource is None or resource.complete:
        return None
    failing = resource.attributes.get(FAILING)
    if isinstance(failing, dict):
        recorded = cast("dict[str, Any]", failing)
        if isinstance(recorded.get("since"), str) and isinstance(recorded.get("last_seen"), str):
            return recorded
    return None


def standing_failure_since(resource: GitHubResource | None) -> str | None:
    """When a read began failing, once it has failed again on a later cycle."""
    failing = recorded_failure(resource)
    if failing is None or failing["since"] == failing["last_seen"]:
        return None
    return failing["since"]


def read_failure_reason(label: str, since: str) -> str:
    """Say which read of a pull request's evidence keeps failing, and since when.

    As with ``main_failure_reason``, nothing that changes from one failing cycle to the next.
    """
    return f"the {label} read has failed since {since}"


# What each read of the default branch is. They fail and are reported apart.
MAIN_READS = {
    MAIN: "the default branch's run list, which the comparison waits on",
    MAIN_CI: "the runs of the CI workflow, which judge main",
}


def main_failure_reason(resource: str, since: str) -> str:
    """Say which read of the default branch keeps failing, and since when.

    Nothing that changes from one failing cycle to the next: refusal reasons key events.
    """
    return f"the {resource} read ({MAIN_READS[resource]}) has failed since {since}"


async def apply_resource(
    uow: UnitOfWork,
    repository: str,
    resource: str,
    scope: str,
    result: GitHubResource,
    as_of: str,
    *,
    pulls: tuple[int, ...] = (),
) -> None:
    current = await uow.github_resource(repository, resource, scope)
    previous = {row.key: row for row in current.records} if current else {}
    generation = current.generation + 1 if current else 1
    fresh = {row.key: row for row in result.records}
    bindings: dict[int, str | None] = {}
    if resource == FILES:
        pulls = (int(scope),)
    candidates = set(pulls)
    if resource == CHECKS:
        candidates.update(
            number for row in fresh.values() for number in row.details["pull_numbers"]
        )
    for number in sorted(candidates):
        pr = await uow.pull_request(repository, number)
        if pr is None and resource == FILES:
            return
        if pr is None or (resource == CHECKS and scope != pr.head_sha):
            continue
        if resource == FILES and result.complete and result.attributes["head_sha"] != pr.head_sha:
            # The PR poll committed a new head while the file request was in flight.
            return
        bindings[number] = (
            await infer_lane(uow, branch=pr.branch) if pr.head_repository == repository else None
        )
    # Gate-only resources never emit trigger events. Workflow events still come
    # from the existing all-workflow monitor.
    for row in () if resource in (MAIN_CI, COMMIT_STATUSES) else fresh.values():
        prior = previous.get(row.key)
        if prior is not None and (
            row.fact == prior.fact
            if row.fact
            else (row.fields, row.body) == (prior.fields, prior.body)
        ):
            continue
        kind = row.kind
        if kind == "issue_opened" and prior is not None:
            kind = "issue_reopened"
        fields = {"repository": repository, **row.fields}
        selected = row.details.get("pull_numbers") or pulls
        candidates = [(number, bindings[number]) for number in selected if number in bindings]
        with_lane = [(number, lane) for number, lane in candidates if lane is not None]
        lane_id = None
        relevant = with_lane or candidates
        if len(relevant) == 1:
            fields["number"], lane_id = relevant[0]
        uid = f"{repository}:{resource}:{scope}:{row.key}@{row.fact or generation}"
        if kind in {
            "check_run",
            "review_thread",
            "issue_opened",
            "issue_closed",
            "issue_reopened",
        }:
            uid = f"{uid}:{generation}"
        await uow.append(NewEvent("github", f"github.{kind}", uid, fields, row.body, lane_id))
    records = fresh if result.complete else {**previous, **fresh}
    attributes = (
        result.attributes
        if result.complete
        else {**(current.attributes if current else {}), **result.attributes}
    )
    await uow.save_github_resource(
        repository,
        resource,
        scope,
        GitHubResource(tuple(records.values()), result.complete, attributes, generation, as_of),
    )
    if (
        resource == FILES
        and result.complete
        and (
            current is None
            or any(
                current.attributes.get(key) != attributes.get(key)
                for key in ("head_sha", "pull_version", "pull_updated_at")
            )
            or previous != fresh
        )
    ):
        # A list read for the PR's latest revision confirms (or clears) what an older one said.
        uow.pull_overlaps_changed()


def projected_issues(resource: GitHubResource | None) -> dict[int, GitHubRecord]:
    if resource is None or not resource.complete:
        return {}
    return {
        row.fields["number"]: row
        for row in resource.records
        if row.details.get("resource") == "issue"
    }


def ask_history_version(issue: GitHubRecord) -> tuple[str, int] | None:
    count = issue.details.get("comment_count")
    updated = issue.details.get("updated_at")
    if (
        issue.kind == "issue_closed"
        and type(count) is int
        and count >= 0
        and isinstance(updated, str)
        and updated
    ):
        return f"{updated}/{count}", count
    return None


async def projected_comment(
    uow: UnitOfWork, repository: str, issue: int, comment_id: int
) -> GitHubRecord:
    scope = str(comment_id)
    resource = await uow.github_resource(repository, COMMENTS, scope)
    if resource is None or not resource.complete or not resource.records:
        raise LedgerError(
            "unavailable", "the cited comment is not projected yet; retry after polling"
        )
    if len(resource.records) == 1:
        (comment,) = resource.records
        if (
            comment.kind == "issue_comment"
            and comment.key == scope
            and type(comment.fields.get("id")) is int
            and comment.fields["id"] == comment_id
            and type(comment.fields.get("number")) is int
            and comment.fields["number"] == issue
        ):
            return comment
    raise LedgerError("invalid", "the projected comment does not match the cited issue and ID")


def latest_checks(resource: GitHubResource) -> tuple[GitHubRecord, ...]:
    latest: dict[str, GitHubRecord] = {}
    for check in sorted(resource.records, key=lambda item: int(item.fields["id"])):
        latest[check.fields["name"]] = check
    return tuple(latest.values())


def checks_for_head(resource: GitHubResource, head_sha: str) -> tuple[GitHubRecord, ...] | None:
    """Select latest attempts by check name and app for this head."""
    latest: dict[tuple[str, int | None, int | None], GitHubRecord] = {}
    for check in resource.records:
        fields = check.fields
        if (
            check.kind != "check_run"
            or type(fields.get("id")) is not int
            or fields["id"] < 1
            or not isinstance(fields.get("name"), str)
            or not fields["name"]
            or fields.get("head_sha") != head_sha
        ):
            return None
        app_id = check.details.get("app_id")
        # Unidentified runs cannot establish that they supersede one another.
        if type(app_id) is int and app_id > 0:
            key = (fields["name"], app_id, None)
        else:
            key = (fields["name"], None, fields["id"])
        prior = latest.get(key)
        if prior is None or fields["id"] > prior.fields["id"]:
            latest[key] = check
    return tuple(latest.values())


def main_verdict(
    resource: GitHubResource, *, require_attribution: bool = False
) -> GitHubRecord | None:
    return next(
        (
            row
            for row in resource.records
            if row.fields["status"] == "completed"
            and (not require_attribution or row.details.get("main_branch_run") is True)
        ),
        None,
    )


def unresolved_threads(resource: GitHubResource) -> tuple[GitHubRecord, ...]:
    return tuple(row for row in resource.records if not row.fields["resolved"])
