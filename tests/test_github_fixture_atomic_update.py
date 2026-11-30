"""Synthetic transport for private #67 acceptance wiring. Never connects to a socket."""

import asyncio
import importlib
import json
import subprocess
import sys
from collections import deque
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
WORKFLOW = SCRIPTS.parent / ".github/workflows/github-fixture-branch-update.yml"
sys.path.insert(0, str(SCRIPTS))
try:
    atomic: Any = importlib.import_module("github_fixture_atomic_update")
finally:
    sys.path.pop(0)

REPO: str = atomic.REPO
REPO_ID: int = atomic.REPO_ID
ZERO: str = atomic.ZERO
OWNER_ID: int = atomic.OWNER_ID
Hold = atomic.AcceptanceError
Scope = atomic.Scope
Wire = atomic.Wire
Turn = atomic.Turn
run_fixture_turn = atomic.run_fixture_turn

H, B, D, A, T, W, M, MOVED, HEAD_TREE = (character * 40 for character in "abcdef123")
CREATION, IMMUTABLE = 41, 42
VERSION = "2026-11-29T23:34:00Z"
S = Scope(
    "R_synthetic_fixture",
    7,
    "refs/heads/plotroom-67-atomic/one",
    "refs/heads/plotroom-67-atomic/one/head",
    "refs/heads/plotroom-67-atomic/one/base",
    "refs/tags/plotroom-67-atomic-receipts/one",
    H,
    B,
    "main",
    A,
    T,
    CREATION,
    VERSION,
    IMMUTABLE,
    VERSION,
)
COMMIT_ROUTE = f"/repos/{REPO}/git/commits"


def commit(oid: str, parents: list[str], tree: str, message: str) -> dict[str, Any]:
    return {
        "sha": oid,
        "parents": [{"sha": p} for p in parents],
        "tree": {"sha": tree},
        "message": message,
    }


