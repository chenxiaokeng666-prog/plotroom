"""Signed GitHub deliveries wake the project's poller between intervals (ticket 26, AD-19)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import write_config
from fakes import FixedClock
from patience import HANG_GUARD, hang_guard, start_daemon, stop_daemon
from plotroom.adapters import github as github_module
from plotroom.adapters.github import (
    GitHubPoller,
    GitHubRateLimited,
    LocalGitHubCredential,
    PullRequestFetcher,
)
from plotroom.adapters.github.budget import RateBudget, RateFloor
from plotroom.adapters.github.wake import (
    ABSORBED,
    CHECKS,
    DEPLOYMENT,
    DROPPED,
    DUPLICATE,
    ISSUES,
    MAIN,
    MAX_DELIVERY_IDS,
    MAX_PENDING,
    MAX_REQUESTS,
    MAX_STARTS,
    PULL,
    QUEUED,
    REPOSITORY_WIDE,
    REVIEWS,
    STATUS,
    ForcedAllowance,
    ForcedReadStopped,
    WakeCounters,
    WakeQueue,
    WakeTarget,
)
from plotroom.adapters.github.webhook import (
    MAX_BODY,
    WEBHOOK_PATH,
    GitHubWebhookReceiver,
    WebhookKeys,
    WebhookKeySource,
    WebhookProject,
    classify,
)
from plotroom.adapters.mcp import build_app
from plotroom.app import serve as serve_module
from plotroom.app.config import ConfigError, load_config
from plotroom.app.serve import Daemon
from plotroom.core import ledger as ledger_module
from plotroom.core.checklists import HeadMove
from plotroom.core.github import DETAILS, PULL_DETAIL_ATTEMPT_PREFIX, PULL_REQUESTS, FetchRetry
from plotroom.core.github_projection import CHECKS as CHECKS_RESOURCE
from plotroom.core.github_projection import COMMENTS, COMMIT_STATUSES, ISSUE_TREE, THREADS
from plotroom.core.github_projection import MAIN as MAIN_RESOURCE
from plotroom.core.reports import DEPLOY_STATUS
from plotroom.core.snapshot import render_snapshot
from plotroom.ports.secrets import SecretResolutionError
from test_github import HEAD as FIXTURE_HEAD
from test_github import REPO as FIXTURE_REPO
from test_github import (  # noqa: F401 - the fixture is used by name
    TOKEN,
    FixtureGitHub,
    github_fixture,  # pyright: ignore[reportUnusedImport]
    pull,
)
from test_github_details import FIRST, MAIN_SHA, SECOND
from test_github_rate_floor import FLOOR, REPO, open_verdict, rig

SECRET = b"fixture-signing-secret"
OTHER = b"another-signing-secret"
DELIVERY = "72d3162e-cc78-11e3-81ab-4c9367dc0958"


def sign(body: bytes, secret: bytes = SECRET) -> bytes:
    return b"sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest().encode()


def payload(repository: str = "Fixture/Repo", **fields: Any) -> bytes:
    return json.dumps(
        {"repository": {"full_name": repository, "default_branch": "trunk"}, **fields}
    ).encode()


def pull_event(number: int = 4, repository: str = "Fixture/Repo") -> bytes:
    return payload(repository, action="opened", number=number, pull_request={"number": number})


class Clock:
    """Monotonic seconds a test moves by hand."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Delivery:
    """A raw ASGI request, so a test sees what the receiver read and answered."""

    def __init__(
        self,
        body: bytes,
        *,
        event: str = "pull_request",
        signature: bytes | None = None,
        delivery: str | None = DELIVERY,
        method: str = "POST",
        chunks: int = 1,
        declare_length: bool = True,
        extra: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        headers: list[tuple[bytes, bytes]] = [(b"host", b"127.0.0.1:8765")]
        if signature is not None:
            headers.append((b"x-hub-signature-256", signature))
        headers.append((b"x-github-event", event.encode()))
        if delivery is not None:
            headers.append((b"x-github-delivery", delivery.encode()))
        if declare_length:
            headers.append((b"content-length", str(len(body)).encode()))
        headers.extend(extra or [])
        self.scope = {"type": "http", "method": method, "path": WEBHOOK_PATH, "headers": headers}
        size = max(1, -(-len(body) // chunks))
        self._parts = [body[i : i + size] for i in range(0, len(body), size)] or [b""]
        self.reads = 0
        self.status: int | None = None
        self.body = b""
        self.headers: dict[bytes, bytes] = {}

    async def receive(self) -> dict[str, Any]:
        self.reads += 1
        part = self._parts.pop(0) if self._parts else b""
        return {"type": "http.request", "body": part, "more_body": bool(self._parts)}

    async def send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = dict(message["headers"])
        else:
            self.body += message.get("body", b"")

    async def to(self, app: Callable[..., Awaitable[None]]) -> Delivery:
        await app(self.scope, self.receive, self.send)
        return self


async def keys_for(secrets: dict[str, bytes]) -> WebhookKeys:
    environment = {f"KEY_{name}": value.decode() for name, value in secrets.items()}
    keys = WebhookKeys({name: WebhookKeySource(env=f"KEY_{name}") for name in secrets}, environment)
    for name in secrets:
        await keys.resolve(name)
    return keys


async def receiver_for(
    secrets: dict[str, bytes],
    repositories: dict[str, str],
    counters: WakeCounters | None = None,
    clock: Clock | None = None,
) -> tuple[GitHubWebhookReceiver, dict[str, WakeQueue]]:
    counters = counters or WakeCounters()
    queues = {name: WakeQueue(counters, now=clock or Clock(), window=1.0) for name in repositories}
    projects = {name: WebhookProject(repo, queues[name]) for name, repo in repositories.items()}
    return GitHubWebhookReceiver(await keys_for(secrets), projects, counters), queues


# --- the response ladder (matrix rows) ------------------------------------------------------


async def test_disabled_path_is_404_without_a_bearer_and_webhooks_reach_nothing_else() -> None:
    backups: list[str] = []

    async def no_one(_: str) -> None:
        return None

    async def backup(project: str) -> str:
        backups.append(project)
        return "file"

    body = pull_event()
    headers = {"X-Hub-Signature-256": sign(body).decode(), "X-GitHub-Event": "pull_request"}
    disabled = build_app(("fixture",), ("127.0.0.1:*",), ledgers={}, authenticate=no_one)
    receiver, queues = await receiver_for({"fixture": SECRET}, {"fixture": "fixture/repo"})
    enabled = build_app(
        ("fixture",),
        ("127.0.0.1:*",),
        ledgers={},
        authenticate=no_one,
        backup=backup,
        webhook=receiver,
    )
    base = "http://127.0.0.1:8765"
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(disabled), base_url=base) as off,
        httpx.AsyncClient(transport=httpx.ASGITransport(enabled), base_url=base) as on,
    ):
        for method in ("POST", "GET"):
            answer = await off.request(method, WEBHOOK_PATH, content=body, headers=headers)
            assert answer.status_code == 404
        # The host check runs first, enabled or not.
        foreign = {**headers, "Host": "foreign.invalid"}
        assert (await on.post(WEBHOOK_PATH, content=body, headers=foreign)).status_code == 421
        assert (await off.post(WEBHOOK_PATH, content=body, headers=foreign)).status_code == 421
        # Only the exact path; a signature authenticates neither the tools nor a backup.
        assert (await on.post(WEBHOOK_PATH + "/", content=body, headers=headers)).status_code == 401
        assert (await on.post("/mcp", content=body, headers=headers)).status_code == 401
        assert (await on.post("/backup", content=body, headers=headers)).status_code == 401
        assert backups == []
        accepted = await on.post(
            WEBHOOK_PATH, content=body, headers={**headers, "X-GitHub-Delivery": DELIVERY}
        )
        assert (accepted.status_code, accepted.content) == (202, b"")
        assert queues["fixture"].pending == 1


@pytest.mark.parametrize(
    "signatures",
    [
        [],
        [b"sha256=" + b"0" * 63],
        [b"sha1=" + b"0" * 40],
        [b"sha256=" + b"g" * 64],
        [b"sha256=" + b"0" * 64, b"sha256=" + b"0" * 64],
    ],
)
async def test_an_absent_malformed_or_repeated_signature_is_401_with_the_body_unread(
    signatures: list[bytes],
) -> None:
    receiver, queues = await receiver_for({"p": SECRET}, {"p": "fixture/repo"})
    request = Delivery(pull_event(), extra=[(b"x-hub-signature-256", s) for s in signatures])
    await request.to(receiver)
    assert (request.status, request.body, request.reads) == (401, b"", 0)
    assert receiver.counters.rejected == 1
    assert receiver.counters.verified == 0
    assert queues["p"].pending == 0


async def test_oversized_bodies_are_413_declared_or_streamed_and_never_parsed() -> None:
    receiver, queues = await receiver_for({"p": SECRET}, {"p": "fixture/repo"})
    big = b"{" + b" " * (2 * MAX_BODY) + b"}"
    declared = await Delivery(big, signature=sign(big)).to(receiver)
    assert (declared.status, declared.reads) == (413, 0)
    # No Content-Length: the receiver counts what it reads and stops past the limit.
    streamed = await Delivery(big, signature=sign(big), chunks=8, declare_length=False).to(receiver)
    assert streamed.status == 413
    assert 0 < streamed.reads < 8
    assert receiver.counters.rejected == 2
    assert queues["p"].pending == 0


async def test_a_digest_that_matches_no_key_is_401_after_a_bounded_read() -> None:
    receiver, queues = await receiver_for({"p": SECRET}, {"p": "fixture/repo"})
    body = pull_event()
    request = await Delivery(body, signature=sign(body, OTHER)).to(receiver)
    assert (request.status, request.body) == (401, b"")
    assert request.reads == 1
    assert queues["p"].pending == 0


async def test_ping_is_200_unknown_events_202_and_malformed_json_400_without_queueing() -> None:
    receiver, queues = await receiver_for({"p": SECRET}, {"p": "fixture/repo"})
    body = payload()
    ping = await Delivery(body, signature=sign(body), event="ping").to(receiver)
    assert (ping.status, ping.body) == (200, b"")
    unknown = await Delivery(b"not json", signature=sign(b"not json"), event="fork").to(receiver)
    assert (unknown.status, unknown.body) == (202, b"")
    for broken in (b"not json", b"[1, 2]", b"\xff\xfe", b"[" * 100_000):
        bad = await Delivery(broken, signature=sign(broken)).to(receiver)
        assert (bad.status, bad.body) == (400, b"")
    assert queues["p"].pending == 0
    # A malformed delivery was not cached: the same ID with a good body still schedules.
    good = pull_event()
    assert (await Delivery(good, signature=sign(good)).to(receiver)).status == 202
    assert queues["p"].pending == 1


async def test_unknown_repository_other_key_and_eligible_get_the_same_empty_202() -> None:
    receiver, queues = await receiver_for(
        {"a": SECRET, "b": OTHER}, {"a": "fixture/repo", "b": "fixture/other"}
    )
    answers: list[tuple[int | None, bytes, dict[bytes, bytes]]] = []
    for body, secret in (
        (pull_event(repository="nobody/else"), SECRET),  # unknown repository
        (pull_event(repository="fixture/other"), SECRET),  # known, but b's key did not verify
        (pull_event(), SECRET),  # eligible
    ):
        request = await Delivery(body, signature=sign(body, secret)).to(receiver)
        answers.append((request.status, request.body, request.headers))
    assert answers[0] == answers[1] == answers[2]
    assert answers[0][:2] == (202, b"")
    assert queues["a"].pending == 1
    assert queues["b"].pending == 0


async def test_routing_needs_both_the_verified_key_and_the_repository() -> None:
    # Two projects on one repository with a shared secret; a third with its own; a fourth with a
    # different repository and the shared secret.
    receiver, queues = await receiver_for(
        {"one": SECRET, "two": SECRET, "three": OTHER, "four": SECRET},
        {
            "one": "fixture/repo",
            "two": "fixture/repo",
            "three": "fixture/repo",
            "four": "fixture/other",
        },
    )
    body = pull_event(repository="FIXTURE/Repo")  # matched case-insensitively
    await Delivery(body, signature=sign(body)).to(receiver)
    assert {name: queue.pending for name, queue in queues.items()} == {
        "one": 1,
        "two": 1,
        "three": 0,
        "four": 0,
    }
    body = pull_event(5)
    await Delivery(body, signature=sign(body, OTHER), delivery=DELIVERY[:-1] + "1").to(receiver)
    assert queues["three"].pending == 1
    assert queues["one"].pending == 1


async def test_a_delivery_without_a_valid_id_is_202_and_schedules_nothing() -> None:
    receiver, queues = await receiver_for({"p": SECRET}, {"p": "fixture/repo"})
    body = pull_event()
    for delivery in (None, "not-a-uuid", DELIVERY + "0"):
        request = await Delivery(body, signature=sign(body), delivery=delivery).to(receiver)
        assert (request.status, request.body) == (202, b"")
    assert queues["p"].pending == 0


async def test_an_unresolved_key_fails_closed_for_its_project_only() -> None:
    keys = WebhookKeys(
        {"a": WebhookKeySource(env="A"), "b": WebhookKeySource(env="B")}, {"A": "alpha"}
    )
    await keys.resolve("a")
    counters = WakeCounters()
    queues = {name: WakeQueue(counters) for name in ("a", "b")}
    receiver = GitHubWebhookReceiver(
        keys, {name: WebhookProject("fixture/repo", q) for name, q in queues.items()}, counters
    )
    body = pull_event()
    assert (await Delivery(body, signature=sign(body, b"")).to(receiver)).status == 401
    assert (await Delivery(body, signature=sign(body, b"alpha")).to(receiver)).status == 202
    assert (queues["a"].pending, queues["b"].pending) == (1, 0)


async def test_logs_carry_event_delivery_outcome_and_counters_never_secret_body_or_signature(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="plotroom.github.webhook")
    receiver, _ = await receiver_for({"p": SECRET}, {"p": "fixture/repo"})
    marker = "body-marker-that-must-not-be-logged"
    body = payload(action=marker, number=4, pull_request={"number": 4})
    signature = sign(body)
    await Delivery(body, signature=signature).to(receiver)
    await Delivery(body, signature=signature, event="secret_event_name").to(receiver)
    await Delivery(body, signature=sign(body, OTHER), delivery="nope").to(receiver)
    records = [r for r in caplog.records if "outcome" in r.__dict__]
    assert [
        (r.__dict__["event"], r.__dict__["delivery"], r.__dict__["outcome"]) for r in records
    ] == [
        ("pull_request", DELIVERY, QUEUED),
        ("other", DELIVERY, "ignored_event"),
        ("pull_request", None, "bad_signature"),
    ]
    last = records[-1].__dict__
    assert (last["received"], last["verified"], last["rejected"]) == (3, 2, 1)
    text = json.dumps([r.__dict__ for r in records], default=str) + caplog.text
    for forbidden in (marker, SECRET.decode(), signature.decode(), signature.decode()[7:]):
        assert forbidden not in text
    assert "secret_event_name" not in text


# --- the queue: coalescing, caps and the delivery cache --------------------------------------


def test_a_burst_for_one_target_inside_the_window_is_one_poll() -> None:
    clock = Clock()
    queue = WakeQueue(now=clock)
    target = WakeTarget(PULL, "4")
    assert queue.offer("d0", [target]) == QUEUED
    for n in range(1, 5):
        clock.t += 0.1
        assert queue.offer(f"d{n}", [target]) == ABSORBED
    assert queue.counters.absorbed == 4
    assert queue.take() is None  # the window is still open
    assert queue.next_time() == pytest.approx(1001.0)
    clock.t = 1001.0
    assert queue.take() == frozenset({target})
    assert queue.take() is None
    # A later window can queue a follow-up even while the first poll runs.
    assert queue.offer("d9", [target]) == QUEUED
    assert queue.pending == 1


def test_a_recent_delivery_id_is_suppressed_after_its_poll_and_forgotten_after_a_day() -> None:
    clock = Clock()
    queue = WakeQueue(now=clock)
    assert queue.offer("same", [WakeTarget(PULL, "4")]) == QUEUED
    clock.t += 2
    assert queue.take() is not None
    assert queue.offer("same", [WakeTarget(PULL, "4")]) == DUPLICATE
    clock.t += 24 * 3600
    assert queue.offer("same", [WakeTarget(PULL, "4")]) == QUEUED


def test_the_delivery_cache_keeps_the_newest_ids() -> None:
    clock = Clock()
    queue = WakeQueue(now=clock)
    target = WakeTarget(PULL, "4")
    for n in range(MAX_DELIVERY_IDS + 1):
        queue.offer(f"id{n}", [target])
    assert queue.offer("id0", [target]) != DUPLICATE  # the oldest went
    assert queue.offer(f"id{MAX_DELIVERY_IDS}", [target]) == DUPLICATE


def test_pending_targets_are_capped_and_a_dropped_hint_is_not_recorded() -> None:
    queue = WakeQueue(now=Clock())
    for n in range(MAX_PENDING):
        assert queue.offer(f"d{n}", [WakeTarget(PULL, str(n + 1))]) == QUEUED
    assert queue.offer("extra", [WakeTarget(PULL, "999")]) == DROPPED
    assert queue.pending == MAX_PENDING
    # Room again later: the same ID was never recorded, so a redelivery is accepted.
    queue._open.clear()  # pyright: ignore[reportPrivateUsage]
    assert queue.offer("extra", [WakeTarget(PULL, "999")]) == QUEUED


def test_a_covering_cycle_absorbs_the_repository_wide_target_pending_at_its_start() -> None:
    clock = Clock()
    queue = WakeQueue(now=clock)
    queue.offer("d", [REPOSITORY_WIDE, WakeTarget(PULL, "4")])
    queue.cycle_started()
    assert queue.counters.absorbed == 0  # not until the cycle has read
    queue.cycle_covered()
    assert queue.counters.absorbed == 1
    clock.t += 2
    assert queue.take() == frozenset({WakeTarget(PULL, "4")})


def test_a_cycle_that_did_not_read_keeps_the_repository_wide_target() -> None:
    clock = Clock()
    queue = WakeQueue(now=clock)
    queue.offer("d", [REPOSITORY_WIDE])
    queue.cycle_started()  # the cycle then commits nothing: no cycle_covered
    queue.cycle_started()
    clock.t += 2
    assert queue.take() == frozenset({REPOSITORY_WIDE})
    assert queue.counters.absorbed == 0


def test_a_repository_wide_hint_arriving_during_a_cycle_is_not_dropped_by_it() -> None:
    clock = Clock()
    queue = WakeQueue(now=clock)
    queue.cycle_started()  # nothing pending when the cycle began
    queue.offer("d", [REPOSITORY_WIDE])
    queue.cycle_covered()
    clock.t += 2
    assert queue.take() == frozenset({REPOSITORY_WIDE})


def test_a_repository_wide_hint_absorbed_during_a_cycle_keeps_the_pending_target() -> None:
    clock = Clock()
    queue = WakeQueue(now=clock)
    queue.offer("d1", [REPOSITORY_WIDE])
    queue.cycle_started()  # pending when the cycle began
    # Asked again mid-cycle: absorbed into the pending target, and the cycle may have read past it.
    assert queue.offer("d2", [REPOSITORY_WIDE]) == ABSORBED
    queue.cycle_covered()
    clock.t += 2
    assert queue.take() == frozenset({REPOSITORY_WIDE})
    assert queue.offer("d2", [REPOSITORY_WIDE]) == DUPLICATE


async def test_a_failed_cycle_leaves_a_pending_repository_wide_hint_for_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, 4000) as r:
        clock = Clock()
        queue = WakeQueue(now=clock, window=0.0)
        poller = GitHubPoller(
            r.ledger,
            r.clock,
            REPO,
            LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
            PullRequestFetcher("https://api.github.com", REPO, r.budget),
            60,
            r.budget,
            queue,
        )
        cycles = 0
        real_poll = poller.poll

        async def poll(client: httpx.AsyncClient) -> bool:
            nonlocal cycles
            cycles += 1
            if cycles == 1:
                return await real_poll(client)  # the first walk
            if cycles == 2:
                return False  # this cycle commits nothing and runs no detail pass
            raise Stop

        details_runs = 0

        async def after_pull(client: httpx.AsyncClient) -> None:
            nonlocal details_runs
            details_runs += 1

        batches: list[frozenset[WakeTarget]] = []

        async def forced(
            client: httpx.AsyncClient, targets: Collection[WakeTarget], **_: Any
        ) -> bool:
            batches.append(frozenset(targets))
            return True

        async def wait(event: asyncio.Event, seconds: float) -> None:
            if cycles == 1:  # the hint arrives at the very end of cycle 1's rest
                queue.offer(DELIVERY, [REPOSITORY_WIDE])
                clock.t += seconds
            elif not event.is_set():
                clock.t += seconds

        @asynccontextmanager
        async def client(*_: Any, **__: Any) -> AsyncGenerator[httpx.AsyncClient]:
            yield r.client

        monkeypatch.setattr(github_module, "_wait", wait)
        monkeypatch.setattr(github_module, "repository_client", client)
        monkeypatch.setattr(poller, "poll", poll)
        # The hint is pending when cycle 2 starts; cycle 2 reads nothing, so its rest runs it.
        with pytest.raises(Stop):
            await poller.run(after_pull, forced=forced)
        assert batches == [frozenset({REPOSITORY_WIDE})]
        assert queue.counters.absorbed == 0
        assert details_runs == 1  # only cycle 1 ran its detail pass


