"""``POST /webhooks/github``: verify a signed delivery and wake the matching projects' pollers.

A delivery is a hint, never a fact (AD-19). The receiver authenticates the raw body with
HMAC-SHA256 against every configured key before decoding anything, routes it to the projects
whose key verified and whose repository it names, and offers each a bounded, coalesced set of
targets. The project's own poller turns those into GitHub reads. Every answer that is not an
error is an empty body, so an unknown repository, a repository with no matching key and an
eligible one look the same.

The body, the signature and the secrets never reach a log, a response or a record.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from plotroom._secret_file import read_secret_file
from plotroom.adapters.github.wake import (
    ABSORBED,
    CHECKS,
    DEPLOYMENT,
    DROPPED,
    DUPLICATE,
    ISSUES,
    MAIN,
    PULL,
    QUEUED,
    REPOSITORY_WIDE,
    REVIEWS,
    STATUS,
    WakeCounters,
    WakeQueue,
    WakeTarget,
)
from plotroom.core.github import valid_git_sha
from plotroom.ports.secrets import SecretResolver

log = logging.getLogger("plotroom.github.webhook")

WEBHOOK_PATH = "/webhooks/github"
MAX_BODY = 2 * 1024 * 1024
FIRST_RETRY_SECONDS = 30.0
MAX_RETRY_SECONDS = 300.0
SUPPORTED_EVENTS = frozenset(
    {
        "pull_request",
        "pull_request_review",
        "pull_request_review_comment",
        "pull_request_review_thread",
        "check_run",
        "check_suite",
        "status",
        "workflow_run",
        "push",
        "issues",
        "issue_comment",
        "label",
        "deployment",
        "deployment_status",
    }
)
_SIGNATURE = re.compile(r"sha256=([0-9a-fA-F]{64})")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

type Scope = Mapping[str, Any]
type Message = Mapping[str, Any]
type Receive = Callable[[], Awaitable[Message]]
type Send = Callable[[dict[str, Any]], Awaitable[None]]


def webhook_secret_name(project_id: str) -> str:
    return f"PLOTROOM_{project_id.upper().replace('-', '_')}_GITHUB_WEBHOOK_SECRET"


# --- keys -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class WebhookKeySource:
    """Where one project's signing secret comes from: exactly one of the three."""

    env: str | None = None
    file: Path | None = None
    reference: str | None = None
    resolver: SecretResolver | None = None

    def describe(self) -> str:
        if self.env is not None:
            return f"environment variable {self.env}"
        if self.file is not None:
            return "webhook_secret_file"
        return "webhook_secret_ref"


class WebhookKeys:
    """Each project's signing key, resolved by a background task, never by a request.

    The receiver reads only what has resolved; a project whose key has not resolved fails
    closed (none of its deliveries verify) while its interval polling goes on.
    """

    def __init__(
        self,
        sources: Mapping[str, WebhookKeySource],
        environment: Mapping[str, str],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.sources = dict(sources)
        self._environment = environment
        self._sleep = sleep
        self._keys: dict[str, bytes] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.sources)

    def resolved(self) -> Mapping[str, bytes]:
        return self._keys

    async def _read(self, source: WebhookKeySource) -> str:
        if source.env is not None:
            return self._environment.get(source.env, "")
        if source.file is not None:
            return await read_secret_file(source.file)
        assert source.reference is not None
        assert source.resolver is not None
        return await source.resolver.resolve(source.reference)

    async def resolve(self, project_id: str) -> None:
        """Resolve the project's key, retrying with backoff until it does."""
        source = self.sources[project_id]
        delay = FIRST_RETRY_SECONDS
        extra = {"project": project_id, "source": source.describe()}
        while True:
            cause = "it is empty"
            try:
                value = (await self._read(source)).strip()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # a resolver's failure never carries the secret
                value, cause = "", type(exc).__name__
            if value:  # an empty key would verify any body signed with an empty key
                self._keys[project_id] = value.encode()
                log.info("GitHub webhook signing key resolved", extra=extra)
                return
            log.warning(
                "GitHub webhook signing key could not be resolved (%s); its deliveries are "
                "refused until it is, and interval polling goes on. Retrying in %d s",
                cause,
                delay,
                extra=extra,
            )
            await self._sleep(delay)
            delay = min(delay * 2, MAX_RETRY_SECONDS)