class Provider:
    def __init__(self) -> None:
        self.compare_entries: list[dict[str, str] | None] = [{"sha": "0" * 39 + "1"}, {"sha": H}]
        self.refs = {S.default_ref: D, S.base_ref: B, S.head_ref: H}
        self.commits = {
            W: commit(W, [B, H], T, "synthetic GitHub test merge"),
            H: commit(H, [A], HEAD_TREE, "synthetic scratch head"),
            B: commit(B, [A], A, "synthetic scratch base"),
        }
        self.actor: dict[str, Any] = {"id": OWNER_ID, "login": "mgd43b"}
        self.policy: dict[int, dict[str, Any]] = {
            index: {
                "id": index,
                "source_type": "Repository",
                "source": REPO,
                "updated_at": VERSION,
                "enforcement": "active",
                "target": "tag",
                "conditions": {"ref_name": {"include": [S.receipt_ref], "exclude": []}},
                **value,
            }
            for index, value in {
                CREATION: {
                    "rules": [{"type": "creation"}],
                    "bypass_actors": [
                        {"actor_type": "User", "actor_id": OWNER_ID, "bypass_mode": "always"}
                    ],
                },
                IMMUTABLE: {
                    "rules": [
                        {"type": "update", "parameters": {"update_allows_fetch_and_merge": False}},
                        {"type": "deletion"},
                    ],
                    "bypass_actors": [],
                },
            }.items()
        }
        self.redirect_policy = False
        self.paginated_policy = False
        self.protection_reads = 0
        self.detached_commit_read = False
        self.protection_versions: deque[dict[str, Any] | None] = deque()
        self.posts: list[str] = []
        self.fork = False
        self.mergeable: bool | None = True
        self.mergeability: deque[bool | None] = deque()
        self.pr_heads: deque[str] = deque()
        self.pr_reads = 0
        self.drift_on_pull: str | None = None
        self.default = S.default
        self.before_cas_move: str | None = None
        self.lose_response = False
        self.unreadable_receipt = False

    def branch(self) -> dict[str, Any]:
        return {
            "name": "plotroom-67-atomic/one/base",
            "commit": {"sha": self.refs[S.base_ref]},
            "protected": True,
            "protection": {
                "enabled": True,
                "required_status_checks": {
                    "contexts": ["plotroom-67-atomic/one/protected-base"],
                    "enforcement_level": "everyone",
                },
            },
        }

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle), trust_env=False)

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.github.com"
        assert "authorization" not in request.headers
        path = request.url.path
        repo_path = f"/repos/{REPO}"
        api_version = request.headers["X-GitHub-Api-Version"]
        if (request.method, path) != ("GET", f"{repo_path}/pulls/{S.number}"):
            assert api_version == "2026-03-10"
        if request.method == "POST":
            body = json.loads(request.content)
            self.posts.append(path)
            if path == COMMIT_ROUTE:
                assert body == {"message": S.stamp, "tree": T, "parents": [H, B]}
                self.commits[M] = commit(M, [H, B], T, S.stamp)
                return httpx.Response(201, json={"sha": M})
            assert path == "/graphql"
            assert body["query"].split() == [
                "mutation",
                "FixtureUpdate($input:",
                "UpdateRefsInput!)",
                "{",
                "updateRefs(input:",
                "$input)",
                "{",
                "clientMutationId",
                "}",
                "}",
            ]
            assert set(body) == {"query", "variables"}
            assert set(body["variables"]) == {"input"}
            values = body["variables"]["input"]
            assert set(values) == {"repositoryId", "clientMutationId", "refUpdates"}
            assert values["repositoryId"] == S.node
            assert values["clientMutationId"] == S.key
            updates = values["refUpdates"]
            assert [(r["name"], r["beforeOid"], r["afterOid"], r["force"]) for r in updates] == [
                (S.base_ref, B, B, False),
                (S.head_ref, H, M, False),
                (S.receipt_ref, ZERO, M, False),
            ]
            if self.before_cas_move:
                self.refs[self.before_cas_move] = MOVED
            if any(self.refs.get(r["name"], ZERO) != r["beforeOid"] for r in updates):
                return httpx.Response(
                    200,
                    json={
                        "data": {"updateRefs": None},
                        "errors": [{"message": "synthetic compare failure"}],
                    },
                )
            self.refs.update({r["name"]: r["afterOid"] for r in updates})
            if self.lose_response:
                raise httpx.ReadTimeout("synthetic response loss", request=request)
            return httpx.Response(200, json={"data": {"updateRefs": {"clientMutationId": S.key}}})
        assert request.method == "GET"
        if path == "/user":
            return httpx.Response(200, json=self.actor)
        assert path.startswith(repo_path)
        route = path.removeprefix(repo_path)
        if route == "/branches/plotroom-67-atomic/one/base":
            assert request.url.raw_path == (
                b"/repos/" + REPO.encode("ascii") + b"/branches/plotroom-67-atomic%2Fone%2Fbase"
            )
            if COMMIT_ROUTE in self.posts:
                assert self.detached_commit_read
            self.protection_reads += 1
            row = self.protection_versions.popleft() if self.protection_versions else self.branch()
            return httpx.Response(404) if row is None else httpx.Response(200, json=row)
        if route.startswith("/rulesets/"):
            if self.redirect_policy:
                return httpx.Response(302, headers={"location": "https://other.invalid"})
            ruleset = self.policy.get(int(route.rsplit("/", 1)[-1]))
            if ruleset is None:
                return httpx.Response(404)
            return httpx.Response(
                200,
                json=ruleset,
                headers={"link": "<https://other.invalid>; rel=next"}
                if self.paginated_policy
                else {},
            )
        if not route:
            return httpx.Response(
                200,
                json={
                    "id": REPO_ID,
                    "node_id": S.node,
                    "full_name": REPO,
                    "default_branch": self.default,
                    "permissions": {"push": True},
                },
            )
        if route == f"/pulls/{S.number}":
            self.pr_reads += 1
            pr_head = self.pr_heads.popleft() if self.pr_heads else self.refs[S.head_ref]
            pr_base = self.refs[S.base_ref]
            if self.drift_on_pull:
                self.refs[self.drift_on_pull] = MOVED
            return httpx.Response(
                200,
                json={
                    "number": S.number,
                    "state": "open",
                    "draft": False,
                    "merged": False,
                    "mergeable": self.mergeability.popleft()
                    if self.mergeability
                    else self.mergeable,
                    **({"merge_commit_sha": W} if api_version == "2022-11-28" else {}),
                    **{
                        side: {
                            "ref": ref.removeprefix("refs/heads/"),
                            "sha": pr_head if side == "head" else pr_base,
                            "repo": {
                                "id": 1 if self.fork and side == "head" else REPO_ID,
                                "node_id": S.node,
                                "full_name": "other/fork" if self.fork and side == "head" else REPO,
                            },
                        }
                        for side, ref in (("head", S.head_ref), ("base", S.base_ref))
                    },
                },
            )
        if route == f"/compare/{S.base}...{S.head}":
            return httpx.Response(
                200,
                json={
                    "status": "ahead" if self.commits[H]["parents"] == [{"sha": B}] else "diverged",
                    "base_commit": {"sha": B},
                    "merge_base_commit": {"sha": A},
                    "total_commits": 2,
                    "commits": self.compare_entries,
                    "files": [{"filename": "README.md", "status": "modified"}],
                },
            )
        if route.startswith("/git/ref/"):
            ref = route.replace("/git/ref/", "refs/", 1)
            assert ref != S.default_ref
            if ref == S.receipt_ref and self.unreadable_receipt:
                return httpx.Response(403)
            oid = self.refs.get(ref)
            if not oid:
                return httpx.Response(404)
            return httpx.Response(200, json={"ref": ref, "object": {"type": "commit", "sha": oid}})
        if route.startswith("/git/commits/"):
            oid = route.rsplit("/", 1)[-1]
            if oid == M:
                self.detached_commit_read = True
            return httpx.Response(200, json=self.commits[oid])
        raise AssertionError("unexpected provider route")


