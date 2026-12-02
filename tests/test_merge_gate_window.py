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
    assert widen_for_cycle(GateSnapshot(None, None), POLICY, NOW) == POLICY


def test_a_slow_cycle_stretches_the_window_and_the_pull_request_window() -> None:
    widened = widen_for_cycle(measured(293), POLICY, NOW)
    assert widened.max_age == timedelta(seconds=586)
    assert widened.pull_max_age == timedelta(seconds=62 * 293)
    assert replace(widened, max_age=POLICY.max_age, pull_max_age=POLICY.pull_max_age) == POLICY


def test_a_fast_cycle_never_shrinks_the_window() -> None:
    assert widen_for_cycle(measured(20), POLICY, NOW) == POLICY
    assert evidence_window(timedelta(seconds=360), 100) == timedelta(seconds=360)


def test_the_window_stops_growing_at_the_cap() -> None:
    widened = widen_for_cycle(measured(5000), POLICY, NOW)
    assert widened.max_age == MAX_WINDOW
    assert widened.pull_max_age == timedelta(seconds=62 * MAX_WINDOW.total_seconds())


def test_the_pull_request_window_covers_the_time_since_the_last_walk() -> None:
    # The cycles have sped up to the poll interval, yet the last walk was five hours ago.
    widened = widen_for_cycle(measured(60, walk_span=5 * 3600), POLICY, NOW)
    assert widened.max_age == POLICY.max_age
    assert widened.pull_max_age == timedelta(seconds=5 * 3600 + 120)
    # A record cannot stretch it without bound.
    absurd = widen_for_cycle(measured(60, walk_span=10**9), POLICY, NOW)
    assert absurd.pull_max_age == timedelta(seconds=62 * 900)
    assert widen_for_cycle(measured(60, walk_span=-1), POLICY, NOW) == POLICY


@pytest.mark.parametrize("period", [True, "300", None, -5, 0, math.inf, math.nan, 10**400])
def test_a_bad_record_leaves_the_window_alone(period: object) -> None:
    assert widen_for_cycle(measured(period), POLICY, NOW) == POLICY


def test_an_incomplete_record_leaves_the_window_alone() -> None:
    assert widen_for_cycle(measured(293, complete=False), POLICY, NOW) == POLICY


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
    widened = widen_for_cycle(measured(600), POLICY, NOW)
    assert widened.max_age == MAX_WINDOW
    assert widened.pull_max_age is not None
    assert widened.pull_max_age >= timedelta(seconds=60 * 600)


def running(began_ago: object, *, period: object = None, complete: bool = True) -> GateSnapshot:
    """A snapshot whose poller says a cycle began ``began_ago`` seconds before NOW."""
    attributes: dict[str, object] = {}
    if isinstance(began_ago, int | float):
        attributes["began"] = (NOW - timedelta(seconds=began_ago)).isoformat()
    elif began_ago is not None:
        attributes["began"] = began_ago
    if period is not None:
        attributes["period"] = period
    cycle = GitHubResource((), complete, attributes, 1, NOW.isoformat())
    return GateSnapshot(None, None, poll_cycle=cycle)


def test_a_cycle_in_progress_stretches_the_window_until_one_is_measured() -> None:
    # The first cycle of a trial took 189 s; judged at 150 s into it the window is the 120 s
    # configured plus the 150 s the cycle has run, which holds everything read during the cycle.
    assert widen_for_cycle(running(150), POLICY, NOW).max_age == timedelta(seconds=270)
    assert widen_for_cycle(running(189), POLICY, NOW).max_age == timedelta(seconds=309)
    assert widen_for_cycle(running(0.001), POLICY, NOW).max_age >= POLICY.max_age
    # The pull request row window rests on the cycles between full walks, not on a lower bound.
    assert widen_for_cycle(running(189), POLICY, NOW).pull_max_age == POLICY.pull_max_age


def test_the_pull_request_row_window_is_at_least_the_widened_evidence_window() -> None:
    short = replace(POLICY, max_age=timedelta(seconds=2), pull_max_age=timedelta(seconds=62))
    widened = widen_for_cycle(running(100), short, NOW)
    assert widened.max_age == timedelta(seconds=102)
    assert widened.pull_max_age == timedelta(seconds=102)
    assert (
        widen_for_cycle(running(100), replace(short, pull_max_age=None), NOW).pull_max_age is None
    )


@pytest.mark.parametrize("age_at_start", [5, 100, 119, 120, 121, 130, 600])
def test_evidence_does_not_turn_fresh_again_while_the_first_cycle_runs(age_at_start: int) -> None:
    """The cutoff stays where it was at the start: stale stays stale; fresh goes stale at the cap."""
    verdicts: list[bool] = []
    for elapsed in range(0, 5000, 7):
        window = widen_for_cycle(running(elapsed), POLICY, NOW).max_age
        verdicts.append(timedelta(seconds=age_at_start + elapsed) <= window)
    assert verdicts[0] is (age_at_start <= POLICY.max_age.total_seconds())
    assert verdicts == sorted(verdicts, reverse=True)  # fresh, then stale; never stale, then fresh


def test_the_window_of_a_cycle_in_progress_stops_growing_at_the_cap() -> None:
    capped = widen_for_cycle(running(50_000), POLICY, NOW)
    assert capped.max_age == MAX_WINDOW
    assert widen_for_cycle(running(MAX_WINDOW.total_seconds()), POLICY, NOW).max_age == MAX_WINDOW


def test_a_measured_period_wins_over_the_cycle_in_progress() -> None:
    assert widen_for_cycle(running(700, period=293), POLICY, NOW).max_age == timedelta(seconds=586)


@pytest.mark.parametrize("began", ["yesterday", "2026-12-02T12:00:00", [], "", None])
def test_a_bad_mark_of_a_cycle_in_progress_leaves_the_window_alone(began: object) -> None:
    assert widen_for_cycle(running(began), POLICY, NOW) == POLICY
    future = (NOW + timedelta(minutes=10)).isoformat()
    assert widen_for_cycle(running(future), POLICY, NOW) == POLICY
    assert widen_for_cycle(running(500, complete=False), POLICY, NOW) == POLICY


def test_main_ci_is_readable_through_a_slow_first_cycle_and_stale_once_the_poller_stops() -> None:
    # 200 s into the first cycle, a run read 190 s ago is in the window (120 s configured);
    # a poller that stopped mid-cycle 40 minutes ago has no run young enough, whatever the
    # lower bound says.
    plain = GateSnapshot(None, None, main_ci=main_ci(190))
    assert determine_main_verdict(plain, POLICY, NOW).kind == "unreadable"
    slow = replace(plain, poll_cycle=running(200).poll_cycle)
    assert determine_main_verdict(slow, POLICY, NOW).kind == "none"  # read, with no verdict yet
    stopped = GateSnapshot(None, None, main_ci=main_ci(2400), poll_cycle=running(2400).poll_cycle)
    assert determine_main_verdict(stopped, POLICY, NOW).kind == "unreadable"
