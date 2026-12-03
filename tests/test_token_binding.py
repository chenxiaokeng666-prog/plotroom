"""A token bound to a working directory (AD-8): a guard against mistakes, not a security boundary.

The stdio proxy reports its own directory, the server compares it with the token's binding by path
components after resolving symlinks, and an unbound token is unaffected.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import Child
from plotroom.app.cli import EXIT_CONFIG, main
from plotroom.app.tokens import IssuedToken, TokenError, TokenRegistry
from plotroom.core.roles import Identity, within_binding
from rawproxy import ERAS, connected, first_request, spawn_proxy

pytestmark = pytest.mark.usefixtures("token_home")


@pytest.fixture
def tree(tmp_path: Path) -> dict[str, Path]:
    """``/a/b`` is the binding; ``/a/bc`` shares its prefix string; links cross the boundary."""
    base = (tmp_path / "a").resolve()
    bound, sibling, outside = base / "b", base / "bc", base / "elsewhere"
    for directory in (bound / "sub", sibling, outside):
        directory.mkdir(parents=True)
    (base / "into").symlink_to(bound / "sub")
    (bound / "out").symlink_to(outside)
    (base / "alias").symlink_to(bound)
    return {
        "bound": bound,
        "sub": bound / "sub",
        "sibling": sibling,
        "outside": outside,
        "into": base / "into",
        "out": bound / "out",
        "alias": base / "alias",
    }


@pytest.mark.parametrize(
    ("reported", "admitted"),
    [
        ("bound", True),
        ("sub", True),
        ("sibling", False),  # /a/bc is not inside /a/b
        ("outside", False),
        ("into", True),  # a symlink outside the binding that points inside it
        ("out", False),  # a path inside the binding that points outside it
        ("alias", True),
    ],
)
def test_the_reported_directory_is_compared_by_resolved_path_components(
    tree: dict[str, Path], reported: str, admitted: bool
) -> None:
    assert within_binding(str(tree["bound"]), str(tree[reported])) is admitted


def test_a_binding_that_is_a_symlink_is_resolved(tree: dict[str, Path]) -> None:
    assert within_binding(str(tree["alias"]), str(tree["sub"]))
    assert not within_binding(str(tree["alias"]), str(tree["sibling"]))


def test_a_directory_that_does_not_exist_yet_inside_the_binding_is_inside(
    tree: dict[str, Path],
) -> None:
    assert within_binding(str(tree["bound"]), str(tree["bound"] / "later" / "deeper"))
    assert not within_binding(str(tree["bound"]), str(tree["sibling"] / "later"))


def test_dotdot_cannot_leave_the_binding(tree: dict[str, Path]) -> None:
    assert not within_binding(str(tree["bound"]), f"{tree['bound']}/../bc")
    assert within_binding(str(tree["bound"]), f"{tree['bound']}/sub/../sub")


@pytest.mark.parametrize("reported", [None, "", "relative/path", "bad\0path"])
def test_no_usable_directory_is_outside_every_binding(
    tree: dict[str, Path], reported: str | None
) -> None:
    assert not within_binding(str(tree["bound"]), reported)


async def test_an_unbound_token_authenticates_as_before(config_path: Path) -> None:
    registry = TokenRegistry(config_path.parent / "data")
    issued = registry.issue("demo", "orchestrator", local=False)
    assert await registry.authenticate(issued.bearer) == Identity("demo", "orchestrator")


async def test_a_token_file_written_before_bindings_still_works(config_path: Path) -> None:
    registry = TokenRegistry(config_path.parent / "data")
    bearer = "0123456789abcdef01234567." + "A" * 43
    registry.path.parent.mkdir(parents=True, exist_ok=True)
    registry.path.write_text(
        json.dumps(
            {
                "0123456789abcdef01234567": {
                    "hash": hashlib.sha256(bearer.encode()).hexdigest(),
                    "project": "demo",
                    "role": "orchestrator",
                }
            }
        ),
        encoding="utf-8",
    )
    registry.path.chmod(0o600)
    assert await registry.authenticate(bearer) == Identity("demo", "orchestrator")
    assert [t.binding for t in registry.show()] == [None]


async def test_bind_show_and_unbind_round_trip(config_path: Path, tree: dict[str, Path]) -> None:
    registry = TokenRegistry(config_path.parent / "data")
    issued = registry.issue("demo", "orchestrator", local=False)
    stored = registry.bind(issued.token_id, tree["alias"])
    assert stored == str(tree["bound"]), "the binding is stored resolved"
    assert [(t.token_id, t.binding) for t in registry.show()] == [(issued.token_id, stored)]
    assert await registry.authenticate(issued.bearer) == Identity(
        "demo", "orchestrator", binding=stored
    )
    registry.unbind(issued.token_id)
    assert registry.show(issued.token_id)[0].binding is None
    assert await registry.authenticate(issued.bearer) == Identity("demo", "orchestrator")
    assert "cwd" not in json.loads(registry.path.read_text(encoding="utf-8"))[issued.token_id]


async def test_issue_can_bind_in_one_step(config_path: Path, tree: dict[str, Path]) -> None:
    registry = TokenRegistry(config_path.parent / "data")
    issued = registry.issue("demo", "orchestrator", local=False, binding=tree["bound"])
    identity = await registry.authenticate(issued.bearer)
    assert identity is not None
    assert identity.binding == str(tree["bound"])


def test_binding_a_missing_or_malformed_token_is_refused(config_path: Path) -> None:
    registry = TokenRegistry(config_path.parent / "data")
    with pytest.raises(TokenError, match="no token"):
        registry.bind("0" * 24, "/")
    with pytest.raises(TokenError, match="invalid token ID"):
        registry.unbind("not-an-id")
    with pytest.raises(TokenError, match="no token"):
        registry.show("0" * 24)


async def test_a_malformed_binding_in_the_file_authenticates_no_one(config_path: Path) -> None:
    registry = TokenRegistry(config_path.parent / "data")
    issued = registry.issue("demo", "orchestrator", local=False)
    records: dict[str, Any] = json.loads(registry.path.read_text(encoding="utf-8"))
    records[issued.token_id]["cwd"] = "relative/dir"
    registry.path.write_text(json.dumps(records), encoding="utf-8")
    assert await registry.authenticate(issued.bearer) is None


def test_the_offline_cli_binds_shows_and_unbinds(
    config_path: Path, tree: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    config = ["--config", str(config_path)]
    assert main(["token", "issue", *config, "--project", "demo", "--role", "orchestrator"]) == 0
    issued: dict[str, str] = json.loads(capsys.readouterr().out)
    token_id = issued["token_id"]

    assert main(["token", "bind", *config, token_id, str(tree["alias"])]) == 0
    assert main(["token", "show", *config, token_id]) == 0
    shown = capsys.readouterr()
    assert json.loads(shown.out) == [
        {
            "token_id": token_id,
            "project": "demo",
            "role": "orchestrator",
            "bound_to": str(tree["bound"]),
        }
    ]
    assert issued["token"] not in shown.out + shown.err
    assert "hash" not in shown.out

    assert main(["token", "unbind", *config, token_id]) == 0
    assert main(["token", "show", *config]) == 0
    assert json.loads(capsys.readouterr().out)[0]["bound_to"] is None


def test_the_offline_cli_issues_a_bound_token_and_refuses_an_unknown_one(
    config_path: Path, tree: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    config = ["--config", str(config_path)]
    issue = ["token", "issue", *config, "--project", "demo", "--role", "orchestrator"]
    assert main([*issue, "--bind-dir", str(tree["bound"])]) == 0
    token_id: str = json.loads(capsys.readouterr().out)["token_id"]
    assert main(["token", "show", *config]) == 0
    assert json.loads(capsys.readouterr().out)[0]["bound_to"] == str(tree["bound"])
    assert main(["token", "bind", *config, "0" * 24, str(tree["bound"])]) == EXIT_CONFIG
    assert main(["token", "unbind", *config, token_id.replace(token_id[0], "z")]) == EXIT_CONFIG


def _registry(config_path: Path) -> TokenRegistry:
    return TokenRegistry(config_path.parent / "data")


@pytest.mark.parametrize("era", ERAS)
async def test_a_call_from_inside_the_binding_succeeds_and_one_from_outside_is_refused(
    server: tuple[Child, str], config_path: Path, tree: dict[str, Path], era: str
) -> None:
    _, url = server
    issued = _registry(config_path).issue(
        "demo", "orchestrator", local=False, binding=tree["bound"]
    )
    env = {"PLOTROOM_TOKEN": issued.bearer}
    for where, allowed in [
        ("bound", True),
        ("sub", True),
        ("into", True),
        ("sibling", False),
        ("outside", False),
        ("out", False),
    ]:
        proxy = await spawn_proxy("--url", url, env=env, cwd=tree[where])
        try:
            if allowed:
                call = await connected(proxy, era)
                proxy.send(call(1, "snapshot", {}))
                assert (await proxy.answer(1))["result"]["isError"] is False, where
            else:
                # Every call is refused, the handshake included.
                proxy.send(first_request(era))
                message = (await proxy.answer(0))["error"]["message"]
                assert str(tree["bound"]) in message, where
                assert issued.token_id not in message
                assert issued.bearer not in message
        finally:
            await proxy.close()


async def test_a_bound_token_that_reports_no_directory_is_refused(
    server: tuple[Child, str], config_path: Path, tree: dict[str, Path]
) -> None:
    _, url = server
    issued = _registry(config_path).issue(
        "demo", "orchestrator", local=False, binding=tree["bound"]
    )
    async with httpx.AsyncClient(headers={"authorization": f"Bearer {issued.bearer}"}) as http:
        direct = await http.post(url, json={})
        through_link = await http.post(url, json={}, headers={"x-plotroom-cwd": str(tree["into"])})
        out_link = await http.post(url, json={}, headers={"x-plotroom-cwd": str(tree["out"])})
        wrong = await http.post(url, json={}, headers={"x-plotroom-cwd": str(tree["sibling"])})
        twice = await http.post(
            url,
            json={},
            headers=[
                ("x-plotroom-cwd", str(tree["bound"])),
                ("x-plotroom-cwd", str(tree["bound"])),
            ],
        )
    assert through_link.status_code != 403, "a symlink into the binding is inside it"
    for response in (direct, out_link, wrong, twice):
        assert response.status_code == 403
        error: str = response.json()["error"]
        assert str(tree["bound"]) in error
        assert issued.token_id not in error
        assert issued.bearer not in error
    assert "no working directory" in direct.json()["error"]


async def test_the_proxy_reports_a_directory_with_characters_that_need_encoding(
    server: tuple[Child, str], config_path: Path, tmp_path: Path
) -> None:
    _, url = server
    bound = tmp_path / "plot room é"
    bound.mkdir()
    issued = _registry(config_path).issue("demo", "orchestrator", local=False, binding=bound)
    proxy = await spawn_proxy("--url", url, env={"PLOTROOM_TOKEN": issued.bearer}, cwd=bound)
    try:
        call = await connected(proxy, "modern")
        proxy.send(call(1, "snapshot", {}))
        assert (await proxy.answer(1))["result"]["isError"] is False
    finally:
        await proxy.close()


@pytest.mark.parametrize("where", ["bound", "outside"])
async def test_an_unbound_token_behaves_as_before_from_anywhere(
    server: tuple[Child, str], server_token: IssuedToken, tree: dict[str, Path], where: str
) -> None:
    _, url = server
    proxy = await spawn_proxy(
        "--url", url, env={"PLOTROOM_TOKEN": server_token.bearer}, cwd=tree[where]
    )
    try:
        call = await connected(proxy, "modern")
        proxy.send(call(1, "snapshot", {}))
        assert (await proxy.answer(1))["result"]["isError"] is False
    finally:
        await proxy.close()
    async with httpx.AsyncClient(
        headers={"authorization": f"Bearer {server_token.bearer}"}
    ) as http:
        assert (await http.post(url, json={})).status_code != 403


async def test_a_binding_with_non_utf8_bytes_still_gets_a_readable_refusal(
    server: tuple[Child, str], config_path: Path
) -> None:
    _, url = server
    registry = _registry(config_path)
    issued = registry.issue("demo", "orchestrator", local=False)
    records: dict[str, Any] = json.loads(registry.path.read_text(encoding="utf-8"))
    records[issued.token_id]["cwd"] = "/work/\udcff"  # what a raw 0xff byte becomes in a str
    registry.path.write_text(json.dumps(records), encoding="utf-8")
    async with httpx.AsyncClient(headers={"authorization": f"Bearer {issued.bearer}"}) as http:
        response = await http.post(url, json={})
    assert response.status_code == 403
    assert "this token is bound to /work/" in response.json()["error"]