async def run_turn(path: Path, p: Provider, *, first: bool) -> None:
    async with p.client() as client:
        wire = Wire(S, client, allow_writes=first, attempt_path=path / "prepared.json")
        result = await run_fixture_turn(S, path, wire, first=first)
    if first or p.unreadable_receipt:
        assert result == Turn(updated=0, pending=True, reconciliation=True)
    else:
        assert result == Turn(updated=1, pending=False, reconciliation=False)


async def test_success_cleanup_read_only(tmp_path: Path) -> None:
    p = Provider()
    async with p.client() as c:
        wire = Wire(S, c, allow_writes=True, attempt_path=tmp_path / "prepared.json")
        result = await wire.update_branch(
            repository=REPO,
            number=7,
            action_key=S.key,
            expected_head_sha=H,
            expected_main_sha=B,
        )
        assert result is not None
        assert result.main_sha == B
        cleanup_wire = Wire(S, c)
        assert await cleanup_wire.cleanup_preflight(M) == {
            "pr": 7,
            "head_ref": S.head_ref,
            "expected_head": M,
            "retain_receipt": S.receipt_ref,
        }
        p.refs[S.head_ref] = MOVED
        with pytest.raises(Hold):
            await cleanup_wire.cleanup_preflight(M)
        p.refs[S.head_ref] = M
        with pytest.raises(Hold, match="native merge"):
            await wire.merge()
    assert p.posts == [COMMIT_ROUTE, "/graphql"]
    assert p.refs == {S.default_ref: D, S.base_ref: B, S.head_ref: M, S.receipt_ref: M}


@pytest.mark.parametrize("drop_in_transport", [True, False])
async def test_lost_response_restarts_in_recovery_only(
    tmp_path: Path, drop_in_transport: bool
) -> None:
    provider = Provider()
    provider.lose_response = drop_in_transport
    async with provider.client() as client:
        result = await run_fixture_turn(
            S,
            tmp_path,
            Wire(
                S,
                client,
                allow_writes=True,
                attempt_path=tmp_path / "prepared.json",
                drop_ack=not drop_in_transport,
            ),
            first=True,
        )
        assert result == Turn(updated=0, pending=True, reconciliation=True)
        with pytest.raises(Hold, match="fresh"):
            await run_fixture_turn(
                S,
                tmp_path,
                Wire(S, client, allow_writes=True, attempt_path=tmp_path / "prepared.json"),
                first=True,
            )
    assert provider.refs == {
        S.default_ref: D,
        S.base_ref: B,
        S.head_ref: M,
        S.receipt_ref: M,
    }
    # Movement of the head after the actual update does not invalidate a durable receipt.
    provider.refs[S.head_ref] = MOVED
    provider.unreadable_receipt = True
    await run_turn(tmp_path, provider, first=False)
    provider.unreadable_receipt = False
    await run_turn(tmp_path, provider, first=False)
    assert provider.posts == [COMMIT_ROUTE, "/graphql"]


@pytest.mark.parametrize("moved", [S.base_ref, S.head_ref, S.receipt_ref])
async def test_atomic_rejection(tmp_path: Path, moved: str) -> None:
    p = Provider()
    p.before_cas_move = moved
    expected = {**p.refs, moved: MOVED}
    async with p.client() as c:
        with pytest.raises(Hold, match="ref transaction"):
            await Wire(S, c, allow_writes=True, attempt_path=tmp_path / "prepared.json").apply()
    assert p.refs == expected
    assert p.posts == [COMMIT_ROUTE, "/graphql"]