def test_six_starts_and_thirty_requests_per_rolling_minute() -> None:
    clock = Clock()
    queue = WakeQueue(now=clock, window=0.0)
    for n in range(MAX_STARTS):
        queue.offer(f"s{n}", [WakeTarget(PULL, str(n + 1))])
        assert queue.take() is not None
        queue.record_start()
        clock.t += 1
    queue.offer("late", [WakeTarget(PULL, "77")])
    assert queue.take() is None
    assert queue.next_time() == pytest.approx(1000.0 + 60)
    clock.t = 1060.0
    assert queue.take() == frozenset({WakeTarget(PULL, "77")})
    assert queue.counters.forced_polls_started == MAX_STARTS

    requests = WakeQueue(now=clock)
    assert all(requests.admit_request() for _ in range(MAX_REQUESTS))
    assert not requests.admit_request()
    requests.offer("r", [WakeTarget(PULL, "1")])
    clock.t += 1
    assert requests.take() is None  # no request left this minute
    clock.t += 60
    assert requests.admit_request()


def test_the_allowance_stops_at_the_deadline_the_floor_and_the_cap() -> None:
    clock = Clock()
    queue = WakeQueue(now=clock)
    budget = RateBudget(FixedClock(), RateFloor(count=100))
    allowance = ForcedAllowance(queue, budget, deadline=clock.t + 10)
    allowance.admit()
    budget.remaining, budget.reset = 50, FixedClock().now() + timedelta(hours=1)
    with pytest.raises(ForcedReadStopped, match="floor"):
        allowance.admit()
    budget.remaining = 5000
    for _ in range(MAX_REQUESTS - 1):
        allowance.admit()
    with pytest.raises(ForcedReadStopped, match="cap"):
        allowance.admit()
    clock.t += 10
    with pytest.raises(ForcedReadStopped, match="due"):
        allowance.admit()


