"""Local deployment observations and same-lane reports."""

import logging
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import start_plotroom, tool_json, write_config
from fakes import FixedClock
from plotroom.adapters.github import LocalGitHubCredential
from plotroom.adapters.github.deployments import DEPLOYMENTS, poll_deployments
from plotroom.adapters.github.details import GitHubDetailPoller
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.app.tokens import TokenRegistry
from plotroom.core.catalog import build_catalog
from plotroom.core.events import format_time
from plotroom.core.github import DETAILS
from plotroom.core.github_projection import MAIN
from plotroom.core.ledger import Ledger
from plotroom.core.reports import DEPLOY_STATUS
from test_lanes import lane_client

REPO = "fixture/repo"
API = "https://api.github.com"
SHA = "a" * 40


class DeploymentFixture:
    def __init__(self) -> None:
        self.status_failure = 503
        self.deployment_requests: list[tuple[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.headers["authorization"] == "Bearer fixture"
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path.startswith("/deployments"):
            page = request.url.params["page"]
            self.deployment_requests.append((path, page))
            if path == "/deployments":
                refs = {
                    "1": [(1, "refs/heads/release/deploy"), (2, "")],
                    "2": [(3, "refs/heads/shared"), (4, "refs/tags/release")],
                    "3": [(5, SHA)],
                }
                deployments = [
                    {"id": identifier, "sha": SHA, "environment": "Preview", "ref": ref}
                    for identifier, ref in refs[page]
                ]
                return self.page_response(path, deployments, int(page), 3)
            if path == "/deployments/1/statuses":
                if self.status_failure:
                    return httpx.Response(self.status_failure, headers={"Retry-After": "5"})
                return self.page_response(
                    path,
                    [{"id": int(page), "state": "success", "environment": "Staging Preview"}],
                    int(page),
                    3,
                )
            assert path in {
                "/deployments/2/statuses",
                "/deployments/3/statuses",
                "/deployments/4/statuses",
                "/deployments/5/statuses",
            }
            return httpx.Response(200, json=[{"id": 1, "state": "in_progress"}])
        if path == "":
            return httpx.Response(200, json={"default_branch": "main"})
        if path == "/branches/main":
            return httpx.Response(200, json={"commit": {"sha": SHA}})
        if path == "/actions/runs":
            return httpx.Response(200, json={"workflow_runs": []})
        if path == f"/commits/{SHA}/check-runs":
            return httpx.Response(200, json={"total_count": 0, "check_runs": []})
        assert path in {"/issues", "/issues/comments"}, path
        return httpx.Response(200, json=[])

    @staticmethod
    def page_response(
        path: str, records: list[dict[str, Any]], page: int, last: int
    ) -> httpx.Response:
        headers = (
            {"Link": f'<{API}/repos/{REPO}{path}?page={page + 1}>; rel="next"'}
            if page < last
            else {}
        )
        return httpx.Response(200, json=records, headers=headers)


@pytest.fixture
async def deploy_store(tmp_path: Path) -> AsyncGenerator[SqliteStore]:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    try:
        yield store
    finally:
        await store.close()


async def test_paginated_get_only_deployments_isolate_failures_and_deduplicate(
    deploy_store: SqliteStore,
) -> None:
    fixture = DeploymentFixture()
    clock = FixedClock()
    store = deploy_store
    branches = {
        "owner": "release/deploy",
        "shared-one": "shared",
        "shared-two": "shared",
        "tag": "refs/tags/release",
        "commit": SHA,
    }
    catalog = build_catalog(frozenset(branches), github_repository=REPO)

    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture.handle)) as client:
        ledger = Ledger(store, catalog, clock, github_repository=REPO)
        api = GitHubReadClient(API, REPO)
        credential = LocalGitHubCredential("TOKEN", {"TOKEN": "fixture"}, None)
        poller = GitHubDetailPoller(ledger, clock, api, credential)
        ledger.start()
        try:
            for worker, branch in branches.items():
                await ledger.execute(
                    "orchestrator",
                    "lane_start",
                    worker,
                    {"lane": worker, "worker": worker, "branch": branch, "work_items": []},
                )
            await poller.poll(client)
            first = await ledger.github_resource(REPO, MAIN)
            assert first is not None
            assert first.complete
            (progress,) = [
                event for event in await ledger.events_after(0) if event.kind == DEPLOY_STATUS
            ]
            assert progress.fields["deployment_id"] == 2
            assert progress.fields["finished"] is False
            cursor = await ledger.fetch_cursor(REPO, DEPLOYMENTS)
            assert cursor is not None
            assert cursor.watermark == "2:0"

            fixture.status_failure = 429
            await poller.poll(client)
            assert await ledger.fetch_retry(REPO, DETAILS) is not None
            assert await ledger.fetch_cursor(REPO, DEPLOYMENTS) == cursor
            denied_at = len(fixture.deployment_requests)
            await poller.poll(client)
            assert len(fixture.deployment_requests) == denied_at

            clock.advance(5)
            fixture.status_failure = 0
            await poller.poll(client)
            assert await ledger.fetch_retry(REPO, DETAILS) is None
            cursor = await ledger.fetch_cursor(REPO, DEPLOYMENTS)
            assert cursor is not None
            assert cursor.watermark == "3:0"
            status_cursor = await ledger.fetch_cursor(REPO, "deployment_statuses/1")
            assert status_cursor is not None
            assert status_cursor.watermark == "3"
        finally:
            await ledger.stop()

        ledger = Ledger(store, catalog, clock, github_repository=REPO)
        poller = GitHubDetailPoller(ledger, clock, api, credential)
        ledger.start()
        try:
            await poller.poll(client)
            events = [
                event for event in await ledger.events_after(0) if event.kind == DEPLOY_STATUS
            ]
        finally:
            await ledger.stop()
    assert fixture.deployment_requests[-7:] == [
        ("/deployments", "1"),
        ("/deployments", "3"),
        ("/deployments/1/statuses", "1"),
        ("/deployments/1/statuses", "3"),
        ("/deployments/2/statuses", "1"),
        ("/deployments/3/statuses", "1"),
        ("/deployments/5/statuses", "1"),
    ]
    assert [(event.fields["deployment_id"], event.fields["status_id"]) for event in events] == [
        (2, 1),
        (1, 1),
        (1, 2),
        (3, 1),
        (4, 1),
        (1, 3),
        (5, 1),
    ]
    assert events[0].id == progress.id
    assert events[0].fields["environment"] == "Preview"
    assert events[1].fields == {
        "repository": REPO,
        "deployment_id": 1,
        "status_id": 1,
        "environment": "Staging Preview",
        "sha": SHA,
        "state": "success",
        "finished": True,
    }
    assert all(event.source == "deploy" for event in events)
    assert {event.fields["deployment_id"]: event.lane_id for event in events} == {
        1: "owner",
        2: None,
        3: None,
        4: None,
        5: None,
    }