@pytest.mark.parametrize(
    "fault",
    [
        "fork",
        "wrong_tree",
        "stale_witness",
        "moved_default",
        "no_op",
        "head_includes_base",
        "invalid_compare_commit",
        "duplicate_compare_commit",
        "duplicate",
    ],
)
async def test_preflight_rejects_before_any_write(tmp_path: Path, fault: str) -> None:
    p = Provider()
    if fault == "fork":
        p.fork = True
    elif fault == "wrong_tree":
        p.commits[W]["tree"]["sha"] = A
    elif fault == "stale_witness":
        p.commits[W]["parents"][0]["sha"] = A
    elif fault == "moved_default":
        p.default = "different-default"
    elif fault == "no_op":
        p.commits[H]["tree"]["sha"] = T
    elif fault == "head_includes_base":
        p.commits[H]["parents"] = [{"sha": B}]
    elif fault == "invalid_compare_commit":
        p.compare_entries[0] = None
    elif fault == "duplicate_compare_commit":
        p.compare_entries[0] = {"sha": H}
    else:
        p.refs[S.receipt_ref] = M
    async with p.client() as c:
        with pytest.raises(Hold):
            await Wire(S, c, allow_writes=True, attempt_path=tmp_path / "prepared.json").apply()
    assert p.posts == []


async def test_bad_receipt_and_wrong_runtime_pins() -> None:
    p = Provider()
    p.refs[S.receipt_ref] = M
    p.commits[M] = commit(M, [H, B], T, S.stamp + "invalid")
    async with p.client() as c:
        wire = Wire(S, c)
        with pytest.raises(Hold, match="receipt scope stamp"):
            await wire.recover(M)
        with pytest.raises(Hold, match="runtime pins"):
            await wire.update_branch(
                repository=REPO,
                number=8,
                action_key=S.key,
                expected_head_sha=H,
                expected_main_sha=B,
            )
        with pytest.raises(Hold, match="separate from default"):
            replace(S, default=S.base_ref.removeprefix("refs/heads/"))
    assert p.posts == []


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_id",
        "wrong_login",
        "missing_policy",
        "different_version",
        "disabled_rule",
        "wrong_rule_target",
        "wildcard",
        "excluded",
        "org_rule",
        "creation_incomplete",
        "mutable",
        "merge_bypass",
        "unknown_rule_parameter",
        "immutable_bypass",
        "integration",
        "multiple_creators",
        "redirect",
        "paginated",
        "oversized",
    ],
)
async def test_policy_faults_prevent_all_writes(tmp_path: Path, fault: str) -> None:
    provider = Provider()
    creation, immutable = provider.policy[CREATION], provider.policy[IMMUTABLE]
    match fault:
        case "wrong_id":
            provider.actor["id"] = 123
        case "wrong_login":
            provider.actor["login"] = "another-user"
        case "missing_policy":
            del provider.policy[IMMUTABLE]
        case "different_version":
            creation["updated_at"] = "2026-11-28T23:34:00Z"
        case "disabled_rule":
            creation["enforcement"] = "disabled"
        case "wrong_rule_target":
            creation["target"] = "branch"
        case "wildcard":
            creation["conditions"]["ref_name"]["include"] = [S.receipt_prefix + "/*"]
        case "excluded":
            immutable["conditions"]["ref_name"]["exclude"] = [S.receipt_ref]
        case "org_rule":
            creation["source_type"] = "Organization"
        case "creation_incomplete":
            creation["rules"] = []
        case "mutable":
            immutable["rules"].pop()
        case "merge_bypass":
            immutable["rules"][0]["parameters"]["update_allows_fetch_and_merge"] = True
        case "unknown_rule_parameter":
            immutable["rules"][0]["parameters"]["unknown"] = False
        case "immutable_bypass":
            immutable["bypass_actors"] = creation["bypass_actors"]
        case "integration":
            creation["bypass_actors"][0]["actor_type"] = "Integration"
        case "multiple_creators":
            creation["bypass_actors"] *= 2
        case "redirect":
            provider.redirect_policy = True
        case "paginated":
            provider.paginated_policy = True
        case "oversized":
            creation["extra"] = "a" * (256 * 1024)
        case _:
            raise AssertionError(fault)
    async with provider.client() as client:
        with pytest.raises(Hold):
            await Wire(
                S, client, allow_writes=True, attempt_path=tmp_path / "prepared.json"
            ).apply()
    assert provider.posts == []