# --- classification -------------------------------------------------------------------------


def _object(value: Any) -> dict[str, Any]:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _number(value: Any) -> str | None:
    return str(value) if type(value) is int and 0 < value <= 2**63 - 1 else None


def _sha(value: Any) -> str | None:
    return value if valid_git_sha(value) else None


def _with(kind: str, key: str | None) -> tuple[WakeTarget, ...]:
    """The target, or the repository-wide cycle when the identifier is missing or invalid."""
    return (WakeTarget(kind, key),) if key is not None else (REPOSITORY_WIDE,)


def classify(
    event: str, payload: Mapping[str, Any], default_branch: str | None
) -> tuple[WakeTarget, ...]:
    """The refresh targets a verified delivery asks for. Only validated identifiers select reads;
    what is read is decided by the GitHub API, never by the payload."""
    if event == "pull_request":
        return _with(PULL, _number(_object(payload.get("pull_request")).get("number")))
    if event in (
        "pull_request_review",
        "pull_request_review_comment",
        "pull_request_review_thread",
    ):
        return _with(REVIEWS, _number(_object(payload.get("pull_request")).get("number")))
    if event in ("check_run", "check_suite"):
        return _with(CHECKS, _sha(_object(payload.get(event)).get("head_sha")))
    if event == "status":
        return _with(STATUS, _sha(payload.get("sha")))
    if event == "workflow_run":
        run = _object(payload.get("workflow_run"))
        sha = _sha(run.get("head_sha"))
        if sha is None:
            return (REPOSITORY_WIDE,)
        branch = run.get("head_branch")
        if default_branch is None or branch == default_branch:
            return (WakeTarget(MAIN), WakeTarget(CHECKS, sha))
        return (WakeTarget(CHECKS, sha),)
    if event == "push":
        ref = payload.get("ref")
        if not isinstance(ref, str) or not ref.startswith("refs/heads/"):
            return ()  # a tag push, or no branch at all
        branch = ref.removeprefix("refs/heads/")
        stated = _object(payload.get("repository")).get("default_branch")
        if default_branch is None or stated != default_branch or branch == default_branch:
            return (WakeTarget(MAIN),)  # re-read GitHub to settle the default branch
        return ()  # a confirmed nondefault branch
    if event == "issues":
        return (WakeTarget(ISSUES),)
    if event == "issue_comment":
        if "pull_request" in _object(payload.get("issue")):
            return (REPOSITORY_WIDE,)  # a PR conversation comment has no comment projection
        return (WakeTarget(ISSUES),)
    if event == "label":
        return (REPOSITORY_WIDE,)
    if event in ("deployment", "deployment_status"):
        return _with(DEPLOYMENT, _number(_object(payload.get("deployment")).get("id")))
    return ()


# --- receiver -------------------------------------------------------------------------------


@dataclass(frozen=True)
class WebhookProject:
    repository: str  # lowercase owner/name
    queue: WakeQueue


def _headers(scope: Scope, name: bytes) -> list[bytes]:
    return [value for key, value in scope.get("headers", ()) if key.lower() == name]


def _one(scope: Scope, name: bytes) -> str | None:
    values = _headers(scope, name)
    if len(values) != 1:
        return None
    try:
        return values[0].decode("ascii")
    except UnicodeDecodeError:
        return None


async def _respond(send: Send, status: int, headers: tuple[tuple[bytes, bytes], ...] = ()) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-length", b"0"), *headers],
        }
    )
    await send({"type": "http.response.body", "body": b""})


