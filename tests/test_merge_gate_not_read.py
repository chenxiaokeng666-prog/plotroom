"""Evidence not read yet waits under a code of its own; a failed or refused read names its cause."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from plotroom.core.events import format_time
from plotroom.core.github_projection import FAILING, REFUSED, GitHubResource
from plotroom.core.merge_gate import GateSnapshot, GateVerdict, evaluate_gate
from test_github_details import FIRST, MAIN_SHA, SECOND
from test_merge_gate_main import BRANCH, POLICY
from test_merge_gate_rule2 import CHECKED_AT
from test_merge_gate_rule5 import SNAPSHOT, text

READY = replace(SNAPSHOT, pull_text=text("", "Refs #1"))
SINCE = format_time(CHECKED_AT - timedelta(minutes=5))
LAST_SEEN = format_time(CHECKED_AT - timedelta(seconds=10))
OLD_TIP = "9" * 40
WAITING = f"head {FIRST[:8]} has not been compared with {BRANCH}'s tip {MAIN_SHA[:8]} yet"
UNCOMPARED = "could not compare the PR with the default branch"


def judge(snapshot: GateSnapshot) -> GateVerdict:
    return evaluate_gate(snapshot, POLICY, CHECKED_AT)


def first(snapshot: GateSnapshot) -> tuple[str, str, int]:
    verdict = judge(snapshot)
    assert verdict.verdict == "REFUSE"
    reason = verdict.reasons[0]
    return reason.code, reason.detail, reason.exit_class


def failing(since: str = SINCE, last_seen: str = LAST_SEEN) -> dict[str, Any]:
    return {"since": since, "last_seen": last_seen, "error": "ConnectError"}


def test_the_ready_snapshot_merges() -> None:
    assert judge(READY).verdict == "MERGE"


# Backlog 51 (#444): a new head's checks.


def test_a_new_head_whose_checks_are_not_read_waits_under_its_own_code() -> None:
    verdict = judge(replace(READY, checks=None))
    assert verdict.verdict == "REFUSE"
    assert [(r.code, r.detail, r.exit_class) for r in verdict.reasons] == [
        ("checks_not_read", f"the checks of head {FIRST[:8]} have not been read yet", 2)
    ]
    assert "checks" not in {entry.name for entry in verdict.inputs}


def test_a_check_run_read_that_keeps_failing_names_the_read_and_since_when() -> None:
    checks = GitHubResource((), complete=False, as_of=LAST_SEEN, attributes={FAILING: failing()})
    assert first(replace(READY, checks=checks)) == (
        "checks_unreadable",
        f"could not read the checks: the check runs read has failed since {SINCE}",
        2,
    )


def test_one_failed_check_run_read_is_not_yet_a_standing_failure() -> None:
    attributes = {FAILING: failing(LAST_SEEN, LAST_SEEN)}
    checks = GitHubResource((), complete=False, as_of=LAST_SEEN, attributes=attributes)
    assert first(replace(READY, checks=checks))[:2] == (
        "checks_unreadable",
        "could not read the checks",
    )


def test_a_refused_check_run_read_still_names_the_credential() -> None:
    attributes = {REFUSED: {"status": 403, "endpoint": "/check-runs"}}
    checks = GitHubResource((), complete=False, as_of=LAST_SEEN, attributes=attributes)
    assert first(replace(READY, checks=checks))[:2] == (
        "checks_unreadable",
        "the credential cannot read the check runs (HTTP 403)",
    )


# Backlog 52 (#445): the comparison with the default branch.


def comparison(*, complete: bool = True, **changes: Any) -> GitHubResource:
    assert READY.comparison is not None
    attributes = {**READY.comparison.attributes, **changes}
    return replace(READY.comparison, complete=complete, attributes=attributes)


@pytest.mark.parametrize(
    ("stored", "why"),
    [
        (comparison(main_tip=OLD_TIP), f"the stored comparison is for tip {OLD_TIP[:8]}"),
        (comparison(head_sha=SECOND), f"the stored comparison is for head {SECOND[:8]}"),
        (comparison(pull_updated_at="2026-11-22T11:00:00Z"), "the PR changed after"),
        (comparison(pull_version=0), "the PR changed after"),
        (comparison(branch="master"), "the stored comparison is for branch master"),
        (None, "no comparison is stored"),
    ],
    ids=["earlier-tip", "earlier-head", "pr-updated", "pr-version", "branch", "missing"],
)
def test_a_comparison_not_read_for_this_head_and_tip_says_so(
    stored: GitHubResource | None, why: str
) -> None:
    code, detail, exit_class = first(replace(READY, comparison=stored))
    assert (code, exit_class) == ("overlap_not_compared", 2)
    assert detail.startswith(f"{WAITING}: {why}")


def test_a_stale_comparison_says_when_it_was_read() -> None:
    read_at = format_time(CHECKED_AT - timedelta(minutes=30))
    stored = replace(comparison(), as_of=read_at)
    code, detail, _ = first(replace(READY, comparison=stored))
    assert code == "overlap_not_compared"
    assert detail == (
        f"head {FIRST[:8]} has not been compared with {BRANCH}'s tip {MAIN_SHA[:8]} since "
        f"{read_at}, outside the evidence window"
    )


def test_a_comparison_read_that_keeps_failing_names_the_read_even_with_old_pins() -> None:
    # A failed read merges into the row, which keeps the pins of the last good read.
    stored = comparison(complete=False, main_tip=OLD_TIP, **{FAILING: failing()})
    assert first(replace(READY, comparison=stored))[:2] == (
        "overlap_unreadable",
        f"{UNCOMPARED}: the comparison read has failed since {SINCE}",
    )


def test_a_refused_comparison_read_names_the_credential_and_status() -> None:
    stored = comparison(complete=False, **{REFUSED: {"status": 403, "endpoint": "/compare"}})
    assert first(replace(READY, comparison=stored))[:2] == (
        "overlap_unreadable",
        f"{UNCOMPARED}: the credential cannot read the comparison with the default branch "
        "(HTTP 403)",
    )


def test_an_incomplete_comparison_with_no_cause_says_the_read_did_not_complete() -> None:
    stored = comparison(complete=False)
    assert first(replace(READY, comparison=stored))[:2] == (
        "overlap_unreadable",
        f"{UNCOMPARED}: the last comparison read did not complete",
    )


def test_a_pr_whose_head_repository_is_gone_says_so() -> None:
    assert READY.pull is not None
    pull = replace(READY.pull, head_repository=None)
    stored = GitHubResource((), complete=False, as_of=LAST_SEEN)
    assert first(replace(READY, pull=pull, comparison=stored))[:2] == (
        "overlap_unreadable",
        f"{UNCOMPARED}: the PR's head repository is gone",
    )


def test_an_incomplete_default_branch_read_is_named() -> None:
    assert READY.main is not None
    main = replace(READY.main, complete=False)
    assert first(replace(READY, main=main))[:2] == (
        "overlap_unreadable",
        f"{UNCOMPARED}: the read of {BRANCH}'s run list did not complete",
    )


def test_a_stale_default_branch_read_waits() -> None:
    assert READY.main is not None
    read_at = format_time(CHECKED_AT - timedelta(days=1))
    main = replace(READY.main, as_of=read_at)
    assert first(replace(READY, main=main))[:2] == (
        "overlap_not_compared",
        f"{BRANCH}'s run list was last read at {read_at}, outside the evidence window",
    )


def test_tips_that_disagree_wait_for_the_reads_to_catch_up() -> None:
    assert READY.main is not None
    main = replace(READY.main, attributes={**READY.main.attributes, "head_sha": OLD_TIP})
    assert first(replace(READY, main=main))[:2] == (
        "overlap_not_compared",
        f"{BRANCH}'s run list shows tip {OLD_TIP[:8]} and its CI runs show tip {MAIN_SHA[:8]}; "
        "the two reads have not caught up with each other",
    )


def test_a_malformed_stored_comparison_is_named() -> None:
    stored = comparison(pull_paths="not a list")
    assert first(replace(READY, comparison=stored))[:2] == (
        "overlap_unreadable",
        f"{UNCOMPARED}: the stored comparison cannot be read",
    )


@pytest.mark.parametrize(
    "stored",
    [
        comparison(main_tip=OLD_TIP),
        comparison(complete=False),
        comparison(complete=False, **{FAILING: failing()}),
        None,
    ],
)
def test_no_overlap_refusal_is_left_with_the_bare_text(stored: GitHubResource | None) -> None:
    code, detail, _ = first(replace(READY, comparison=stored))
    assert code in {"overlap_unreadable", "overlap_not_compared"}
    assert detail != UNCOMPARED


@pytest.mark.parametrize(
    ("cause", "detail"),
    [
        ({REFUSED: {"status": 403, "endpoint": "/compare"}}, "the credential cannot read"),
        ({FAILING: failing()}, f"the comparison read has failed since {SINCE}"),
    ],
    ids=["refused", "failing"],
)
def test_an_old_refused_or_failing_comparison_still_names_its_cause(
    cause: dict[str, Any], detail: str
) -> None:
    # The detail poll reaches each PR in turn, so the row can be older than the evidence window.
    stored = replace(
        comparison(complete=False, **cause), as_of=format_time(CHECKED_AT - timedelta(minutes=30))
    )
    code, shown, _ = first(replace(READY, comparison=stored))
    assert code == "overlap_unreadable"
    assert detail in shown
