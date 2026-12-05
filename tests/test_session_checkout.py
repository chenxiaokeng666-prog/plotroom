"""What the stdio proxy reports about the git checkout a session works in, read from git's files."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.shared.inbound import InboundLadderRejection, classify_inbound_request
from mcp_types import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY
from mcp_types.jsonrpc import INVALID_PARAMS
from starlette.datastructures import Headers

from conftest import child_env
from gitrepo import add_worktree, git, make_repository
from patience import HANG_GUARD
from plotroom.adapters.mcp import proxy as proxy_module
from plotroom.adapters.mcp.checkout import (
    BRANCH_HEADER,
    CHECKOUT_HEADER,
    DEFAULT_BRANCH_HEADER,
    WORKTREE_HEADER,
    AncestorProcesses,
    parse_stat_parent,
    read_report,
    report_headers,
    session_checkout,
)
from plotroom.adapters.mcp.proxy import DIRECTORY_HEADER, StdioProxy
from plotroom.core.lane_binding import SessionCheckout
from rawproxy import modern_call
from test_proxy import Output, client_for, lines, modern, result_for

REPORT_HEADERS = (CHECKOUT_HEADER, WORKTREE_HEADER, BRANCH_HEADER, DEFAULT_BRANCH_HEADER)


@pytest.fixture
def main_checkout(tmp_path: Path) -> Path:
    return make_repository(tmp_path / "repo")


@pytest.fixture
def worktree(tmp_path: Path, main_checkout: Path) -> Path:
    return add_worktree(main_checkout, tmp_path / "lane", "feature/a")


def processes(*chain: tuple[str, Path]) -> AncestorProcesses:
    """Ancestors as given, nearest first; asking for one more than that fails the test."""

    def walk() -> Iterator[tuple[str, str]]:
        for name, directory in chain:
            yield name, str(directory)
        pytest.fail("read further up than the parent")

    return walk


def unread() -> Iterator[tuple[str, str]]:
    pytest.fail("the ancestors were not needed")


def resolve(directory: Path) -> SessionCheckout:
    return session_checkout(str(directory), lambda: ())


def test_a_linked_worktree_reports_its_root_and_branch(worktree: Path) -> None:
    expected = SessionCheckout("worktree", str(worktree), "feature/a")
    assert session_checkout(str(worktree), unread) == expected
    below = worktree / "src" / "deep"
    below.mkdir(parents=True)
    assert resolve(below) == expected


def test_a_worktree_nested_in_the_main_checkout_is_its_own_checkout(main_checkout: Path) -> None:
    nested = add_worktree(main_checkout, main_checkout / "trees" / "é lane", "feature/é")
    assert resolve(nested) == SessionCheckout("worktree", str(nested), "feature/é")
    assert resolve(main_checkout / "trees") == SessionCheckout("main", str(main_checkout))


def test_the_branch_is_read_afresh_each_time(worktree: Path) -> None:
    git(worktree, "switch", "--quiet", "--detach")
    assert resolve(worktree) == SessionCheckout("detached", str(worktree))
    git(worktree, "switch", "--quiet", "-c", "feature/later")
    assert resolve(worktree) == SessionCheckout("worktree", str(worktree), "feature/later")


def test_the_remotes_default_branch_is_reported(main_checkout: Path, worktree: Path) -> None:
    git(main_checkout, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert resolve(main_checkout) == SessionCheckout("main", str(main_checkout), None, "trunk")
    assert resolve(worktree).default_branch == "trunk"


def test_a_checkout_with_a_separate_git_directory_counts_as_a_main_checkout(
    tmp_path: Path,
) -> None:
    root = make_repository(tmp_path / "work", f"--separate-git-dir={tmp_path / 'elsewhere.git'}")
    assert (root / ".git").is_file()
    assert resolve(root) == SessionCheckout("main", str(root))
    linked = add_worktree(root, tmp_path / "linked", "feature/a")
    assert session_checkout(str(root), processes(("client", linked))).branch == "feature/a"


def test_a_directory_in_no_checkout_reports_none(tmp_path: Path) -> None:
    assert resolve(tmp_path) == SessionCheckout("none")


def test_a_removed_worktree_does_not_resolve_to_the_checkout_above_it(main_checkout: Path) -> None:
    nested = add_worktree(main_checkout, main_checkout / "trees" / "a", "feature/a")
    shutil.rmtree(nested)
    assert resolve(nested) == SessionCheckout("unreadable")
    assert session_checkout(None, unread) == SessionCheckout("unreadable")


@pytest.mark.parametrize(
    ("file", "content"),
    [
        (".git", b"not a pointer\n"),
        (".git", b"gitdir: /nowhere/at/all\n"),
        ("HEAD", b"ref: refs/heads/.invalid\n"),  # reftable
        ("HEAD", b"ref: refs/remotes/origin/x\n"),
        ("HEAD", b"garbage\n"),
        ("HEAD", b"ref: refs/heads/" + b"x" * 20_000),
        ("HEAD", None),  # a FIFO: reading it would wait for a writer
    ],
    ids=["no-pointer", "dangling", "reftable", "other-ref", "garbage", "too-large", "fifo"],
)
def test_state_that_cannot_be_read_is_reported_as_unreadable(
    main_checkout: Path, worktree: Path, file: str, content: bytes | None
) -> None:
    target = worktree / ".git" if file == ".git" else main_checkout / ".git/worktrees/lane" / file
    target.unlink()
    if content is None:
        os.mkfifo(target)
    else:
        target.write_bytes(content)
    assert resolve(worktree).state == "unreadable"


# --- from a main checkout, the parent -----------------------------------------------------------


@pytest.mark.parametrize("launchers", [(), ("uv",), ("uvx", "uv")])
def test_the_parent_past_uv_launchers_gives_the_worktree(
    main_checkout: Path, worktree: Path, launchers: tuple[str, ...]
) -> None:
    chain = [*((name, main_checkout) for name in launchers), ("claude", worktree)]
    found = session_checkout(str(main_checkout), processes(*chain))
    assert found == SessionCheckout("worktree", str(worktree), "feature/a")


@pytest.mark.parametrize("parent", ["claude", "bash", "uvicorn"])
def test_nothing_above_the_parent_is_read(main_checkout: Path, worktree: Path, parent: str) -> None:
    # A client started in the main checkout by something in a lane worktree takes no lane.
    chain = processes(("uv", main_checkout), (parent, main_checkout))
    assert session_checkout(str(main_checkout), chain) == SessionCheckout(
        "main", str(main_checkout)
    )


def test_a_parent_elsewhere_counts_only_as_a_worktree_of_the_same_repository(
    tmp_path: Path, main_checkout: Path, worktree: Path
) -> None:
    other = make_repository(tmp_path / "other")
    foreign = add_worktree(other, tmp_path / "foreign", "feature/a")
    for directory in (foreign, other, tmp_path, tmp_path / "gone"):
        found = session_checkout(str(main_checkout), processes(("client", directory)))
        assert found == SessionCheckout("main", str(main_checkout)), directory
    git(worktree, "switch", "--quiet", "--detach")
    found = session_checkout(str(main_checkout), processes(("client", worktree)))
    assert found.state == "detached"


def test_the_walk_is_bounded_and_ends_at_any_failure(main_checkout: Path, worktree: Path) -> None:
    def failing() -> Iterator[tuple[str, str]]:
        yield "uv", str(main_checkout)
        raise PermissionError("another user's process")

    far = [("uv", main_checkout)] * 8 + [("claude", worktree)]
    for walk in (failing, lambda: [(name, str(path)) for name, path in far], lambda: ()):
        assert session_checkout(str(main_checkout), walk).state == "main"


_FROM_MAIN = """
import os
from plotroom.adapters.mcp.checkout import ancestor_processes, session_checkout
print(session_checkout(os.getcwd(), ancestor_processes).branch)
name, cwd = next(iter(ancestor_processes()))
print(cwd)
"""
_PARENT = "import subprocess, sys; sys.exit(subprocess.call(sys.argv[2:], cwd=sys.argv[1]))"


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="no way to read a parent")
def test_this_platform_reads_a_real_parent_process(main_checkout: Path, worktree: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-c", _PARENT, str(main_checkout), sys.executable, "-c", _FROM_MAIN],
        cwd=worktree,
        env=child_env(),
        capture_output=True,
        text=True,
        timeout=HANG_GUARD,
        check=True,
    )
    assert done.stdout.splitlines() == ["feature/a", str(worktree)]


@pytest.mark.parametrize(
    "stat",
    [
        b"41 (claude) S 40 41 41 0 -1",
        b"41 (a b) c) S 40 41",
        b"41 ((sd-pam)) S 40 41 41",
        b"41 (x) 1 2) R 40 7",
    ],
)
def test_the_parent_in_proc_stat_follows_the_last_parenthesis(stat: bytes) -> None:
    assert parse_stat_parent(stat) == 40


# --- the headers ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "checkout",
    [
        SessionCheckout("worktree", "/work/plot room/é", "feature/é#1%", "trunk"),
        SessionCheckout("detached", "/work/tree"),
        SessionCheckout("main", "/work/repo", None, "main"),
        SessionCheckout("none"),
        SessionCheckout("unreadable"),
    ],
)
def test_a_report_survives_the_headers(checkout: SessionCheckout) -> None:
    headers = report_headers(checkout)
    assert all(value.isascii() for value in headers.values())
    assert read_report(Headers(headers)) == checkout


def test_bytes_that_are_not_utf8_are_replaced() -> None:
    raw = SessionCheckout("worktree", os.fsdecode(b"/work/\xff"), os.fsdecode(b"x/\xfe"))
    assert read_report(Headers(report_headers(raw))) == SessionCheckout(
        "worktree", "/work/�", "x/�"
    )


def test_no_state_header_is_no_report() -> None:
    assert read_report(Headers({BRANCH_HEADER: "feature/a"})) is None


@pytest.mark.parametrize(
    "headers",
    [
        [(CHECKOUT_HEADER, "worktree")],
        [(CHECKOUT_HEADER, "worktree"), (BRANCH_HEADER, "")],
        [(CHECKOUT_HEADER, "elsewhere")],
        [(CHECKOUT_HEADER, "main"), (CHECKOUT_HEADER, "main")],
        [(CHECKOUT_HEADER, "worktree"), (BRANCH_HEADER, "a"), (BRANCH_HEADER, "b")],
    ],
)
def test_a_bad_report_is_unreadable_and_never_no_report(headers: list[tuple[str, str]]) -> None:
    raw = [(name.encode(), value.encode()) for name, value in headers]
    assert read_report(Headers(raw=raw)) == SessionCheckout("unreadable")


# --- the proxy ------------------------------------------------------------------------------------


async def sent_by_proxy(
    url: str, bearer: str | None, directory: Path, *, calls: int = 1
) -> list[httpx.Request]:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, content=result_for(json.loads(request.content)))

    proxy = StdioProxy(
        url,
        stdin=lines(*(modern("tools/call", n, {"name": "snapshot"}) for n in range(calls))),
        stdout=Output(),
        http=client_for(handler),
        bearer=bearer,
        directory=str(directory),
        ancestors=lambda: (),
    )
    await asyncio.wait_for(proxy.run(), timeout=HANG_GUARD)
    return sent


async def test_a_credentialed_call_to_a_local_daemon_reports_the_checkout(worktree: Path) -> None:
    [request] = await sent_by_proxy("http://127.0.0.1:1/mcp", "abc.def", worktree)
    assert read_report(Headers(dict(request.headers))) == SessionCheckout(
        "worktree", str(worktree), "feature/a"
    )


@pytest.mark.parametrize(
    ("url", "bearer"),
    [("https://plotroom.example/mcp", "abc.def"), ("http://127.0.0.1:1/mcp", None)],
    ids=["remote", "no-credential"],
)
async def test_nothing_about_the_checkout_leaves_otherwise(
    worktree: Path, url: str, bearer: str | None
) -> None:
    [request] = await sent_by_proxy(url, bearer, worktree)
    assert not any(name in request.headers for name in REPORT_HEADERS)
    assert DIRECTORY_HEADER not in request.headers


async def test_a_checkout_that_fails_to_resolve_still_forwards_the_call(
    worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> SessionCheckout:
        raise RuntimeError("no")

    monkeypatch.setattr(proxy_module, "session_checkout", broken)
    [request] = await sent_by_proxy("http://127.0.0.1:1/mcp", "abc.def", worktree)
    assert request.headers[CHECKOUT_HEADER] == "unreadable"


def select(number: int, directory: Path) -> dict[str, Any]:
    return modern_call(number, "session_worktree", {"directory": str(directory)})


@pytest.mark.parametrize(
    ("url", "bearer", "local"),
    [
        ("http://127.0.0.1:1/mcp", "abc.def", True),
        ("https://plotroom.example/mcp", "abc.def", False),
        ("http://127.0.0.1:1/mcp", None, False),
    ],
    ids=["local-credential", "remote-credential", "local-unauthenticated"],
)
async def test_worktree_discovery_and_dispatch_follow_the_transport(
    main_checkout: Path, worktree: Path, url: str, bearer: str | None, local: bool
) -> None:
    upstream: dict[int, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        message = json.loads(request.content)
        request_id = message["id"]
        upstream[request_id] = request
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
        if request_id == 1:
            reply["result"] = {"tools": [{"name": "snapshot"}]}
        elif request_id == 4:
            reply["error"] = {"code": -32600, "message": "Invalid Request"}
        elif request_id in (5, 6, 7):
            rejection = classify_inbound_request(message, headers=request.headers)
            assert isinstance(rejection, InboundLadderRejection)
            reply["error"] = {"code": rejection.code, "message": rejection.message}
        else:
            reply["result"] = {}
        return httpx.Response(200, json=reply)

    malformed = {**select(4, main_checkout), "jsonrpc": "1.0"}
    incomplete = select(5, main_checkout)
    del incomplete["params"]["_meta"][CLIENT_CAPABILITIES_META_KEY]
    bad_versions = [select(number, main_checkout) for number in (6, 7)]
    for invalid, version in zip(bad_versions, (None, 42), strict=True):
        invalid["params"]["_meta"][PROTOCOL_VERSION_META_KEY] = version
    stdout = Output()
    async with client_for(handler) as http:
        proxy = StdioProxy(
            url,
            stdin=lines(
                modern("tools/list", 1, {}),
                select(2, worktree),
                select(3, Path("relative")),
                malformed,
                incomplete,
                *bad_versions,
                modern("tools/call", 8, {"name": "snapshot"}),
            ),
            stdout=stdout,
            http=http,
            bearer=bearer,
            directory=str(main_checkout),
            ancestors=lambda: (),
        )
        await asyncio.wait_for(proxy.run(), timeout=HANG_GUARD)

    replies = {reply["id"]: reply for reply in stdout.messages()}
    names = {tool["name"] for tool in replies[1]["result"]["tools"]}
    assert names == ({"snapshot", "session_worktree"} if local else {"snapshot"})
    assert json.loads(upstream[4].content) == malformed
    assert replies[4]["error"]["code"] == -32600
    assert json.loads(upstream[5].content) == incomplete
    assert replies[5]["error"]["code"] == INVALID_PARAMS
    for number, invalid in enumerate(bad_versions, start=6):
        assert json.loads(upstream[number].content) == invalid
        assert "error" in replies[number]
    headers = upstream[8].headers
    if local:
        assert set(upstream) == {1, 4, 5, 6, 7, 8}
        assert replies[3]["result"]["isError"]
        assert headers[DIRECTORY_HEADER] == str(main_checkout)
        assert read_report(Headers(dict(headers))) == SessionCheckout(
            "worktree", str(worktree), "feature/a"
        )
    else:
        assert set(upstream) == set(range(1, 9))
        assert not any(name in headers for name in (*REPORT_HEADERS, DIRECTORY_HEADER))


async def test_stalled_selected_checkout_reads_are_bounded(
    main_checkout: Path, worktree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    threads: list[threading.Thread] = []
    upstream: list[SessionCheckout | None] = []

    def stalled(*_: object) -> SessionCheckout:
        threads.append(threading.current_thread())
        release.wait()
        return SessionCheckout("worktree", str(worktree), "feature/a")

    def handler(request: httpx.Request) -> httpx.Response:
        upstream.append(read_report(Headers(dict(request.headers))))
        return httpx.Response(200, content=result_for(json.loads(request.content)))

    monkeypatch.setattr(proxy_module, "selected_checkout", stalled)
    monkeypatch.setattr(proxy_module, "_SELECTED_CHECKOUT_TIMEOUT", 0.1, raising=False)
    monkeypatch.setattr(proxy_module, "_MAX_SELECTED_CHECKOUT_READS", 1, raising=False)
    try:
        async with client_for(handler) as http:
            proxy = StdioProxy(
                "http://127.0.0.1:1/mcp",
                stdin=lines(
                    select(1, worktree),
                    modern("tools/call", 2, {"name": "snapshot"}),
                    modern("tools/call", 3, {"name": "snapshot"}),
                ),
                stdout=Output(),
                http=http,
                bearer="abc.def",
                directory=str(main_checkout),
                ancestors=lambda: (),
            )
            await asyncio.wait_for(proxy.run(), timeout=HANG_GUARD)
        assert upstream == [SessionCheckout("unreadable")] * 2
        [reader] = threads
        assert reader.daemon
        assert reader.is_alive()
    finally:
        release.set()
        for thread in threads:
            if thread.daemon:
                await asyncio.to_thread(thread.join, HANG_GUARD)


async def test_worktree_selection_is_captured_for_each_call_and_its_retry(
    tmp_path: Path, main_checkout: Path, worktree: Path
) -> None:
    other = add_worktree(main_checkout, tmp_path / "other-lane", "feature/b")
    other_seen = asyncio.Event()
    forwarded: dict[int, list[SessionCheckout | None]] = {}

    async def ensure() -> None:
        pass

    async def handler(request: httpx.Request) -> httpx.Response:
        entry = json.loads(request.content)
        request_id = entry["id"]
        attempts = forwarded.setdefault(request_id, [])
        attempts.append(read_report(Headers(dict(request.headers))))
        if request_id == 2 and len(attempts) == 1:
            await other_seen.wait()
            git(worktree, "switch", "--quiet", "-c", "feature/retried")
            raise httpx.ConnectError("refused", request=request)
        if request_id == 4:
            other_seen.set()
        return httpx.Response(200, content=result_for(entry))

    async with client_for(handler) as http:
        proxy = StdioProxy(
            "http://127.0.0.1:1/mcp",
            stdin=lines(
                select(1, worktree),
                modern("tools/call", 2, {"name": "snapshot"}),
                select(3, other),
                modern("tools/call", 4, {"name": "snapshot"}),
            ),
            stdout=Output(),
            http=http,
            ensure=ensure,
            bearer="abc.def",
            directory=str(main_checkout),
            ancestors=lambda: (),
        )
        await asyncio.wait_for(proxy.run(), timeout=HANG_GUARD)

    assert forwarded == {
        2: [
            SessionCheckout("worktree", str(worktree), "feature/a"),
            SessionCheckout("worktree", str(worktree), "feature/retried"),
        ],
        4: [SessionCheckout("worktree", str(other), "feature/b")],
    }
