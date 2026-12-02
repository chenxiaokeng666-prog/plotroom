"""The merge gate's evidence window follows the polling period the poller measured."""

import math
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from plotroom.core.github_projection import GitHubResource
from plotroom.core.merge_gate import (
    MAX_WINDOW,
    GatePolicy,
    GateSnapshot,
    determine_main_verdict,
    evidence_window,
    widen_for_cycle,
)

NOW = datetime.fromisoformat("2026-12-02T12:00:00+00:00")
POLICY = GatePolicy(
    min_checks=1,
    max_age=timedelta(seconds=120),
    pull_max_age=timedelta(seconds=62 * 60),
    ci_workflow="ci.yml",
)


def measured(period: object, *, complete: bool = True, walk_span: object = None) -> GateSnapshot:
    attributes = (
        {"period": period} if walk_span is None else {"period": period, "walk_span": walk_span}
    )
    cycle = GitHubResource((), complete, attributes, 1, "2026-12-02T12:00:00+00:00")
    return GateSnapshot(None, None, poll_cycle=cycle)


def test_the_window_is_as_configured_until_a_period_is_measured() -> None:
    assert widen_for_cycle(GateSnapshot(None, None), POLICY) == POLICY


def test_a_slow_cycle_stretches_the_window_and_the_pull_request_window() -> None:
    widened = widen_for_cycle(measured(293), POLICY)
    assert widened.max_age == timedelta(seconds=586)
    assert widened.pull_max_age == timedelta(seconds=62 * 293)
    assert replace(widened, max_age=POLICY.max_age, pull_max_age=POLICY.pull_max_age) == POLICY


def test_a_fast_cycle_never_shrinks_the_window() -> None:
    assert widen_for_cycle(measured(20), POLICY) == POLICY
    assert evidence_window(timedelta(seconds=360), 100) == timedelta(seconds=360)


def test_the_window_stops_growing_at_the_cap() -> None:
    widened = widen_for_cycle(measured(5000), POLICY)
    assert widened.max_age == MAX_WINDOW
    assert widened.pull_max_age == timedelta(seconds=62 * MAX_WINDOW.total_seconds())


def test_the_pull_request_window_covers_the_time_since_the_last_walk() -> None:
    # The cycles have sped up to the poll interval, yet the last walk was five hours ago.
    widened = widen_for_cycle(measured(60, walk_span=5 * 3600), POLICY)
    assert widened.max_age == POLICY.max_age
    assert widened.pull_max_age == timedelta(seconds=5 * 3600 + 120)
    # A record cannot stretch it without bound.
    absurd = widen_for_cycle(measured(60, walk_span=10**9), POLICY)
    assert absurd.pull_max_age == timedelta(seconds=62 * 900)
    assert widen_for_cycle(measured(60, walk_span=-1), POLICY) == POLICY


@pytest.mark.parametrize("period", [True, "300", None, -5, 0, math.inf, math.nan, 10**400])
def test_a_bad_record_leaves_the_window_alone(period: object) -> None:
    assert widen_for_cycle(measured(period), POLICY) == POLICY


def test_an_incomplete_record_leaves_the_window_alone() -> None:
    assert widen_for_cycle(measured(293, complete=False), POLICY) == POLICY


def main_ci(age_seconds: int) -> GitHubResource:
    return GitHubResource(
        (),
        attributes={"workflow": "ci.yml", "branch": "main", "head_sha": "a" * 40},
        as_of=(NOW - timedelta(seconds=age_seconds)).isoformat(),
    )


def test_main_ci_five_minutes_old_is_unreadable_unless_the_cycle_is_that_slow() -> None:
    plain = GateSnapshot(None, None, main_ci=main_ci(290))
    assert determine_main_verdict(plain, POLICY, NOW).kind == "unreadable"
    slow = replace(plain, poll_cycle=measured(293).poll_cycle)
    assert determine_main_verdict(slow, POLICY, NOW).kind == "none"  # read, with no verdict yet
    # Evidence older than the stretched window still refuses.
    old = replace(slow, main_ci=main_ci(700))
    assert determine_main_verdict(old, POLICY, NOW).kind == "unreadable"


def test_a_cycle_that_fits_the_cap_keeps_its_rows_until_the_next_walk() -> None:
    # 600 s cycles fit the 15 minute window; a full walk comes 60 of them, 36,000 s, apart.
    widened = widen_for_cycle(measured(600), POLICY)
    assert widened.max_age == MAX_WINDOW
    assert widened.pull_max_age is not None
    assert widened.pull_max_age >= timedelta(seconds=60 * 600)