async def test_policy_compares_fractional_timestamp_instants() -> None:
    provider = Provider()
    scope = replace(S, creation_updated_at="2026-11-29T19:05:54.585-07:00")
    provider.policy[CREATION]["updated_at"] = "2026-11-30T02:05:54.585Z"
    async with provider.client() as client:
        proof = await Wire(scope, client).preflight()
        assert proof["creation"] == "verified-api-bypass"
    provider.policy[CREATION]["updated_at"] = "2026-11-30T02:05:54.586Z"
    async with provider.client() as client:
        with pytest.raises(Hold, match="ruleset pins"):
            await Wire(scope, client).preflight()
    assert provider.posts == []


async def test_policy_reports_visible_role_and_missing_bypass_separately() -> None:
    provider = Provider()
    provider.policy[CREATION]["bypass_actors"] = [
        {"actor_type": "RepositoryRole", "actor_id": 5, "bypass_mode": "always"}
    ]
    del provider.policy[IMMUTABLE]["bypass_actors"]
    async with provider.client() as client:
        assert await Wire(S, client).preflight() == {
            "creation": "verified-api-bypass",
            "immutability": "pinned-version-owner-review-required",
            "scratch_protection": "verified-required-checks-for-everyone",
        }
    assert provider.posts == []


@pytest.mark.parametrize(
    "edit",
    [
        {},
        {"number": False},
        {"node": "https://other.invalid"},
        {"head": B},
        {"base": ZERO},
        {"default": "plotroom-67-atomic/one/base"},
        {"head_ref": "refs/heads/plotroom-67-atomic/one/head/../main"},
        {"base_ref": "refs/heads/main"},
        {"receipt_prefix": "refs/tags/plotroom-67-atomic-receipts/two"},
        {"scratch_prefix": "refs/heads/plotroom-67-atomic/one/extra"},
        {"creation_rule_id": IMMUTABLE},
        {"creation_updated_at": "2026-12-42T00:00:00Z"},
        {"immutable_updated_at": "Dec 1"},
        {"immutable_updated_at": "2026-11-29T19:05:55-07:60"},
        {"extra": "unknown"},
    ],
)
def test_exact_scope_values(edit: dict[str, Any]) -> None:
    if edit:
        with pytest.raises(Hold):
            atomic.scope_from_json(json.dumps({**asdict(S), **edit}).encode())
    else:
        assert atomic.scope_from_json(json.dumps(asdict(S)).encode()) == S


def test_scope_rejects_duplicate_missing_and_oversized_input() -> None:
    with pytest.raises(Hold):
        atomic.scope_from_json(
            json.dumps(asdict(S) | {"number": 9})
            .replace('"number": 9', '"number": 9, "number": 10')
            .encode()
        )
    with pytest.raises(Hold):
        atomic.scope_from_json(b" " * 4097)
    incomplete = asdict(S)
    del incomplete["ancestor"]
    with pytest.raises(Hold):
        atomic.scope_from_json(json.dumps(incomplete).encode())


@pytest.mark.parametrize(
    ("phase", "dispatch", "auth", "extra", "accepted"),
    [
        ("preflight", "atomic-preflight", "false", {}, True),
        ("submit", "atomic-acceptance", "true", {}, True),
        ("observe", "atomic-acceptance", "true", {}, True),
        ("submit", "atomic-acceptance", "false", {}, False),
        ("submit", "atomic-preflight", "false", {}, False),
        ("preflight", "atomic-preflight", "true", {}, False),
        ("submit", "acceptance", "true", {}, False),
        ("submit", "atomic-acceptance", "true", {"GITHUB_RUN_ATTEMPT": "2"}, False),
        ("submit", "atomic-acceptance", "true", {"GITHUB_TRIGGERING_ACTOR": "other"}, False),
        ("submit", "atomic-acceptance", "true", {"GITHUB_SHA": B}, False),
        ("submit", "atomic-acceptance", "true", {"FIXTURE_PAT": ""}, False),
    ],
)
def test_dispatch_scope(
    phase: str, dispatch: str, auth: str, extra: dict[str, str], accepted: bool
) -> None:
    env = {
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "mgd43b/plotroom",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": H,
        "GITHUB_WORKFLOW_REF": "mgd43b/plotroom/.github/workflows/github-fixture-branch-update.yml@refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_ACTOR": "mgd43b",
        "GITHUB_TRIGGERING_ACTOR": "mgd43b",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_RUN_ID": "12",
        "FIXTURE_PHASE": dispatch,
        "FIXTURE_WRITES_AUTHORIZED": auth,
        **extra,
    }
    if accepted:
        atomic.check_dispatch(phase, H, env)
    else:
        with pytest.raises(Hold):
            atomic.check_dispatch(phase, H, env)