# --- targets --------------------------------------------------------------------------------

HEAD = "a" * 40


@pytest.mark.parametrize(
    ("event", "fields", "default", "expected"),
    [
        ("pull_request", {"pull_request": {"number": 7}}, "trunk", [WakeTarget(PULL, "7")]),
        ("pull_request", {"pull_request": {"number": "7"}}, "trunk", [REPOSITORY_WIDE]),
        ("pull_request_review", {"pull_request": {"number": 7}}, None, [WakeTarget(REVIEWS, "7")]),
        ("pull_request_review_comment", {"pull_request": {}}, None, [REPOSITORY_WIDE]),
        (
            "pull_request_review_thread",
            {"pull_request": {"number": 7}},
            None,
            [WakeTarget(REVIEWS, "7")],
        ),
        ("check_run", {"check_run": {"head_sha": HEAD}}, None, [WakeTarget(CHECKS, HEAD)]),
        ("check_suite", {"check_suite": {"head_sha": HEAD}}, None, [WakeTarget(CHECKS, HEAD)]),
        ("check_suite", {"check_suite": {"head_sha": "short"}}, None, [REPOSITORY_WIDE]),
        ("status", {"sha": HEAD}, None, [WakeTarget(STATUS, HEAD)]),
        (
            "workflow_run",
            {"workflow_run": {"head_sha": HEAD, "head_branch": "trunk"}},
            "trunk",
            [WakeTarget(MAIN), WakeTarget(CHECKS, HEAD)],
        ),
        (
            "workflow_run",
            {"workflow_run": {"head_sha": HEAD, "head_branch": "feature"}},
            "trunk",
            [WakeTarget(CHECKS, HEAD)],
        ),
        ("push", {"ref": "refs/heads/trunk"}, "trunk", [WakeTarget(MAIN)]),
        ("push", {"ref": "refs/heads/feature"}, "trunk", []),
        ("push", {"ref": "refs/tags/v1"}, "trunk", []),
        ("push", {"ref": "refs/heads/feature"}, None, [WakeTarget(MAIN)]),
        ("push", {"ref": "refs/heads/feature"}, "main", [WakeTarget(MAIN)]),  # default moved
        ("issues", {"issue": {"number": 3}}, None, [WakeTarget(ISSUES)]),
        ("issue_comment", {"issue": {"number": 3}}, None, [WakeTarget(ISSUES)]),
        ("issue_comment", {"issue": {"pull_request": {}}}, None, [REPOSITORY_WIDE]),
        ("label", {"label": {"name": "x"}}, None, [REPOSITORY_WIDE]),
        ("deployment", {"deployment": {"id": 9}}, None, [WakeTarget(DEPLOYMENT, "9")]),
        ("deployment_status", {"deployment": {"id": 9}}, None, [WakeTarget(DEPLOYMENT, "9")]),
        ("deployment_status", {"deployment": {"id": -1}}, None, [REPOSITORY_WIDE]),
    ],
)
def test_each_event_maps_to_its_narrowest_read(
    event: str, fields: dict[str, Any], default: str | None, expected: list[WakeTarget]
) -> None:
    body = {"repository": {"full_name": "fixture/repo", "default_branch": "trunk"}, **fields}
    assert list(classify(event, body, default)) == expected


