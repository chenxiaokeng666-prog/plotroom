"""One-shot atomic branch-update experiment for the dedicated GitHub fixture."""

import argparse
import asyncio
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from github_fixture_acceptance import (
    REPO,
    TOKEN_ENV,
    AcceptanceError,
    note,
    positive_id,
    require,
    sha,
)
from github_fixture_atomic_runtime import Turn, run_fixture_turn
from github_fixture_branch_update import (
    REPO_ID,
    SOURCE_REPO,
    WORKFLOW_PATH,
    read_record,
    record,
)
from github_fixture_observer import require_private

from plotroom.ports.github_write import BranchUpdateReceipt

API = "https://api.github.com"
ZERO = "0" * 40
READ_PROTECTION = """
query FixtureBaseProtection($ref: String!) {
  repository(owner: "mgd43b", name: "plotroom-test") {
    id
    ref(qualifiedName: $ref) {
      name
      target { oid }
      branchProtectionRule {
        id
        pattern
        isAdminEnforced
        requiresStatusChecks
        requiresStrictStatusChecks
        requiredStatusCheckContexts
      }
      refUpdateRule { requiredStatusCheckContexts }
    }
  }
}
"""
WRITE = """
mutation FixtureUpdate($input: UpdateRefsInput!) {
  updateRefs(input: $input) { clientMutationId }
}
"""
MAX_BODY = 256 * 1024
MAX_CALLS = 32
CLEANUP_PR_READS = 5
CLEANUP_PR_DELAY = 1.0
OWNER = "mgd43b"
OWNER_ID = 1309420
CREATOR_BYPASS = {("User", OWNER_ID), ("RepositoryRole", 5)}


def policy_version(value: object) -> datetime:
    """Compare provider revisions without depending on their timezone rendering."""
    require(
        isinstance(value, str)
        and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
            value,
        ),
        "invalid receipt policy version",
    )
    assert isinstance(value, str)
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise AcceptanceError("invalid receipt policy version") from None


@dataclass(frozen=True)
class Scope:
    node: str
    number: int
    scratch_prefix: str
    head_ref: str
    base_ref: str
    receipt_prefix: str
    head: str
    base: str
    default: str
    ancestor: str
    tree: str

    creation_rule_id: int
    creation_updated_at: str
    immutable_rule_id: int
    immutable_updated_at: str

    def __post_init__(self) -> None:
        for identifier in (self.number, self.creation_rule_id, self.immutable_rule_id):
            positive_id(identifier)
        require(self.creation_rule_id != self.immutable_rule_id, "receipt rules must be separate")
        for version in (self.creation_updated_at, self.immutable_updated_at):
            policy_version(version)
        require(
            isinstance(self.node, str) and re.fullmatch(r"[A-Za-z0-9_=-]{5,120}", self.node),
            "invalid repository node",
        )
        for oid in (self.head, self.base, self.ancestor, self.tree):
            require(sha(oid) != ZERO, "zero pin")
        require(len({self.head, self.base, self.ancestor}) == 3, "duplicate commit pins")
        match = isinstance(self.scratch_prefix, str) and re.fullmatch(
            r"refs/heads/plotroom-67-atomic/([A-Za-z0-9_-]{1,80})", self.scratch_prefix
        )
        require(match, "invalid atomic scratch namespace")
        assert match
        label = match[1]
        require(
            self.receipt_prefix == f"refs/tags/plotroom-67-atomic-receipts/{label}",
            "receipt namespace must match the scratch label",
        )
        for ref in (self.head_ref, self.base_ref, self.default_ref):
            require(
                isinstance(ref, str)
                and re.fullmatch(r"refs/heads(?:/[A-Za-z0-9_-]{1,80}){1,8}", ref),
                "unsafe branch reference",
            )
        require(
            self.head_ref.startswith(self.scratch_prefix + "/")
            and self.base_ref.startswith(self.scratch_prefix + "/")
            and self.head_ref != self.base_ref
            and not self.default_ref.startswith(self.scratch_prefix + "/")
            and not self.scratch_prefix.startswith(self.default_ref + "/")
            and self.default_ref != self.scratch_prefix,
            "scratch branches must be distinct and separate from default",
        )

    @property
    def default_ref(self) -> str:
        return f"refs/heads/{self.default}"

    @property
    def key(self) -> str:
        return f"branch_update:{self.number}:{self.head}"

    @property
    def receipt_ref(self) -> str:
        digest = sha256(f"plotroom-fixture-67-v1:{REPO_ID}:{self.key}".encode()).hexdigest()
        return f"{self.receipt_prefix}/{digest}"

    @property
    def stamp(self) -> str:
        fields = {
            "version": 1,
            "operation": "branch_update",
            "repository_id": REPO_ID,
            "repository": REPO,
            "number": self.number,
            "key": self.key,
            "head": self.head,
            "base": self.base,
            "tree": self.tree,
            "head_ref": self.head_ref,
            "base_ref": self.base_ref,
        }
        return "Plotroom fixture branch update\n\n" + json.dumps(fields, sort_keys=True)