async def test_entry_points_and_unchanged_remote_after_recovery(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = Provider()
    async with provider.client() as client:
        await atomic.execute("preflight", tmp_path, H, S, client)
    assert provider.posts == []
    assert await asyncio.to_thread(lambda: list(tmp_path.iterdir())) == []
    proof = json.loads(capsys.readouterr().out)
    assert proof["fixture"] == "atomic-preflight"
    assert proof["creation"] == "verified-api-bypass"
    assert proof["scratch_protection"] == "verified-required-checks-for-everyone"
    async with provider.client() as client:
        await atomic.execute("submit", tmp_path, H, S, client)
    assert provider.posts == [COMMIT_ROUTE, "/graphql"]
    assert json.loads(capsys.readouterr().out)["fixture"] == "atomic-reconcile"

    receipt = provider.refs.pop(S.receipt_ref)
    async with provider.client() as client:
        with pytest.raises(Hold, match="exactly one update"):
            await atomic.execute("observe", tmp_path, H, S, client)

    forged = "9" * 40
    provider.commits[forged] = commit(forged, [H, B], T, S.stamp)
    provider.refs[S.receipt_ref] = forged
    async with provider.client() as client:
        with pytest.raises(Hold, match="exactly one update"):
            await atomic.execute("observe", tmp_path, H, S, client)

    provider.refs[S.receipt_ref] = receipt
    for _ in range(2):
        async with provider.client() as client:
            await atomic.execute("observe", tmp_path, H, S, client)
        assert json.loads(capsys.readouterr().out)["expected_head"] == M
    assert provider.posts == [COMMIT_ROUTE, "/graphql"]
    assert provider.refs == {S.default_ref: D, S.base_ref: B, S.head_ref: M, S.receipt_ref: M}


async def test_restarted_wire_cannot_post_with_prepared_marker_only(tmp_path: Path) -> None:
    provider = Provider()
    path = tmp_path / "prepared.json"
    atomic.record(path, {"key": S.key, "merge": M})
    async with provider.client() as client:
        with pytest.raises(Hold, match="original runtime state"):
            await run_fixture_turn(S, tmp_path, Wire(S, client, attempt_path=path), first=False)
        with pytest.raises(Hold, match="read-only"):
            await Wire(S, client, attempt_path=path).update_branch(
                repository=REPO,
                number=S.number,
                action_key=S.key,
                expected_head_sha=H,
                expected_main_sha=B,
            )
    assert provider.posts == []


def atomic_workflow() -> tuple[dict[str, Any], dict[str, Any]]:
    workflow = cast("dict[str, Any]", yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader))
    [step] = [
        s
        for s in workflow["jobs"]["fixture"]["steps"]
        if "scripts/github_fixture_atomic_update.py" in s.get("run", "")
    ]
    return workflow, step


def test_workflow_keeps_default_credential_free_and_isolates_atomic_mode() -> None:
    workflow, step = atomic_workflow()
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert inputs["phase"]["options"] == [
        "preflight",
        "acceptance",
        "atomic-preflight",
        "atomic-acceptance",
    ]
    assert inputs["phase"]["default"] == "preflight"
    assert inputs["atomic_scope"]["required"] == "false"
    assert workflow["concurrency"]["group"] == "github-fixture-acceptance"
    job = workflow["jobs"]["fixture"]
    checkout, guard, *_ = job["steps"]
    assert checkout["with"]["persist-credentials"] == "false"
    assert "remote_main" in guard["run"]
    assert "atomic-preflight:false|atomic-acceptance:true" in guard["run"]
    [step] = [
        s for s in job["steps"] if "scripts/github_fixture_atomic_update.py" in s.get("run", "")
    ]
    assert step["if"] == (
        "(inputs.phase == 'atomic-preflight' && !inputs.authorize_writes) || "
        "(inputs.phase == 'atomic-acceptance' && inputs.authorize_writes)"
    )
    assert "PLOTROOM_GITHUB_FIXTURE_GITHUB_TOKEN" in step["env"]["FIXTURE_PAT"]
    assert step["env"]["ATOMIC_SCOPE"] == "${{ inputs.atomic_scope }}"
    script = step["run"]
    assert "${{" not in script
    lines = script.splitlines()
    env_unset = lines.index("unset FIXTURE_PAT PLOTROOM_GITHUB_FIXTURE_GITHUB_TOKEN ATOMIC_SCOPE")
    assert lines.index("export -n atomic_fixture_pat atomic_fixture_scope") < env_unset
    assert env_unset < lines.index(
        'directory=$(mktemp -d "$RUNNER_TEMP/plotroom-fixture-67-atomic.XXXXXX")'
    )
    assert lines.index("unset atomic_fixture_pat atomic_fixture_scope") < lines.index(
        "run_phase() {"
    )
    assert lines.index("    if ! run_phase submit; then") < lines.index("    run_phase observe")
    assert "uv run --locked --offline --no-dev" in script
    assert "umask 077" in script
    assert "RUNNER_TEMP" in script
    assert "trap 'rm -rf --" in script