async def test_deployment_history_sweep_keeps_latest_status_fresh(
    deploy_store: SqliteStore,
) -> None:
    last = 34
    requests: list[tuple[str, int]] = []
    newest_status = 0

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.headers["authorization"] == "Bearer fixture"
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        page = int(request.url.params["page"])
        requests.append((path, page))
        if path == "/deployments":
            ids = range(1001, 1013) if page == 1 else (page,)
            rows = [{"id": identifier, "sha": SHA, "environment": "Preview"} for identifier in ids]
            return DeploymentFixture.page_response(path, rows, page, last)
        assert path.startswith("/deployments/")
        assert path.endswith("/statuses")
        assert page == 1
        status = newest_status if path == "/deployments/1001/statuses" else 1
        return httpx.Response(200, json=[{"id": status, "state": "success"}])

    clock = FixedClock()
    api = GitHubReadClient(API, REPO)
    ledger = Ledger(deploy_store, build_catalog(github_repository=REPO), clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        ledger.start()
        try:
            for newest_status in range(1, last + 2):
                since = await ledger.head_seq()
                requests.clear()
                await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
                assert 1 <= len(requests) <= 12
                assert ("/deployments", 1) in requests
                assert ("/deployments/1001/statuses", 1) in requests
                newest = [
                    event.fields["status_id"]
                    for event in await ledger.events_after(since)
                    if event.kind == DEPLOY_STATUS and event.fields["deployment_id"] == 1001
                ]
                assert newest == [newest_status]
            assert ("/deployments", last) in requests
            assert (f"/deployments/{last}/statuses", 1) in requests
            assert any(
                event.kind == DEPLOY_STATUS and event.fields["deployment_id"] == last
                for event in await ledger.events_after(0)
            )
        finally:
            await ledger.stop()


async def test_every_trigger_fires_for_each_valid_status_on_a_mixed_page(
    deploy_store: SqliteStore, caplog: pytest.LogCaptureFixture
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path == "/deployments":
            return httpx.Response(200, json=[{"id": 1, "sha": SHA, "environment": "Preview"}])
        assert path == "/deployments/1/statuses"
        return httpx.Response(
            200,
            json=[
                None,
                {"id": 5, "state": "invalid-fixture-state"},
                {"id": 4, "state": "success"},
                "invalid-fixture-scalar",
                {"id": 3, "state": "pending", "environment": ["invalid-fixture-environment"]},
                {"id": 2, "state": "failure"},
            ],
        )

    clock = FixedClock()
    api = GitHubReadClient(API, REPO)
    ledger = Ledger(deploy_store, build_catalog(github_repository=REPO), clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ValueError, match="expected an object"):
            await api.page(client, "fixture", "/deployments/1/statuses", 1)
        ledger.start()
        try:
            trigger = await ledger.execute(
                "orchestrator",
                "trigger",
                "every",
                {
                    "mode": "every",
                    "predicate": {"deploy_finished": {"environment": "Preview", "sha": SHA}},
                    "action": {"notify_orchestrator": {"text": "Deployment finished"}},
                },
            )
            await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
            warnings = [
                record.message for record in caplog.records if record.name == "plotroom.github"
            ]
            assert warnings == [
                "GitHub deployment status row was invalid: expected an object (2 this poll)",
                "GitHub deployment status row was invalid: unsupported deployment state "
                "(1 this poll)",
                "GitHub deployment status row was invalid: expected a string (1 this poll)",
            ]
            await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
            events = await ledger.events_after(0)
        finally:
            await ledger.stop()

    assert [event.fields["status_id"] for event in events if event.kind == DEPLOY_STATUS] == [4, 2]
    assert [
        event.fields["trigger_id"] for event in events if event.kind == "core.trigger_fired"
    ] == [trigger.result["id"]] * 2


async def test_a_flood_of_invalid_rows_logs_each_kind_once_per_poll(
    deploy_store: SqliteStore, caplog: pytest.LogCaptureFixture
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path == "/deployments":
            return httpx.Response(
                200,
                json=[
                    {"id": 1, "sha": SHA, "environment": "Preview"},
                    {"id": 2, "sha": SHA, "environment": "Preview"},
                    {"sha": SHA, "environment": "Preview"},
                    {"id": 3, "sha": "not-a-sha", "environment": "Preview"},
                ],
            )
        rows: list[Any] = [{"id": number, "state": "bogus"} for number in range(100, 140)]
        rows += [{"state": "success"} for _ in range(20)]  # no id
        rows += [{"id": 9, "state": "success"}]  # the one valid row
        return httpx.Response(200, json=rows)

    clock = FixedClock()
    api = GitHubReadClient(API, REPO)
    ledger = Ledger(deploy_store, build_catalog(github_repository=REPO), clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        ledger.start()
        try:
            with caplog.at_level(logging.WARNING, logger="plotroom.github"):
                await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
            warnings = [
                record.message for record in caplog.records if record.name == "plotroom.github"
            ]
            events = await ledger.events_after(0)
        finally:
            await ledger.stop()

    # Two deployments each served 40 bad states and 20 rows without an id; one deployment has no id.
    assert sorted(warnings) == [
        "GitHub deployment row was invalid: missing field id (1 this poll)",
        "GitHub deployment row was invalid: sha must be a full lowercase hexadecimal commit SHA "
        "(1 this poll)",
        "GitHub deployment status row was invalid: missing field id (40 this poll)",
        "GitHub deployment status row was invalid: unsupported deployment state (80 this poll)",
    ]
    # The valid row of each deployment is still recorded.
    assert [event.fields["deployment_id"] for event in events if event.kind == DEPLOY_STATUS] == [
        1,
        2,
    ]


async def test_a_bad_deployment_in_both_slices_is_counted_once(
    deploy_store: SqliteStore, caplog: pytest.LogCaptureFixture
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path == "/deployments":
            # The newest slice and the sweep slice both start at this page.
            return httpx.Response(
                200, json=[{"id": 1, "sha": "not-a-sha", "environment": "Preview"}]
            )
        return httpx.Response(200, json=[])

    clock = FixedClock()
    api = GitHubReadClient(API, REPO)
    ledger = Ledger(deploy_store, build_catalog(github_repository=REPO), clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        ledger.start()
        try:
            with caplog.at_level(logging.WARNING, logger="plotroom.github"):
                await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
        finally:
            await ledger.stop()
    warnings = [record.message for record in caplog.records if record.name == "plotroom.github"]
    assert len(warnings) == 1
    assert warnings[0].endswith("(1 this poll)")


async def test_status_history_read_error_retries_same_page(deploy_store: SqliteStore) -> None:
    current_status = 100
    status_pages: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        page = int(request.url.params["page"])
        if path == "/deployments":
            return httpx.Response(200, json=[{"id": 1, "sha": SHA, "environment": "Preview"}])
        assert path == "/deployments/1/statuses"
        status_pages.append(page)
        if page == 3 and current_status == 101:
            return httpx.Response(503)
        if page == 4:
            return httpx.Response(200, json=[])
        status = current_status if page == 1 else page
        return DeploymentFixture.page_response(path, [{"id": status, "state": "success"}], page, 4)

    clock = FixedClock()
    api = GitHubReadClient(API, REPO)
    ledger = Ledger(deploy_store, build_catalog(github_repository=REPO), clock)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        ledger.start()
        try:
            resource = "deployment_statuses/1"
            await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
            cursor = await ledger.fetch_cursor(REPO, resource)
            assert cursor is not None
            assert cursor.watermark == "3"

            current_status = 101
            await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
            assert await ledger.fetch_cursor(REPO, resource) == cursor
            assert [event.fields["status_id"] for event in await ledger.events_after(0)] == [
                100,
                2,
                101,
            ]

            current_status = 102
            await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
            cursor = await ledger.fetch_cursor(REPO, resource)
            assert cursor is not None
            assert cursor.watermark == "4"

            await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
            cursor = await ledger.fetch_cursor(REPO, resource)
            assert cursor is not None
            assert cursor.watermark == "2"
            assert [event.fields["status_id"] for event in await ledger.events_after(0)] == [
                100,
                2,
                101,
                102,
                3,
            ]
        finally:
            await ledger.stop()
    assert status_pages == [1, 2, 1, 3, 1, 3, 1, 4]


async def test_pending_deployments_rotate_after_leaving_the_newest_set_and_restart(
    deploy_store: SqliteStore,
) -> None:
    cycle = 0
    requests: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(f"/repos/{REPO}")
        if path == "/deployments":
            page = int(request.url.params["page"])
            ids = (1, 2, 3) if cycle == 0 else (100, 101) if page == 1 else (100 + page,)
            rows = [{"id": identifier, "sha": SHA, "environment": "Preview"} for identifier in ids]
            return DeploymentFixture.page_response(path, rows, page, 20)
        requests.append(path)
        identifier = int(path.split("/")[2])
        if identifier == 2 and cycle == 0:
            return httpx.Response(200, json=[])
        waiting = (identifier == 1 and cycle < 2) or (identifier == 3 and cycle == 0)
        return httpx.Response(
            200,
            json=[{"id": 1 if waiting else 2, "state": "pending" if waiting else "success"}],
        )

    clock = FixedClock()
    api = GitHubReadClient(API, REPO)
    catalog = build_catalog(github_repository=REPO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        ledger = Ledger(deploy_store, catalog, clock)
        ledger.start()
        try:
            await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
        finally:
            await ledger.stop()

        ledger = Ledger(deploy_store, catalog, clock)
        ledger.start()
        try:
            cycle = 1
            requests.clear()
            await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
            assert requests == [
                "/deployments/100/statuses",
                "/deployments/101/statuses",
                "/deployments/1/statuses",
                "/deployments/2/statuses",
                "/deployments/102/statuses",
            ]
            cycle = 2
            requests.clear()
            await poll_deployments(ledger, api, client, "fixture", format_time(clock.now()))
            assert requests == [
                "/deployments/100/statuses",
                "/deployments/101/statuses",
                "/deployments/3/statuses",
                "/deployments/1/statuses",
                "/deployments/103/statuses",
            ]
            finished = [
                event.fields["deployment_id"]
                for event in await ledger.events_after(0)
                if event.kind == DEPLOY_STATUS
                and event.fields["finished"]
                and event.fields["deployment_id"] in {1, 2, 3}
            ]
            assert finished == [2, 3, 1]
        finally:
            await ledger.stop()


@pytest.mark.parametrize("transport", ["http", "stdio"])
async def test_only_own_lane_worker_can_report_and_replay(
    transport: str, tmp_path: Path, token_home: Path
) -> None:
    config = write_config(tmp_path)
    config.write_text(
        config.read_text() + "\n[projects.demo.workers.owner]\n[projects.demo.workers.foreign]\n",
        encoding="utf-8",
    )
    tokens = TokenRegistry(tmp_path / "data")
    orch = tokens.issue("demo", "orchestrator", local=True)
    owner = tokens.issue("demo", "worker:owner", local=True)
    foreign = tokens.issue("demo", "worker:foreign", local=True)
    daemon = start_plotroom("serve", "--config", str(config))
    args = {"lane": "deploy", "environment": "Staging Preview", "sha": SHA, "state": "success"}
    try:
        port = daemon.wait_for_log("serving")["port"]
        url = f"http://127.0.0.1:{port}/mcp"
        async with (
            lane_client(transport, config, url, orch.bearer, orch.token_id) as orchestrator,
            lane_client(transport, config, url, owner.bearer, owner.token_id) as worker,
            lane_client(transport, config, url, foreign.bearer, foreign.token_id) as other,
        ):
            started = tool_json(
                await orchestrator.call_tool(
                    "lane_start",
                    {
                        "lane": "deploy",
                        "worker": "owner",
                        "branch": "deploy",
                        "work_items": [],
                        "request_id": "start",
                    },
                )
            )
            assert started["ok"]
            for caller in (orchestrator, other):
                denied = tool_json(
                    await caller.call_tool("deploy_report", {**args, "request_id": "one"})
                )
                assert denied["error"]["code"] == "forbidden"

            one = tool_json(await worker.call_tool("deploy_report", {**args, "request_id": "one"}))
            repeat = tool_json(
                await worker.call_tool("deploy_report", {**args, "request_id": "one"})
            )
            two = tool_json(await worker.call_tool("deploy_report", {**args, "request_id": "two"}))
            assert one == repeat
            assert one["data"]["created"] is True
            assert two["data"] == {"event": one["data"]["event"], "created": False}
            for field, value in (("environment", " "), ("sha", SHA[:8]), ("state", "unknown")):
                invalid = tool_json(
                    await worker.call_tool(
                        "deploy_report", {**args, field: value, "request_id": field}
                    )
                )
                assert invalid["error"]["code"] == "invalid"

            archived = tool_json(
                await orchestrator.call_tool(
                    "lane_archive", {"lane": "deploy", "request_id": "archive"}
                )
            )
            assert archived["ok"]
            denied = tool_json(
                await worker.call_tool("deploy_report", {**args, "request_id": "late"})
            )
            assert denied["error"]["code"] == "conflict"
    finally:
        daemon.stop()

    store = SqliteStore("demo", tmp_path / "data")
    try:
        (event,) = [
            event for event in await store.events_after(0, 100) if event.kind == DEPLOY_STATUS
        ]
    finally:
        await store.close()
    assert event.id == one["data"]["event"]
    assert event.lane_id == "deploy"
    assert event.fields == {
        "environment": "Staging Preview",
        "sha": SHA,
        "state": "success",
        "finished": True,
    }