class Wire:
    """Constrain requests and writes even when an explicit client is injected."""

    def __init__(
        self,
        scope: Scope,
        client: httpx.AsyncClient,
        *,
        allow_writes: bool = False,
        attempt_path: Path | None = None,
        drop_ack: bool = False,
    ) -> None:
        self.scope = scope
        self.client = client
        self.allow_writes = allow_writes
        self.attempt_path = attempt_path
        self.drop_ack = drop_ack
        self.remaining = MAX_CALLS
        self.pre_submission_error: AcceptanceError | None = None
        self.prepared = False
        self.submitted = False
        self.merge_oid: str | None = None
        self.commit_pins: set[str] = set()

    async def _request(
        self,
        method: str,
        route: str,
        *,
        body: dict[str, Any] | None = None,
        missing: bool = False,
        expected: int = 200,
    ) -> dict[str, Any] | None:
        s = self.scope
        exact_reads = {
            "",
            "/user",
            f"/pulls/{s.number}",
            f"/compare/{s.base}...{s.head}",
            f"/rulesets/{s.creation_rule_id}",
            f"/rulesets/{s.immutable_rule_id}",
            *(self.ref_route(r) for r in (s.head_ref, s.base_ref, s.receipt_ref)),
        }
        allowed = method == "GET" and (
            route in exact_reads or route in {f"/git/commits/{oid}" for oid in self.commit_pins}
        )
        if method == "POST" and route == "/git/commits":
            allowed = not self.prepared and body == {
                "message": s.stamp,
                "tree": s.tree,
                "parents": [s.head, s.base],
            }
            if allowed:
                self.prepared = True
        protection_read = (
            method == "POST" and route == "/graphql" and body == self.protection_body()
        )
        if protection_read:
            allowed = True
        elif method == "POST" and route == "/graphql":
            allowed = self.prepared and not self.submitted and self._valid_update(body)
            if allowed:
                self.submitted = True
        require(
            allowed
            and self.remaining > 0
            and (self.allow_writes or method == "GET" or protection_read),
            "request crossed scope or call budget",
        )
        self.remaining -= 1
        url = API + (route if route in {"/user", "/graphql"} else f"/repos/{REPO}{route}")
        # GitHub removed the test-merge witness from PR payloads in 2026-03-10.
        api_version = (
            "2022-11-28" if (method, route) == ("GET", f"/pulls/{s.number}") else "2026-03-10"
        )
        try:
            async with self.client.stream(
                method,
                url,
                json=body,
                follow_redirects=False,
                auth=None,
                timeout=5.0,
                headers={
                    "Accept-Encoding": "identity",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": api_version,
                },
            ) as response:
                require("link" not in response.headers, "unexpected paginated fixture evidence")
                if missing and response.status_code == 404:
                    return None
                require(response.status_code == expected, "provider response not confirmed")
                require(
                    response.headers.get("content-encoding", "identity") == "identity",
                    "unexpected body encoding",
                )
                data = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    require(
                        len(data) + len(chunk) <= MAX_BODY,
                        "provider response too large",
                    )
                    data.extend(chunk)
                value = json.loads(data, object_pairs_hook=exact_object)
        except httpx.HTTPError, UnicodeError, ValueError:
            raise AcceptanceError("provider response unreadable or unavailable") from None
        require(isinstance(value, dict), "invalid provider response shape")
        return value

    @staticmethod
    def ref_route(ref: str) -> str:
        return "/git/ref/" + quote(ref.removeprefix("refs/"), safe="/")

    async def authorize(self) -> dict[str, str]:
        actor = await self._request("GET", "/user")
        require(
            actor is not None and actor.get("id") == OWNER_ID and actor.get("login") == OWNER,
            "fixture credential owner is unverified",
        )
        await self.repository()
        s = self.scope
        return {
            "creation": await self.policy(s.creation_rule_id, s.creation_updated_at, {"creation"}),
            "immutability": await self.policy(
                s.immutable_rule_id, s.immutable_updated_at, {"update", "deletion"}
            ),
        }

    async def policy(self, rule_id: int, version: str, rule_types: set[str]) -> str:
        row = await self._request("GET", f"/rulesets/{rule_id}")
        require(
            row is not None
            and row.get("id") == rule_id
            and row.get("source_type") == "Repository"
            and row.get("source") == REPO
            and policy_version(row.get("updated_at")) == policy_version(version)
            and row.get("target") == "tag"
            and row.get("enforcement") == "active"
            and row.get("conditions")
            == {"ref_name": {"include": [self.scope.receipt_ref], "exclude": []}},
            "receipt ruleset pins or exact tag policy changed",
        )
        assert row is not None
        rules = row.get("rules")
        require(
            isinstance(rules, list)
            and len(rules) == len(rule_types)
            and all(self.valid_restriction(rule) for rule in rules)
            and {rule["type"] for rule in rules} == rule_types,
            "receipt ruleset restrictions are incomplete or wider than reviewed",
        )
        if "bypass_actors" not in row:
            # A reader without repository administration may not see bypass actors.
            # The owner must verify exactly these rule versions before dispatch.
            return "pinned-version-owner-review-required"
        actors = row["bypass_actors"]
        if rule_types == {"creation"}:
            require(
                isinstance(actors, list)
                and len(actors) == 1
                and isinstance(creator := actors[0], dict)
                and creator.get("bypass_mode") == "always"
                and isinstance(creator.get("actor_type"), str)
                and type(creator.get("actor_id")) is int
                and (creator["actor_type"], creator["actor_id"]) in CREATOR_BYPASS,
                "receipt creator bypass is outside the reviewed owner or admin role",
            )
        else:
            require(actors == [], "receipt immutability has a bypass")
        return "verified-api-bypass"

    @staticmethod
    def valid_restriction(rule: Any) -> bool:
        if not isinstance(rule, dict) or not isinstance(rule.get("type"), str):
            return False
        if set(rule) == {"type"}:
            return True
        params = rule.get("parameters")
        return (
            set(rule) == {"type", "parameters"}
            and rule["type"] == "update"
            and isinstance(params, dict)
            and set(params) == {"update_allows_fetch_and_merge"}
            and params["update_allows_fetch_and_merge"] is False
        )

    async def repository(self) -> None:
        row = await self._request("GET", "")
        s = self.scope
        require(
            row is not None
            and row.get("id") == REPO_ID
            and row.get("node_id") == s.node
            and row.get("full_name") == REPO
            and row.get("default_branch") == s.default
            and isinstance(permissions := row.get("permissions"), dict)
            and permissions.get("push") is True,
            "fixture repository identity or default branch changed",
        )

    async def ref(self, ref: str, *, missing: bool = False) -> str | None:
        row = await self._request("GET", self.ref_route(ref), missing=missing)
        if row is None:
            return None
        obj = row.get("object")
        require(
            row.get("ref") == ref and isinstance(obj, dict) and obj.get("type") == "commit",
            "ref did not resolve to an exact direct commit",
        )
        return sha(obj.get("sha"))

    async def commit(self, oid: str) -> dict[str, Any]:
        row = await self._request("GET", "/git/commits/" + sha(oid))
        require(row is not None and row.get("sha") == oid, "commit identity mismatch")
        return row

    @staticmethod
    def verify_tree(row: dict[str, Any], parents: list[str], tree: str) -> None:
        require(
            isinstance(row.get("parents"), list)
            and all(isinstance(p, dict) for p in row["parents"])
            and [p.get("sha") for p in row["parents"]] == parents
            and isinstance(row.get("tree"), dict)
            and row["tree"].get("sha") == tree,
            "commit parents or approved merge tree mismatch",
        )

    async def pull(self, *head_pins: str) -> dict[str, Any]:
        s = self.scope
        row = await self._request("GET", f"/pulls/{s.number}")
        require(
            row is not None
            and row.get("number") == s.number
            and row.get("state") == "open"
            and row.get("merged") is False
            and row.get("draft") is False,
            "PR is unavailable or changed",
        )
        for name, ref, pins in (
            ("head", s.head_ref, head_pins),
            ("base", s.base_ref, (s.base,)),
        ):
            side = row.get(name)
            require(
                isinstance(side, dict)
                and side.get("ref") == ref.removeprefix("refs/heads/")
                and side.get("sha") in pins
                and isinstance(side.get("repo"), dict)
                and side["repo"].get("id") == REPO_ID
                and side["repo"].get("full_name") == REPO
                and side["repo"].get("node_id") == s.node,
                "PR repository, branch, or OID mismatch",
            )
        return row

    def protection_body(self) -> dict[str, Any]:
        return {"query": READ_PROTECTION, "variables": {"ref": self.scope.base_ref}}

    async def verify_scratch_protection(self) -> None:
        s = self.scope
        row = await self._request("POST", "/graphql", body=self.protection_body())
        branch = s.base_ref.removeprefix("refs/heads/")
        expected_contexts = [s.scratch_prefix.removeprefix("refs/heads/") + "/protected-base"]
        require(
            row is not None
            and not row.get("errors")
            and isinstance(data := row.get("data"), dict)
            and isinstance(repo := data.get("repository"), dict)
            and repo.get("id") == s.node
            and isinstance(ref := repo.get("ref"), dict)
            and ref.get("name") == branch
            and isinstance(target := ref.get("target"), dict)
            and target.get("oid") == s.base
            and isinstance(rule := ref.get("branchProtectionRule"), dict)
            and isinstance(rule.get("id"), str)
            and bool(rule["id"])
            and rule.get("pattern") == branch
            and rule.get("isAdminEnforced") is True
            and rule.get("requiresStatusChecks") is True
            and rule.get("requiresStrictStatusChecks") is False
            and rule.get("requiredStatusCheckContexts") == expected_contexts
            and isinstance(effective := ref.get("refUpdateRule"), dict)
            and effective.get("requiredStatusCheckContexts") == expected_contexts,
            "protected scratch base or required checks could not be verified",
        )

    async def preflight(self) -> dict[str, str]:
        proof = await self.authorize()
        s = self.scope
        row = await self.pull(s.head)
        # GitHub returns an explicit null while computing the test merge.
        for _ in range(4):
            if "mergeable" not in row or row["mergeable"] is not None:
                break
            await asyncio.sleep(1.0)
            row = await self.pull(s.head)
        require(row.get("mergeable") is True, "fixture test merge is not ready and clean")
        witness_oid = sha(row.get("merge_commit_sha"))
        self.commit_pins.add(witness_oid)
        witness = await self.commit(witness_oid)
        self.verify_tree(witness, [s.base, s.head], s.tree)
        comparison = await self._request("GET", f"/compare/{s.base}...{s.head}")
        require(
            comparison is not None
            and comparison.get("status") == "diverged"
            and isinstance(base_commit := comparison.get("base_commit"), dict)
            and base_commit.get("sha") == s.base
            and isinstance(ancestor := comparison.get("merge_base_commit"), dict)
            and ancestor.get("sha") == s.ancestor
            and isinstance(commits := comparison.get("commits"), list)
            and 0 < len(commits) <= 8
            and type(comparison.get("total_commits")) is int
            and comparison["total_commits"] == len(commits)
            and isinstance(commits[-1], dict)
            and commits[-1].get("sha") == s.head,
            "scratch comparison does not prove reviewed divergence and ancestor",
        )
        assert comparison is not None
        commit_ids = [
            commit.get("sha") if isinstance(commit, dict) else None
            for commit in comparison["commits"]
        ]
        require(
            all(
                isinstance(oid, str) and oid != ZERO and re.fullmatch(r"[0-9a-f]{40}", oid)
                for oid in commit_ids
            )
            and len(set(commit_ids)) == len(commit_ids),
            "scratch comparison contains invalid or duplicate commits",
        )
        files = comparison.get("files")
        require(
            isinstance(files, list)
            and len(files) == 1
            and isinstance(files[0], dict)
            and files[0].get("filename") == "README.md"
            and files[0].get("status") == "modified",
            "scratch head comparison exceeds the reviewed README edit",
        )
        self.commit_pins.add(s.head)
        head = await self.commit(s.head)
        tree = head.get("tree")
        require(isinstance(tree, dict), "unreadable scratch head tree")
        assert isinstance(tree, dict)
        require(sha(tree.get("sha")) != s.tree, "merge tree already matches scratch head")
        for ref, oid in ((s.base_ref, s.base), (s.head_ref, s.head)):
            require(await self.ref(ref) == oid, "preflight ref drift")
        require(
            await self.ref(s.receipt_ref, missing=True) is None,
            "receipt already present",
        )
        await self.verify_scratch_protection()
        return {**proof, "scratch_protection": "verified-admin-enforced"}

    def update_body(self, merge: str) -> dict[str, Any]:
        s = self.scope
        return {
            "query": WRITE,
            "variables": {
                "input": {
                    "repositoryId": s.node,
                    "clientMutationId": s.key,
                    "refUpdates": [
                        {
                            "name": ref,
                            "beforeOid": before,
                            "afterOid": after,
                            "force": False,
                        }
                        for ref, before, after in (
                            (s.base_ref, s.base, s.base),
                            (s.head_ref, s.head, sha(merge)),
                            (s.receipt_ref, ZERO, sha(merge)),
                        )
                    ],
                }
            },
        }

    def _valid_update(self, body: dict[str, Any] | None) -> bool:
        try:
            merge = body["variables"]["input"]["refUpdates"][1]["afterOid"]
            return (
                merge == self.merge_oid
                and merge not in {ZERO, self.scope.head, self.scope.base}
                and body == self.update_body(merge)
            )
        except KeyError, IndexError, TypeError, ValueError, AcceptanceError:
            return False

    async def apply(self) -> str:
        require(
            self.allow_writes and self.attempt_path is not None and not self.attempt_path.exists(),
            "fixture write attempt is unauthorized or already prepared",
        )
        try:
            await self.preflight()
        except AcceptanceError as exc:
            self.pre_submission_error = exc
            raise
        s = self.scope
        obj = await self._request(
            "POST",
            "/git/commits",
            body={"message": s.stamp, "tree": s.tree, "parents": [s.head, s.base]},
            expected=201,
        )
        require(obj is not None, "detached merge object unavailable")
        merge = sha(obj.get("sha"))
        self.commit_pins.add(merge)
        stored = await self.commit(merge)
        self.verify_tree(stored, [s.head, s.base], s.tree)
        require(stored.get("message") == s.stamp, "detached receipt stamp mismatch")
        require(merge not in {ZERO, s.head, s.base}, "invalid detached commit OID")
        try:
            await self.verify_scratch_protection()
        except AcceptanceError as exc:
            self.pre_submission_error = exc
            raise
        assert self.attempt_path is not None
        record(self.attempt_path, {"key": s.key, "merge": merge})
        self.merge_oid = merge
        result = await self._request("POST", "/graphql", body=self.update_body(merge))
        require(
            result is not None
            and not result.get("errors")
            and result.get("data") == {"updateRefs": {"clientMutationId": s.key}},
            "ref transaction outcome requires reconciliation",
        )
        if self.drop_ack:
            raise AcceptanceError(
                "fixture deliberately withheld the confirmed GraphQL acknowledgment"
            )
        return merge

    def prepared_oid(self) -> str:
        require(self.attempt_path is not None, "recovery requires the original attempt")
        assert self.attempt_path is not None
        require(self.attempt_path.is_file(), "recovery requires a prepared detached object")
        row = read_record(self.attempt_path)
        require(
            set(row) == {"key", "merge"} and row["key"] == self.scope.key, "attempt pin changed"
        )
        oid = sha(row["merge"])
        require(oid not in {ZERO, self.scope.head, self.scope.base}, "invalid prepared OID")
        return oid

    async def recover(self, expected: str) -> BranchUpdateReceipt | None:
        s = self.scope
        await self.authorize()
        oid = await self.ref(s.receipt_ref, missing=True)
        if oid is None:
            return None
        require(oid == expected, "receipt target mismatch")
        self.commit_pins.add(oid)
        row = await self.commit(oid)
        self.verify_tree(row, [s.head, s.base], s.tree)
        require(row.get("message") == s.stamp, "receipt scope stamp mismatch")
        return BranchUpdateReceipt("updated", s.base, REPO, s.number, s.head, s.key)

    async def cleanup_preflight(self, merge: str) -> dict[str, str | int]:
        """Read-only cleanup boundary. This harness does not close or delete."""
        s = self.scope
        require(await self.recover(merge) is not None, "cleanup requires a readable receipt")
        for attempt in range(CLEANUP_PR_READS):
            await self.confirm_cleanup_refs(merge)
            row = await self.pull(merge, s.head)
            if row["head"]["sha"] == merge:
                await self.confirm_cleanup_refs(merge)
                break
            if attempt + 1 < CLEANUP_PR_READS:
                await asyncio.sleep(CLEANUP_PR_DELAY)
        else:
            raise AcceptanceError("fixture PR metadata still reports the original head")
        return {
            "pr": s.number,
            "head_ref": s.head_ref,
            "expected_head": merge,
            "retain_receipt": s.receipt_ref,
        }

    async def confirm_cleanup_refs(self, merge: str) -> None:
        s = self.scope
        for ref, oid in ((s.base_ref, s.base), (s.head_ref, merge)):
            require(await self.ref(ref) == oid, "cleanup requires unchanged exact refs")

    async def update_branch(
        self,
        *,
        repository: str,
        number: int,
        action_key: str,
        expected_head_sha: str,
        expected_main_sha: str | None,
        recovery_only: bool = False,
    ) -> BranchUpdateReceipt | None:
        s = self.scope
        require(
            (repository, number, action_key, expected_head_sha) == (REPO, s.number, s.key, s.head)
            and expected_main_sha == (None if recovery_only else s.base),
            "runtime pins do not match reviewed fixture scope",
        )
        if recovery_only:
            return await self.recover(self.prepared_oid())
        require(self.allow_writes, "restarted runtime is read-only")
        result = await self.apply()
        confirmed = await self.recover(result)
        require(confirmed is not None, "successful response has no readable receipt")
        return confirmed

    async def merge(self, **kwargs: Any) -> bool:
        raise AcceptanceError("native merge is outside this harness")