@pytest.mark.parametrize(
    ("submit_status", "prepared", "observe_status", "expected_phases", "success"),
    [
        (0, True, 0, ["submit", "observe"], True),
        (1, False, 0, ["submit"], False),
        (124, True, 0, ["submit", "observe"], True),
        (124, True, 1, ["submit", "observe"], False),
    ],
)
def test_workflow_recovery_after_submit_exit(
    tmp_path: Path,
    submit_status: int,
    prepared: bool,
    observe_status: int,
    expected_phases: list[str],
    success: bool,
) -> None:
    # Drive the exact workflow shell block with a fake uv and disposable data.
    # Real receipt and authorization verification is exercised by the runtime tests.
    phases = tmp_path / "phases"
    uv = tmp_path / "uv"
    uv.write_text(
        """#!/bin/bash -e
test -z "${FIXTURE_PAT+x}${ATOMIC_SCOPE+x}${atomic_fixture_pat+x}${atomic_fixture_scope+x}"
test "$6" = scripts/github_fixture_atomic_update.py
printf '%s\n' "$7" >> "$TEST_PHASES"
case "$7" in
  submit)
    if test "$TEST_PREPARE" = 1; then
      mkdir "$9/state"
      printf '%s\n' '{}' > "$9/state/prepared.json"
    fi
    exit "$TEST_SUBMIT_STATUS"
    ;;
  observe)
    test -f "$9/state/prepared.json"
    exit "$TEST_OBSERVE_STATUS"
    ;;
  *) exit 99 ;;
esac
"""
    )
    uv.chmod(0o700)
    _, step = atomic_workflow()
    result = subprocess.run(
        ["/bin/bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "FIXTURE_PAT": "synthetic",
            "ATOMIC_SCOPE": "{}",
            "RUNNER_TEMP": str(tmp_path),
            "FIXTURE_PHASE": "atomic-acceptance",
            "EXPECTED_SHA": H,
            "TEST_PHASES": str(phases),
            "TEST_PREPARE": str(int(prepared)),
            "TEST_SUBMIT_STATUS": str(submit_status),
            "TEST_OBSERVE_STATUS": str(observe_status),
        },
        check=False,
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is success, result.stderr
    assert phases.read_text().splitlines() == expected_phases
    assert not list(tmp_path.glob("plotroom-fixture-67-atomic.*"))


@pytest.mark.parametrize(
    ("heads", "fork", "drift", "expected_reads", "error"),
    [
        ([H, H, M], False, None, 3, None),
        ([H, H, H, H, H], False, None, 5, "still reports the original head"),
        ([MOVED, M], False, None, 1, "PR repository, branch, or OID mismatch"),
        ([H, M], True, None, 1, "PR repository, branch, or OID mismatch"),
        ([H, M], False, S.head_ref, 1, "cleanup requires unchanged exact refs"),
        ([M], False, S.base_ref, 1, "cleanup requires unchanged exact refs"),
    ],
)
async def test_cleanup_only_retries_original_pr_head(
    monkeypatch: pytest.MonkeyPatch,
    heads: list[str],
    fork: bool,
    drift: str | None,
    expected_reads: int,
    error: str | None,
) -> None:
    monkeypatch.setattr(atomic, "CLEANUP_PR_DELAY", 0)
    provider = Provider()
    provider.refs.update({S.head_ref: M, S.receipt_ref: M})
    provider.commits[M] = commit(M, [H, B], T, S.stamp)
    provider.pr_heads.extend(heads)
    provider.fork = fork
    provider.drift_on_pull = drift
    async with provider.client() as client:
        wire = Wire(S, client)
        if error is None:
            assert (await wire.cleanup_preflight(M))["expected_head"] == M
        else:
            with pytest.raises(Hold, match=error):
                await wire.cleanup_preflight(M)
    assert provider.pr_reads == expected_reads
    assert provider.posts == []


@pytest.mark.parametrize(
    ("statuses", "move_head", "expected_reads", "error"),
    [
        ([None, None, True], False, 3, None),
        ([None] * 5, False, 5, "fixture test merge is not ready and clean"),
        ([False, True], False, 1, "fixture test merge is not ready and clean"),
        ([None, True], True, 2, "PR repository, branch, or OID mismatch"),
    ],
)
async def test_pending_merge_witness_waits_only_on_exact_pr_pins(
    monkeypatch: pytest.MonkeyPatch,
    statuses: list[bool | None],
    move_head: bool,
    expected_reads: int,
    error: str | None,
) -> None:
    provider = Provider()
    provider.mergeability.extend(statuses)
    if move_head:
        provider.pr_heads.extend([H, M])

    async def no_sleep(seconds: float) -> None:
        assert seconds == 1.0

    monkeypatch.setattr(atomic.asyncio, "sleep", no_sleep)
    async with provider.client() as client:
        wire = Wire(S, client)
        if error is None:
            assert (await wire.preflight())["creation"] == "verified-api-bypass"
        else:
            with pytest.raises(Hold, match=error):
                await wire.preflight()
    assert provider.pr_reads == expected_reads
    assert provider.posts == []


@pytest.mark.parametrize(
    ("rule_drift", "message"),
    [
        (True, "receipt ruleset pins or exact tag policy changed"),
        (False, "fixture test merge is not ready and clean"),
    ],
)
async def test_submit_surfaces_original_preflight_refusal(
    tmp_path: Path, rule_drift: bool, message: str
) -> None:
    provider = Provider()
    if rule_drift:
        provider.policy[CREATION]["enforcement"] = "disabled"
    else:
        provider.mergeable = False
    async with provider.client() as client:
        with pytest.raises(Hold, match=message):
            await atomic.execute("submit", tmp_path, H, S, client)
    assert provider.posts == []
    assert not (tmp_path / "state/prepared.json").exists()


async def test_read_only_preflight_refuses_wrong_protection_context(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = Provider()
    branch = provider.branch()
    branch["protection"]["required_status_checks"]["contexts"] = ["unexpected"]
    provider.protection_versions.append(branch)
    async with provider.client() as client:
        with pytest.raises(Hold, match="protected scratch base"):
            await atomic.execute("preflight", tmp_path, H, S, client)
    assert provider.protection_reads == 1
    assert provider.posts == []
    assert await asyncio.to_thread(lambda: list(tmp_path.iterdir())) == []
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "failure",
    [
        "unreadable",
        "missing",
        "unprotected",
        "disabled",
        "admin-bypass",
        "wrong-context",
        "wrong-name",
        "wrong-sha",
    ],
)
@pytest.mark.parametrize("after_preflight", [False, True])
async def test_missing_or_drifted_scratch_protection_blocks_ref_mutation(
    tmp_path: Path, failure: str, after_preflight: bool
) -> None:
    provider = Provider()
    branch = provider.branch()
    if failure == "missing":
        branch.pop("protected")
    elif failure == "unprotected":
        branch["protected"] = False
    elif failure == "disabled":
        branch["protection"]["enabled"] = False
    elif failure == "admin-bypass":
        branch["protection"]["required_status_checks"]["enforcement_level"] = "non_admins"
    elif failure == "wrong-context":
        branch["protection"]["required_status_checks"]["contexts"].append("unexpected")
    elif failure == "wrong-name":
        branch["name"] = "plotroom-67-atomic/one/head"
    elif failure == "wrong-sha":
        branch["commit"]["sha"] = H
    if after_preflight:
        provider.protection_versions.append(provider.branch())
    provider.protection_versions.append(None if failure == "unreadable" else branch)
    message = (
        "provider response not confirmed" if failure == "unreadable" else "protected scratch base"
    )

    async with provider.client() as client:
        with pytest.raises(Hold, match=message):
            await atomic.execute("submit", tmp_path, H, S, client)
    assert provider.protection_reads == (2 if after_preflight else 1)
    assert provider.posts == ([COMMIT_ROUTE] if after_preflight else [])
    assert provider.refs == {S.default_ref: D, S.base_ref: B, S.head_ref: H}
    assert not (tmp_path / "state/prepared.json").exists()


@pytest.mark.parametrize(
    "route",
    [
        "/branches/main",
        "/branches/plotroom-67-atomic%2Fone%2Fhead",
        "/branches/plotroom-67-atomic%2Fone%2Fbase/protection",
        "/branches/plotroom-67-atomic/one/base",
    ],
)
async def test_protection_read_allowlist_is_exact(route: str) -> None:
    provider = Provider()
    async with provider.client() as client:
        wire = Wire(S, client)
        with pytest.raises(Hold, match="request crossed scope"):
            await wire._request("GET", route)
    assert provider.protection_reads == 0