# --- forced reads through the ordinary fetchers and writer ----------------------------------


class Allow:
    """An admission that lets ``n`` requests through, then stops forced work."""

    def __init__(self, n: int) -> None:
        self.n = n

    def admit(self) -> None:
        if self.n <= 0:
            raise ForcedReadStopped("test stop")
        self.n -= 1


async def test_a_pull_hint_reads_github_not_the_delivery_and_leaves_the_list_cursor(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        cursor = await r.ledger.fetch_cursor(REPO, PULL_REQUESTS)
        _, github, *_ = await r.ledger.snapshot_summary("orchestrator")
        assert github is not None
        assert github.last_webhook_poll_at is None
        r.provider.fixture.step = 2  # GitHub now has a new head; no delivery says so
        assert await r.details.forced_poll(r.client, {WakeTarget(PULL, "4")})
        pull = await r.ledger.pull_request(REPO, 4)
        assert pull is not None
        assert pull.head_sha == SECOND
        assert await r.ledger.fetch_cursor(REPO, PULL_REQUESTS) == cursor
        checks = await r.ledger.github_resource(REPO, CHECKS_RESOURCE, SECOND)
        statuses = await r.ledger.github_resource(REPO, COMMIT_STATUSES, SECOND)
        assert checks is not None
        assert checks.complete
        # The commit statuses stay bound to the check generation they were read with.
        assert statuses is not None
        assert statuses.attributes["checks_generation"] == checks.generation
        threads = await r.ledger.github_resource(REPO, THREADS, "4")
        assert threads is not None
        assert threads.attributes["head_sha"] == SECOND

        _, github, *_ = await r.ledger.snapshot_summary("orchestrator")
        assert github is not None
        assert github.last_webhook_poll_at is not None
        rendered = render_snapshot("fixture", 0, [], {}, 2000, github=github)
        assert rendered["github"]["last_webhook_poll_at"] == github.last_webhook_poll_at

        # The scheduled poll observes the same PR: one fact, not two.
        r.clock.advance(1)
        await r.poller.poll(r.client)
        events = await r.ledger.events_after(0, 1000)
        moves = [e for e in events if e.kind == "github.pr_head_changed"]
        assert len(moves) == 1


async def test_a_stopped_forced_read_writes_nothing_for_the_resource_it_was_reading(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        cursor = await r.ledger.fetch_cursor(REPO, PULL_REQUESTS)
        r.provider.fixture.step = 2
        with r.budget.admitting(Allow(1)):  # the PR read, then nothing
            assert await r.details.forced_poll(r.client, {WakeTarget(PULL, "4")})
        pull = await r.ledger.pull_request(REPO, 4)
        assert pull is not None
        assert pull.head_sha == SECOND
        assert await r.ledger.github_resource(REPO, CHECKS_RESOURCE, SECOND) is None
        assert await r.ledger.github_resource(REPO, COMMIT_STATUSES, SECOND) is None
        threads = await r.ledger.github_resource(REPO, THREADS, "4")
        assert threads is not None
        assert threads.attributes["head_sha"] == FIRST  # untouched, not marked incomplete
        assert threads.complete
        assert await r.ledger.fetch_cursor(REPO, PULL_REQUESTS) == cursor
        # The next scheduled poll recovers it.
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        assert await r.ledger.github_resource(REPO, CHECKS_RESOURCE, SECOND) is not None


async def test_a_main_hint_reads_the_default_branch_and_its_head_checks(tmp_path: Path) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        cursor = await r.ledger.fetch_cursor(REPO, PULL_REQUESTS)
        r.provider.fixture.step = 1  # main's run was rerun
        before = len(r.provider.paths)
        assert await r.details.forced_poll(r.client, {WakeTarget(MAIN)})
        asked = r.provider.paths[before:]
        assert {"", "/branches/trunk", "/actions/runs", f"/commits/{MAIN_SHA}/check-runs"} <= set(
            asked
        )
        assert "/pulls" not in asked
        assert "/issues" not in asked
        main = await r.ledger.github_resource(REPO, MAIN_RESOURCE)
        assert main is not None
        assert main.records[0].fields["attempt"] == 2
        assert await r.ledger.fetch_cursor(REPO, PULL_REQUESTS) == cursor


async def test_an_issues_hint_runs_the_issue_step_with_comments_and_the_tree(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        assert await r.ledger.github_resource(REPO, COMMENTS, "99") is None
        r.provider.fixture.step = 1  # a new comment on issue 9
        before = len(r.provider.paths)
        assert await r.details.forced_poll(r.client, {WakeTarget(ISSUES)})
        asked = r.provider.paths[before:]
        assert "/issues" in asked
        assert "/issues/comments" in asked
        assert "" not in asked  # no default-branch read
        comment = await r.ledger.github_resource(REPO, COMMENTS, "99")
        assert comment is not None
        tree = await r.ledger.github_resource(REPO, ISSUE_TREE)
        assert tree is not None
        assert tree.complete


@pytest.mark.parametrize("kind", [CHECKS, STATUS])
async def test_a_known_head_hint_reads_its_checks_with_their_statuses(
    tmp_path: Path, kind: str
) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        r.provider.fixture.step = 1  # the head's check was rerun
        before = len(r.provider.paths)
        assert await r.details.forced_poll(r.client, {WakeTarget(kind, FIRST)})
        asked = r.provider.paths[before:]
        assert f"/commits/{FIRST}/check-runs" in asked
        assert f"/commits/{FIRST}/statuses" in asked
        assert "/pulls" not in asked
        assert "" not in asked
        checks = await r.ledger.github_resource(REPO, CHECKS_RESOURCE, FIRST)
        statuses = await r.ledger.github_resource(REPO, COMMIT_STATUSES, FIRST)
        assert checks is not None
        assert statuses is not None
        assert {row.fields["id"] for row in checks.records} >= {15, 16}
        assert statuses.attributes["checks_generation"] == checks.generation


async def test_a_deployment_hint_reads_the_deployment_from_github_then_its_statuses(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path, 4000) as r:
        served = r.provider.fixture.handle
        deployment = {"id": 31, "sha": MAIN_SHA, "ref": "trunk", "environment": "production"}
        status = {"id": 5, "state": "success", "environment": "production"}

        def handle(request: httpx.Request) -> httpx.Response:
            path = request.url.path.removeprefix(f"/repos/{REPO}")
            if path == "/deployments/31":
                return httpx.Response(200, json=deployment)
            if path == "/deployments/31/statuses":
                return httpx.Response(200, json=[status])
            return served(request)

        r.provider.fixture.handle = handle  # pyright: ignore[reportAttributeAccessIssue]
        await r.poller.poll(r.client)
        assert await r.details.forced_poll(r.client, {WakeTarget(DEPLOYMENT, "31")})
        events = await r.ledger.events_after(0, 1000)
        assert [e.upstream_id for e in events if e.kind == DEPLOY_STATUS] == [f"github:{REPO}:31:5"]
        assert "/deployments" not in r.provider.paths  # the sweep was not run


async def test_a_stop_inside_the_pull_details_records_only_an_incomplete_attempt(
    tmp_path: Path,
) -> None:
    # Learn how many requests come before the detail reads (threads are the first GraphQL read).
    async with rig(tmp_path / "probe", 4000) as probe:
        await probe.poller.poll(probe.client)
        await probe.details.poll(probe.client)
        probe.provider.fixture.step = 2
        before = len(probe.provider.paths)
        await probe.details.forced_poll(probe.client, {WakeTarget(PULL, "4")})
        reads = probe.provider.paths[before:]
        allowed = reads.index("/graphql")
    async with rig(tmp_path / "stop", 4000) as r:
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        r.provider.fixture.step = 2
        with r.budget.admitting(Allow(allowed)):
            assert await r.details.forced_poll(r.client, {WakeTarget(PULL, "4")})
        assert await r.ledger.github_resource(REPO, CHECKS_RESOURCE, SECOND) is not None
        threads = await r.ledger.github_resource(REPO, THREADS, "4")
        assert threads is not None
        assert threads.attributes["head_sha"] == FIRST  # the stopped read wrote nothing
        assert threads.complete
        attempt = await r.ledger.fetch_cursor(REPO, f"{PULL_DETAIL_ATTEMPT_PREFIX}4")
        assert attempt is not None
        assert attempt.watermark == ""  # incomplete: the scheduled poll reads it again


async def test_under_twice_the_floor_hints_skip_optional_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, FLOOR + 500) as r:  # above the floor, under twice it
        await r.poller.poll(r.client)
        assert not r.budget.optional_ok()
        assert not r.budget.holding()
        before = len(r.provider.paths)
        assert await r.details.forced_poll(r.client, {WakeTarget(DEPLOYMENT, "31")})
        assert "/deployments/31" not in r.provider.paths[before:]

        kodus: list[int] = []

        async def nothing(*_: Any, **__: Any) -> None:
            return None

        async def record(_client: Any, _token: str, pulls: tuple[Any, ...]) -> None:
            kodus.extend(pull.number for pull in pulls)

        policy = replace(r.ledger.merge_gate_policy, kodus_review=object())  # pyright: ignore[reportArgumentType]
        monkeypatch.setattr(r.ledger, "_merge_gate_policy", policy)
        monkeypatch.setattr(r.details, "_read_head_checks", nothing)
        monkeypatch.setattr(r.details, "_poll_pull_details", nothing)
        monkeypatch.setattr(r.details, "_poll_kodus_reviews", record)
        await r.details.forced_poll(r.client, {WakeTarget(PULL, "4")})
        assert kodus == []  # no open merge verdict: Kodus waits for the scheduled pass
        await open_verdict(r)
        await r.details.forced_poll(r.client, {WakeTarget(PULL, "4")})
        assert kodus == [4]


async def test_a_stop_while_confirming_a_head_merge_commits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        r.provider.fixture.step = 2

        async def moved(*_: Any, **__: Any) -> tuple[HeadMove, ...]:
            return (HeadMove(4, FIRST, SECOND),)

        async def stopped(_before: str, _after: str) -> bool:
            raise ForcedReadStopped("test stop")

        monkeypatch.setattr(ledger_module, "moved_checklist_heads", moved)
        r.ledger.read_head_merge = stopped
        assert await r.details.forced_poll(r.client, {WakeTarget(PULL, "4")})
        pull = await r.ledger.pull_request(REPO, 4)
        assert pull is not None
        assert pull.head_sha == FIRST  # the read stopped before the commit
        assert await r.ledger.github_resource(REPO, CHECKS_RESOURCE, SECOND) is None


async def test_a_cooldown_recorded_mid_batch_stops_the_rest_of_it(tmp_path: Path) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        r.provider.fixture.step = 2
        served = r.provider.fixture.handle

        def handle(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/pulls/4"):
                # Another path (an on-demand read) hits a rate limit meanwhile.
                r.budget.note_cooldown(r.clock.now() + timedelta(seconds=60))
            return served(request)

        r.provider.fixture.handle = handle  # pyright: ignore[reportAttributeAccessIssue]
        queue = WakeQueue(now=Clock())
        allowance = ForcedAllowance(queue, r.budget, deadline=queue.now() + 60)
        before = len(r.provider.paths)
        with r.budget.admitting(allowance):
            assert await r.details.forced_poll(r.client, {WakeTarget(PULL, "4")})
        assert r.provider.paths[before:] == ["/pulls/4"]
        with pytest.raises(ForcedReadStopped, match="cooldown"):
            allowance.admit()
        r.clock.advance(61)
        allowance.admit()


async def test_both_cooldown_writers_note_the_cooldown_on_the_shared_budget(
    tmp_path: Path,
) -> None:
    limited = GitHubRateLimited(httpx.Headers({"Retry-After": "30"}))
    async with rig(tmp_path / "details", 4000) as r:
        assert not r.budget.cooling()
        await r.details.record_rate_limit(limited)
        assert r.budget.cooling()
    async with rig(tmp_path / "list", 4000) as r:
        await r.poller._fail(limited, None)  # pyright: ignore[reportPrivateUsage]
        assert r.budget.cooling()


@pytest.mark.parametrize(
    ("targets", "head"),
    [
        ({WakeTarget(PULL, "4"), WakeTarget(CHECKS, SECOND)}, SECOND),
        ({WakeTarget(MAIN), WakeTarget(CHECKS, MAIN_SHA)}, MAIN_SHA),  # a main workflow_run
    ],
    ids=["pull-and-its-head", "main-and-its-head"],
)
async def test_one_batch_reads_each_head_once(
    tmp_path: Path, targets: set[WakeTarget], head: str
) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        r.provider.fixture.step = 2
        before = len(r.provider.paths)
        assert await r.details.forced_poll(r.client, targets)
        assert r.provider.paths[before:].count(f"/commits/{head}/check-runs") == 1


async def test_a_cooling_down_project_starts_no_forced_poll(tmp_path: Path) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        until = (r.clock.now() + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        await r.ledger.run(
            "system", lambda uow: uow.save_fetch_retry(REPO, DETAILS, FetchRetry(until, 60))
        )
        asked = len(r.provider.paths)
        started: list[bool] = []
        assert not await r.details.forced_poll(
            r.client, {WakeTarget(PULL, "4")}, on_start=lambda: started.append(True)
        )
        assert (len(r.provider.paths), started) == (asked, [])
        _, github, *_ = await r.ledger.snapshot_summary("orchestrator")
        assert github is not None
        assert github.last_webhook_poll_at is None


async def test_an_unknown_head_falls_back_to_the_repository_cycle_without_a_walk(
    tmp_path: Path,
) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        await r.details.poll(r.client)
        cursor = await r.ledger.fetch_cursor(REPO, PULL_REQUESTS)
        assert cursor is not None
        before = len(r.provider.paths)
        await r.details.forced_poll(
            r.client,
            {WakeTarget(CHECKS, "9" * 40)},
            list_poll=r.poller._forced_list_poll,  # pyright: ignore[reportPrivateUsage]
        )
        asked = r.provider.paths[before:]
        assert "/pulls" in asked  # the incremental list poll
        assert "" in asked  # the detail cycle's default-branch read
        assert f"/commits/{'9' * 40}/check-runs" not in asked
        after = await r.ledger.fetch_cursor(REPO, PULL_REQUESTS)
        assert after is not None
        assert after.generation == cursor.generation  # no walk brought forward


async def test_forced_requests_are_counted_as_webhook_spend(tmp_path: Path) -> None:
    async with rig(tmp_path, 4000) as r:
        await r.poller.poll(r.client)
        r.budget.take_spend()
        with r.budget.calling("webhook"):
            await r.details.forced_poll(r.client, {WakeTarget(REVIEWS, "4")})
        spent = r.budget.take_spend()
        assert set(spent) == {"webhook"}
        assert spent["webhook"] > 0


# --- the poller loop ------------------------------------------------------------------------


class Stop(Exception):
    pass


async def test_the_poller_runs_hints_before_its_fixed_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, 4000) as r:
        clock = Clock()
        queue = WakeQueue(now=clock, window=1.0)
        poller = GitHubPoller(
            r.ledger,
            r.clock,
            REPO,
            LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
            PullRequestFetcher("https://api.github.com", REPO, r.budget),
            300,
            r.budget,
            queue,
        )
        cycles = 0
        real_poll = poller.poll

        async def poll(client: httpx.AsyncClient) -> bool:
            nonlocal cycles
            cycles += 1
            if cycles > 1:
                raise Stop
            return await real_poll(client)

        waits: list[float] = []

        async def wait(event: asyncio.Event, seconds: float) -> None:
            waits.append(seconds)
            if len(waits) == 1:  # a delivery arrives while the poller rests
                queue.offer(DELIVERY, [WakeTarget(PULL, "4")])
            if not event.is_set():
                clock.t += seconds

        batches: list[tuple[frozenset[WakeTarget], float]] = []

        async def forced(
            client: httpx.AsyncClient,
            targets: Collection[WakeTarget],
            *,
            list_poll: Any = None,
            on_start: Callable[[], None] | None = None,
        ) -> bool:
            assert on_start is not None
            on_start()
            batches.append((frozenset(targets), clock.t))
            return True

        async def sleep(_: float) -> None:
            raise AssertionError("a poller with a queue rests in _wait")

        @asynccontextmanager
        async def client(*_: Any, **__: Any) -> AsyncGenerator[httpx.AsyncClient]:
            yield r.client

        monkeypatch.setattr(github_module, "_wait", wait)
        monkeypatch.setattr(github_module, "_sleep", sleep)
        monkeypatch.setattr(github_module, "repository_client", client)
        monkeypatch.setattr(poller, "poll", poll)
        start = clock.t
        with pytest.raises(Stop):
            await poller.run(r.details.poll, forced=forced)
        assert batches == [(frozenset({WakeTarget(PULL, "4")}), pytest.approx(start + 1.0))]
        assert queue.counters.forced_polls_started == 1
        # The rest still ends at the deadline fixed before the forced work.
        assert clock.t == pytest.approx(start + 300)
        assert queue.default_branch == "trunk"


async def test_forced_work_waits_for_the_first_full_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with rig(tmp_path, 4000) as r:
        clock = Clock()
        queue = WakeQueue(now=clock, window=0.0)
        poller = GitHubPoller(
            r.ledger,
            r.clock,
            REPO,
            LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None),
            PullRequestFetcher("https://api.github.com", REPO, r.budget),
            60,
            r.budget,
            queue,
        )
        queue.offer(DELIVERY, [WakeTarget(PULL, "4")])
        called: list[object] = []

        async def forced(*args: Any, **kwargs: Any) -> bool:
            called.append(args)
            return True

        async def wait(event: asyncio.Event, seconds: float) -> None:
            clock.t += seconds

        monkeypatch.setattr(github_module, "_wait", wait)
        await poller._rest(r.client, 5, forced)  # pyright: ignore[reportPrivateUsage]
        assert called == []
        assert queue.pending == 1  # kept for after the walk; the interval poll covers it anyway


# --- keys and config ------------------------------------------------------------------------


async def test_keys_resolve_from_file_reference_or_environment_and_retry(tmp_path: Path) -> None:
    secret_file = tmp_path / "secret"
    secret_file.write_text(" from-file \n", encoding="utf-8")

    class Resolver:
        def __init__(self) -> None:
            self.calls = 0

        async def resolve(self, reference: str) -> str:
            self.calls += 1
            if self.calls == 1:
                raise SecretResolutionError("locked")
            return "from-ref"

    resolver = Resolver()
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    keys = WebhookKeys(
        {
            "f": WebhookKeySource(file=secret_file),
            "r": WebhookKeySource(reference="op://v/i/f", resolver=resolver),
            "e": WebhookKeySource(env="E"),
        },
        {"E": "from-env"},
        sleep=sleep,
    )
    for name in ("f", "r", "e"):
        await keys.resolve(name)
    assert dict(keys.resolved()) == {"f": b"from-file", "r": b"from-ref", "e": b"from-env"}
    assert sleeps == [30.0]


async def test_an_empty_key_never_resolves(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.write_text("  \n", encoding="utf-8")
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 5:
            raise Stop

    keys = WebhookKeys({"p": WebhookKeySource(file=empty)}, {}, sleep=sleep)
    with pytest.raises(Stop):
        await keys.resolve("p")
    assert keys.resolved() == {}
    assert sleeps == [30.0, 60.0, 120.0, 240.0, 300.0]


def config_file(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "plotroom.toml"
    path.write_text(body, encoding="utf-8")
    return path


def test_config_takes_one_signing_source_per_project(tmp_path: Path) -> None:
    base = '[projects.demo.github]\nrepository = "fixture/repo"\n'
    config = load_config(config_file(tmp_path, base), {})
    assert config.github["demo"].webhook_secret_file is None
    assert config.github["demo"].webhook_secret_ref is None
    with_file = load_config(config_file(tmp_path, base + 'webhook_secret_file = "s"\n'), {})
    assert with_file.github["demo"].webhook_secret_file == tmp_path.resolve() / "s"
    with_ref = load_config(config_file(tmp_path, base + 'webhook_secret_ref = "op://v/i/f"\n'), {})
    assert with_ref.github["demo"].webhook_secret_ref == "op://v/i/f"
    name = "PLOTROOM_DEMO_GITHUB_WEBHOOK_SECRET"
    assert load_config(config_file(tmp_path, base), {name: "x"}).github["demo"]
    with pytest.raises(ConfigError, match="cannot be combined"):
        load_config(
            config_file(
                tmp_path, base + 'webhook_secret_file = "s"\nwebhook_secret_ref = "op://v/i/f"\n'
            ),
            {},
        )
    with pytest.raises(ConfigError, match="use one source"):
        load_config(config_file(tmp_path, base + 'webhook_secret_file = "s"\n'), {name: "x"})
    with pytest.raises(ConfigError, match="secret-manager reference"):
        load_config(config_file(tmp_path, base + 'webhook_secret_ref = "plain"\n'), {})


def test_project_ids_sharing_a_webhook_environment_name_are_refused_only_when_it_is_set(
    tmp_path: Path,
) -> None:
    body = (
        '[projects.a-b.github]\nrepository = "fixture/one"\ntoken_ref = "op://v/i/one"\n'
        '[projects.a_b.github]\nrepository = "fixture/two"\ntoken_ref = "op://v/i/two"\n'
    )
    path = config_file(tmp_path, body)
    assert set(load_config(path, {}).github) == {"a-b", "a_b"}
    with pytest.raises(ConfigError, match="must be unique"):
        load_config(path, {"PLOTROOM_A_B_GITHUB_WEBHOOK_SECRET": "x"})


# --- the daemon -----------------------------------------------------------------------------


def daemon_config(tmp_path: Path, github: FixtureGitHub, extra: str = "") -> Path:
    config = write_config(tmp_path)
    config.write_text(
        config.read_text()
        + f'\n[projects.demo.github]\nrepository = "{FIXTURE_REPO}"\n'
        + f'api_url = "{github.url}"\npoll_seconds = 3600\n{extra}',
        encoding="utf-8",
    )
    return config


def signed_config(tmp_path: Path, github: FixtureGitHub) -> Path:
    secret_file = tmp_path / "webhook-secret"
    secret_file.write_text(SECRET.decode() + "\n", encoding="utf-8")
    return daemon_config(tmp_path, github, f'webhook_secret_file = "{secret_file}"\n')


def label_delivery(secret: bytes, delivery: str) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(
        {
            "action": "created",
            "label": {"name": "x"},
            "repository": {"full_name": "Fixture/Read-Only"},
        }
    ).encode()
    headers = {
        "X-Hub-Signature-256": sign(body, secret).decode(),
        "X-GitHub-Event": "label",
        "X-GitHub-Delivery": delivery,
        "Content-Type": "application/json",
    }
    return body, headers


async def until_committed(ledger: Any, check: Callable[[], Awaitable[bool]]) -> None:
    """Wait, commit by commit, until ``check`` holds; ``hang_guard`` is only the backstop."""
    async with hang_guard():
        while True:
            committed = ledger.commit_signal
            if await check():
                return
            await committed.wait()


async def head_is(ledger: Any, sha: str | None) -> bool:
    pull = await ledger.pull_request(FIXTURE_REPO, 12)
    return pull is not None if sha is None else pull is not None and pull.head_sha == sha


async def last_webhook_poll(ledger: Any) -> str | None:
    _, github, *_ = await ledger.snapshot_summary("orchestrator")
    assert github is not None
    return github.last_webhook_poll_at


@pytest.fixture
def daemon_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLOTROOM_DEMO_GITHUB_TOKEN", TOKEN)
    monkeypatch.delenv("PLOTROOM_DEMO_GITHUB_WEBHOOK_SECRET", raising=False)


@pytest.mark.usefixtures("daemon_env")
async def test_the_daemon_polls_on_a_signed_delivery_before_the_interval(
    tmp_path: Path,
    github_fixture: FixtureGitHub,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    daemon = Daemon(load_config(signed_config(tmp_path, github_fixture), {}))
    task, port = await start_daemon(daemon)
    moved = "b" * 40
    try:
        ledger = daemon.ledgers["demo"]
        queue = daemon._wake_queues["demo"]  # pyright: ignore[reportPrivateUsage]
        await until_committed(ledger, lambda: head_is(ledger, None))
        github_fixture.rows = [pull(seconds=30, head=moved)]
        url = f"http://127.0.0.1:{port}{WEBHOOK_PATH}"
        async with httpx.AsyncClient(trust_env=False) as http:
            body, headers = label_delivery(OTHER, DELIVERY)
            forged = await http.post(url, content=body, headers=headers)
            assert (forged.status_code, forged.content) == (401, b"")
            # The receiver answered after deciding: a forged delivery left nothing to start.
            assert queue.counters.rejected == 1
            assert queue.pending == 0
            assert queue.counters.forced_polls_started == 0
            assert await last_webhook_poll(ledger) is None
            body, headers = label_delivery(SECRET, DELIVERY)
            accepted = await http.post(url, content=body, headers=headers)
            assert (accepted.status_code, accepted.content) == (202, b"")
        await until_committed(ledger, lambda: head_is(ledger, moved))
        assert await last_webhook_poll(ledger) is not None
    finally:
        await stop_daemon(daemon, task)
    assert SECRET.decode() not in caplog.text


@pytest.mark.usefixtures("daemon_env")
async def test_the_daemon_without_a_signing_secret_answers_404_and_still_polls(
    tmp_path: Path,
    github_fixture: FixtureGitHub,  # noqa: F811
) -> None:
    daemon = Daemon(load_config(daemon_config(tmp_path, github_fixture), {}))
    task, port = await start_daemon(daemon)
    try:
        ledger = daemon.ledgers["demo"]
        await until_committed(ledger, lambda: head_is(ledger, None))
        body, headers = label_delivery(SECRET, DELIVERY)
        async with httpx.AsyncClient(trust_env=False) as http:
            answer = await http.post(
                f"http://127.0.0.1:{port}{WEBHOOK_PATH}", content=body, headers=headers
            )
        assert (answer.status_code, answer.content) == (404, b"")
    finally:
        await stop_daemon(daemon, task)


@pytest.mark.usefixtures("daemon_env")
async def test_a_restart_with_a_hint_pending_recovers_through_the_startup_poll(
    tmp_path: Path,
    github_fixture: FixtureGitHub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A window that never closes in this test: the hint is still pending at the stop.
    def slow_queue(counters: WakeCounters) -> WakeQueue:
        return WakeQueue(counters, window=HANG_GUARD * 10)

    monkeypatch.setattr(serve_module, "WakeQueue", slow_queue)
    config = load_config(signed_config(tmp_path, github_fixture), {})
    daemon = Daemon(config)
    task, port = await start_daemon(daemon)
    try:
        ledger = daemon.ledgers["demo"]
        await until_committed(ledger, lambda: head_is(ledger, FIXTURE_HEAD))
        body, headers = label_delivery(SECRET, DELIVERY)
        async with httpx.AsyncClient(trust_env=False) as http:
            accepted = await http.post(
                f"http://127.0.0.1:{port}{WEBHOOK_PATH}", content=body, headers=headers
            )
        assert accepted.status_code == 202
        queue = daemon._wake_queues["demo"]  # pyright: ignore[reportPrivateUsage]
        assert queue.pending == 1
        assert queue.counters.forced_polls_started == 0
    finally:
        await stop_daemon(daemon, task)  # the pending hint is lost with the process

    moved = "c" * 40
    github_fixture.rows = [pull(seconds=40, head=moved)]
    restarted = Daemon(config)
    task, _ = await start_daemon(restarted)
    try:
        ledger = restarted.ledgers["demo"]
        await until_committed(ledger, lambda: head_is(ledger, moved))
        assert await last_webhook_poll(ledger) is None  # the startup poll, not a hint
    finally:
        await stop_daemon(restarted, task)


@pytest.mark.usefixtures("daemon_env")
async def test_a_blocked_forced_read_does_not_hold_up_the_next_delivery(
    tmp_path: Path,
    github_fixture: FixtureGitHub,  # noqa: F811
) -> None:
    daemon = Daemon(load_config(signed_config(tmp_path, github_fixture), {}))
    task, port = await start_daemon(daemon)
    release = threading.Event()
    try:
        ledger = daemon.ledgers["demo"]
        queue = daemon._wake_queues["demo"]  # pyright: ignore[reportPrivateUsage]
        await until_committed(ledger, lambda: head_is(ledger, FIXTURE_HEAD))
        # From now on the list has a second page, and GitHub holds its read until released.
        github_fixture.page_two = [pull(seconds=5, number=13)]
        github_fixture.release_page_two = release
        url = f"http://127.0.0.1:{port}{WEBHOOK_PATH}"
        async with httpx.AsyncClient(trust_env=False) as http, hang_guard():
            body, headers = label_delivery(SECRET, DELIVERY)
            assert (await http.post(url, content=body, headers=headers)).status_code == 202
            assert await asyncio.to_thread(github_fixture.page_two_entered.wait, HANG_GUARD)
            # The forced poll is blocked on GitHub; a new delivery is still answered at once.
            body, headers = label_delivery(SECRET, DELIVERY[:-1] + "1")
            answer = await http.post(url, content=body, headers=headers)
            assert (answer.status_code, answer.content) == (202, b"")
            assert not release.is_set()
            assert queue.pending == 1  # a follow-up behind the running poll
            assert queue.counters.forced_polls_started == 1
        release.set()

        async def follow_up_ran() -> bool:
            return queue.counters.forced_polls_started == 2

        await until_committed(ledger, follow_up_ran)  # its list poll commits after it starts
        assert await ledger.pull_request(FIXTURE_REPO, 13) is not None
        assert queue.pending == 0
    finally:
        release.set()
        await stop_daemon(daemon, task)