def exact_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate fixture JSON keys")
    return obj


def scope_from_json(raw: bytes) -> Scope:
    require(0 < len(raw) <= 4096, "atomic scope exceeds the input bound or is empty")
    value: Any = json.loads(raw, object_pairs_hook=exact_object)
    require(
        isinstance(value, dict)
        and set(value) == {field.name for field in fields(Scope)}
        and isinstance(value["default"], str),
        "atomic scope fields differ from the reviewed interface",
    )
    return Scope(**value)


def check_dispatch(phase: str, source: str, env: Mapping[str, str]) -> None:
    require(
        sha(source) != ZERO
        and env.get("GITHUB_SERVER_URL") == "https://github.com"
        and env.get("GITHUB_REPOSITORY") == SOURCE_REPO
        and env.get("GITHUB_REF") == "refs/heads/main"
        and env.get("GITHUB_SHA") == source
        and env.get("GITHUB_WORKFLOW_REF") == f"{SOURCE_REPO}/{WORKFLOW_PATH}@refs/heads/main"
        and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and env.get("GITHUB_ACTOR") == env.get("GITHUB_TRIGGERING_ACTOR") == OWNER
        and env.get("GITHUB_RUN_ATTEMPT") == "1"
        and re.fullmatch(r"[1-9][0-9]*", env.get("GITHUB_RUN_ID", "")),
        "atomic fixture requires the owner and first dispatch attempt on reviewed main",
    )
    modes = {
        "preflight": ("atomic-preflight", "false"),
        "submit": ("atomic-acceptance", "true"),
        "observe": ("atomic-acceptance", "true"),
    }
    require(
        (env.get("FIXTURE_PHASE"), env.get("FIXTURE_WRITES_AUTHORIZED")) == modes[phase],
        "atomic fixture phase or write approval differs from the dispatch",
    )
    require(
        not {"FIXTURE_PAT", "PLOTROOM_GITHUB_FIXTURE_GITHUB_TOKEN", TOKEN_ENV}.intersection(env),
        "fixture credential environment override is set",
    )