class _TooLarge(Exception):
    pass


class _Disconnected(Exception):
    pass


async def _bounded_body(receive: Receive, limit: int) -> bytes:
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise _Disconnected
        if message["type"] != "http.request":
            continue
        body.extend(message.get("body", b""))
        if len(body) > limit:
            raise _TooLarge
        if not message.get("more_body", False):
            return bytes(body)


class GitHubWebhookReceiver:
    """The ASGI app behind the exact webhook path (the host check runs before it)."""

    def __init__(
        self,
        keys: WebhookKeys,
        projects: Mapping[str, WebhookProject],
        counters: WakeCounters,
        *,
        max_body: int = MAX_BODY,
    ) -> None:
        self._keys = keys
        self._projects = dict(projects)
        self.counters = counters
        self._max_body = max_body

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.counters.received += 1
        event = _one(scope, b"x-github-event")
        label = event if event in SUPPORTED_EVENTS or event == "ping" else "other"
        delivery = (_one(scope, b"x-github-delivery") or "").lower()
        delivery_id = delivery if _UUID.fullmatch(delivery) else None
        try:
            status, outcome = await self._handle(scope, receive, event, delivery_id)
        except _Disconnected:
            status, outcome = None, "disconnected"
        if status in (401, 413):
            self.counters.rejected += 1
        log.info(
            "GitHub webhook delivery %s",
            outcome,
            extra={
                "event": label,
                "delivery": delivery_id,
                "outcome": outcome,
                **self.counters.render(),
            },
        )
        if status is not None:
            allow = ((b"allow", b"POST"),) if status == 405 else ()
            await _respond(send, status, allow)

    async def _handle(
        self, scope: Scope, receive: Receive, event: str | None, delivery_id: str | None
    ) -> tuple[int, str]:
        if scope.get("method") != "POST":
            return 405, "method_not_allowed"
        signatures = _headers(scope, b"x-hub-signature-256")
        match = (
            _SIGNATURE.fullmatch(signatures[0].decode("latin-1")) if len(signatures) == 1 else None
        )
        if match is None:
            return 401, "bad_signature_header"  # the body is never read
        signature = bytes.fromhex(match.group(1))
        declared = _headers(scope, b"content-length")
        if any(value.isdigit() and int(value) > self._max_body for value in declared):
            return 413, "too_large"
        try:
            body = await _bounded_body(receive, self._max_body)
        except _TooLarge:
            return 413, "too_large"
        verified: list[str] = []
        for project_id, key in tuple(self._keys.resolved().items()):
            digest = hmac.new(key, body, hashlib.sha256).digest()
            if hmac.compare_digest(digest, signature):  # every key, no early exit
                verified.append(project_id)
        if not verified:
            return 401, "bad_signature"
        self.counters.verified += 1
        if event == "ping":
            return 200, "ping"
        if event not in SUPPORTED_EVENTS:
            return 202, "ignored_event"
        try:
            parsed: Any = json.loads(body)
        except ValueError, RecursionError:
            return 400, "malformed"
        if not isinstance(parsed, dict):
            return 400, "malformed"
        payload = cast("dict[str, Any]", parsed)
        name = _object(payload.get("repository")).get("full_name")
        repository = name.lower() if isinstance(name, str) else None
        eligible = [
            project
            for project_id in verified
            if (project := self._projects.get(project_id)) is not None
            and project.repository == repository
        ]
        if not eligible:
            return 202, "unmatched"
        if delivery_id is None:
            return 202, "no_delivery_id"
        outcomes: set[str] = set()
        for project in eligible:
            targets = classify(event, payload, project.queue.default_branch)
            outcomes.add(project.queue.offer(delivery_id, targets))
        for outcome in (QUEUED, ABSORBED, DUPLICATE, DROPPED):
            if outcome in outcomes:
                return 202, outcome
        return 202, "ignored"
