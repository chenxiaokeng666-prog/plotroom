"""A verdict says which input its ``as_of`` comes from, and when each input was observed."""

from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path

from fakes import FixedClock
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.events import format_time
from plotroom.core.github import FetchCursor, PullRequest
from plotroom.core.github_projection import GitHubResource
from plotroom.core.kodus_review import KodusReviewPolicy
from plotroom.core.ledger import Ledger
from plotroom.core.merge_controller import log_verdict
from plotroom.core.merge_gate import GatePolicy, GateSnapshot, GateVerdict, evaluate_gate
from plotroom.core.unit_of_work import UnitOfWork

NOW = datetime.fromisoformat("2026-12-03T12:00:00Z")
REPO = "fixture/repo"
HEAD = "a" * 40
POLICY = GatePolicy(1, pull_max_age=timedelta(hours=1))
NAMES = (
    "pull_request",
    "pull_list_poll",
    "checks",
    "commit_statuses",
    "review_threads",
    "main_ci",
    "labels",
    "main",
    "comparison",
    "pull_text",
)


def at(seconds_ago: int) -> str:
    return format_time(NOW - timedelta(seconds=seconds_ago))


def snapshot(**ages: int) -> GateSnapshot:
    """A snapshot with every input observed ten seconds ago, but for those named in ``ages``."""

    def seen(name: str) -> str:
        return at(ages.get(name, 10))

    def resource(name: str) -> GitHubResource:
        return GitHubResource((), as_of=seen(name))

    pull = PullRequest(REPO, 4, "worker", HEAD, REPO, "open", at(0), seen("pull_request"), True, 1)
    return GateSnapshot(
        pull,
        resource("checks"),
        FetchCursor("", seen("pull_list_poll"), 1),
        commit_statuses=resource("commit_statuses"),
        threads=resource("review_threads"),
        main_ci=resource("main_ci"),
        labels=resource("labels"),
        main=resource("main"),
        comparison=resource("comparison"),
        pull_text=resource("pull_text"),
        kodus_review=resource("kodus_review"),
    )


def judged(given: GateSnapshot, policy: GatePolicy = POLICY) -> GateVerdict:
    return evaluate_gate(given, policy, NOW)


def times(verdict: GateVerdict) -> dict[str, str]:
    return {entry.name: entry.as_of for entry in verdict.inputs}


def test_a_verdict_whose_oldest_input_is_the_pull_request_row_names_it() -> None:
    verdict = judged(snapshot(pull_request=1800))
    # The row is inside its own longer window, so the rules went past it to the checks.
    assert verdict.reasons[0].code != "pr_stale"
    assert (verdict.as_of, verdict.as_of_input) == (at(1800), "pull_request")
    assert times(verdict) == {name: at(1800 if name == "pull_request" else 10) for name in NAMES}


def test_a_verdict_whose_oldest_input_is_main_names_it() -> None:
    verdict = judged(snapshot(main=90, pull_request=40))
    assert (verdict.as_of, verdict.as_of_input) == (at(90), "main")
    # Oldest first, and each input has its own time.
    assert [(entry.name, entry.as_of) for entry in verdict.inputs[:2]] == [
        ("main", at(90)),
        ("pull_request", at(40)),
    ]
    assert times(verdict)["checks"] == at(10)


def test_inputs_of_the_same_age_keep_the_documented_order() -> None:
    verdict = judged(snapshot())
    assert tuple(entry.name for entry in verdict.inputs) == NAMES
    assert (verdict.as_of, verdict.as_of_input) == (at(10), "pull_request")


def test_an_early_refusal_lists_the_inputs_no_rule_evaluated() -> None:
    given = replace(snapshot(comparison=500), freeze_reason="deploy")
    verdict = judged(given)
    assert verdict.reasons[0].code == "deploy_window"
    assert (verdict.as_of, verdict.as_of_input) == (at(500), "comparison")
    assert set(times(verdict)) == set(NAMES)


def test_an_input_with_no_usable_time_is_left_out() -> None:
    given = replace(
        snapshot(),
        checks=None,
        main=GitHubResource((), as_of=""),
        labels=GitHubResource((), as_of="2026-12-03T11:00:00"),  # no time zone
    )
    verdict = judged(given)
    assert set(times(verdict)) == set(NAMES) - {"checks", "main", "labels"}
    assert verdict.as_of == min(entry.as_of for entry in verdict.inputs)


def test_the_kodus_review_counts_only_when_one_is_required() -> None:
    given = snapshot(kodus_review=700)
    assert "kodus_review" not in times(judged(given))
    required = replace(POLICY, kodus_review=KodusReviewPolicy(1, "kody", "Kody"))
    verdict = judged(given, required)
    assert (verdict.as_of, verdict.as_of_input) == (at(700), "kodus_review")


def test_a_verdict_with_nothing_observed_names_no_input() -> None:
    verdict = judged(GateSnapshot(None, None))
    assert (verdict.as_of, verdict.as_of_input, verdict.inputs) == (None, None, ())


async def test_the_recorded_verdict_carries_the_input_and_the_times(tmp_path: Path) -> None:
    store = SqliteStore("fixture", tmp_path)
    await store.migrate()
    ledger = Ledger(
        store,
        build_catalog(frozenset(), github_repository=REPO),
        FixedClock(NOW),
        github_repository=REPO,
    )
    ledger.start()
    try:
        given = snapshot(main=90)
        verdict = judged(given)
        assert given.pull is not None
        pull = given.pull

        async def record(uow: UnitOfWork) -> dict[str, object]:
            await log_verdict(uow, pull, verdict, None)
            recorded = await uow.latest_merge_verdict(REPO, pull.number)
            assert recorded is not None
            return recorded.fields

        fields = await ledger.run("system", record)
        assert (fields["as_of"], fields["as_of_input"]) == (at(90), "main")
        assert fields["inputs"] == [asdict(entry) for entry in verdict.inputs]
    finally:
        await ledger.stop()
        await store.close()