async def execute(
    phase: str, root: Path, source: str, scope: Scope, client: httpx.AsyncClient
) -> None:
    if phase == "preflight":
        proof = await Wire(scope, client).preflight()
        note("atomic-preflight", source=source, pr=scope.number, receipt=scope.receipt_ref, **proof)
        return

    state = root / "state"
    first = phase == "submit"
    if first:
        state.mkdir(mode=0o700)
    wire = Wire(
        scope, client, allow_writes=first, attempt_path=state / "prepared.json", drop_ack=first
    )
    if not first:
        # Validate the write pin before the runtime can finalize the action.
        wire.prepared_oid()
    turn = await run_fixture_turn(scope, state, wire, first=first)
    if first:
        if not wire.submitted and wire.pre_submission_error is not None:
            raise wire.pre_submission_error
        merge = wire.prepared_oid()
        require(
            wire.submitted and turn == Turn(updated=0, pending=True, reconciliation=True),
            "atomic submit did not reach the expected reconciliation state",
        )
        note(
            "atomic-reconcile",
            pr=scope.number,
            head=scope.head,
            base=scope.base,
            prepared=merge,
            receipt=scope.receipt_ref,
        )
        return
    require(
        turn == Turn(updated=1, pending=False, reconciliation=False),
        "atomic receipt could not reconcile exactly one update",
    )
    pins = await wire.cleanup_preflight(wire.prepared_oid())
    note("atomic-observed", source=source, base=scope.base, **pins)


async def run(phase: str, root: Path, source: str) -> None:
    require_private(root, True)
    token_path = root / "github-token"
    scope_path = root / "atomic-scope.json"
    require_private(token_path, False)
    require_private(scope_path, False)
    with scope_path.open("rb") as file:
        scope = scope_from_json(file.read(4097))
    with token_path.open("r", encoding="utf-8") as file:
        token = file.read(1024).strip()
    require(
        re.fullmatch(r"github_pat_[A-Za-z0-9_]+", token) and len(token) < 1024,
        "scoped fine-grained token required",
    )
    async with (
        asyncio.timeout(60),
        httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            follow_redirects=False,
            trust_env=False,
        ) as client,
    ):
        await execute(phase, root, source, scope, client)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("preflight", "submit", "observe"))
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        check_dispatch(args.phase, args.source, os.environ)
        asyncio.run(run(args.phase, args.directory, args.source))
    except AcceptanceError as exc:
        note("atomic-fixture-stopped", phase=args.phase, reason=str(exc))
        return 1
    except (TimeoutError, OSError, KeyError, ValueError, TypeError, RuntimeError) as exc:
        note("atomic-fixture-stopped", phase=args.phase, reason=type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
