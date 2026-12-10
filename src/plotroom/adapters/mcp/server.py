"""The MCP tool surface on stateless streamable HTTP (AD-7)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Annotated, Any, Literal
from urllib.parse import unquote

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, InputRequiredResult, TextContent
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from plotroom.adapters.mcp.checkout import read_report
from plotroom.adapters.mcp.proxy import DIRECTORY_HEADER
from plotroom.core.clerk_import import PullImportRow, SkipImportRow, TriggerImportRow
from plotroom.core.envelope import err, ok
from plotroom.core.events import LedgerError
from plotroom.core.lane_binding import SessionCheckout
from plotroom.core.ledger import Ledger
from plotroom.core.outbox import lease_request_id
from plotroom.core.roles import OBSERVER, Identity, within_binding
from plotroom.core.snapshot import (
    DEFAULT_SNAPSHOT_BUDGET,
    LOG_STARTS,
    render_acknowledged,
    render_claims,
    render_job_log,
    render_next,
    render_pulls,
    render_search,
    render_snapshot,
)
from plotroom.ports.search import DEFAULT_SEARCH_LIMIT
from plotroom.ports.session_reader import SessionEvent
from plotroom.ports.work_items import WorkItemSource

_NEXT_PAGE_SIZE = 64
WEBHOOK_PATH = "/webhooks/github"
_OBSERVER_TOOLS = frozenset(
    {
        "asks",
        "budget_status",
        "ci_log",
        "claims",
        "decisions",
        "goal",
        "merge_gate",
        "next",
        "overlaps",
        "pr_ci",
        "prs",
        "search",
        "snapshot",
        "triggers",
        "wait",
    }
)

type Authenticate = Callable[[str], Awaitable[Identity | None]]
type Backup = Callable[[str], Awaitable[str]]


class ReadyChecklistEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    step: str
    owner: str
    ref: str


class GitHubDecisionCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["github_comment"]
    repository: str
    issue: int
    comment_id: int


class ChatDecisionCitation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["chat"]
    ref: str


DecisionCitation = Annotated[
    GitHubDecisionCitation | ChatDecisionCitation, Field(discriminator="kind")
]


@dataclass(frozen=True)
class ProjectRequest:
    identity: Identity
    ledger: Ledger | None
    checkout: SessionCheckout | None = None  # what the caller's proxy reported, if anything


def _allowed_host(host: str, patterns: Sequence[str]) -> bool:
    if host in patterns:
        return bool(host)
    for pattern in patterns:
        if pattern.endswith(":*") and host.startswith(pattern[:-1]):
            port = host[len(pattern) - 1 :]
            if port.isascii() and port.isdecimal() and len(port) <= 5 and 0 < int(port) <= 65535:
                return True
    return False


def _outside_binding(binding: str, directory: str | None) -> Response:
    """The refusal names the binding, never the token. The proxy relays ``error`` to the client."""
    where = (
        "the caller reported no working directory"
        if not directory
        else "the caller's working directory is outside it"
    )
    # ASCII escapes keep a binding with non-UTF-8 bytes encodable.
    body = json.dumps({"error": f"this token is bound to {binding} and {where}"})
    return Response(body, status_code=403, media_type="application/json")


class _AccessMiddleware:
    """Check the request's address and target project before the MCP SDK sees its body."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        projects: frozenset[str],
        ledgers: Mapping[str, Ledger],
        allowed_hosts: Sequence[str],
        authenticate: Authenticate,
        webhook: ASGIApp | None = None,
    ) -> None:
        self._app = app
        self._projects = projects
        self._ledgers = ledgers
        self._allowed_hosts = allowed_hosts
        self._authenticate = authenticate
        self._webhook = webhook

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            hosts = headers.getlist("host")
            if len(hosts) != 1 or not _allowed_host(hosts[0], self._allowed_hosts):
                await Response(status_code=421)(scope, receive, send)
                return
            path = scope["path"]
            if path == WEBHOOK_PATH:
                # The delivery's own signature is its only credential; it never reaches the tool
                # surface or the backup route, and no bearer is asked for. Disabled: 404.
                if self._webhook is None:
                    await Response(status_code=404)(scope, receive, send)
                else:
                    await self._webhook(scope, receive, send)
                return
            if scope["method"] in ("GET", "HEAD") and (
                path in ("/healthz", "/readyz")
                or (path.startswith("/readyz/") and "/" not in path[len("/readyz/") :])
            ):
                await self._app(scope, receive, send)
                return
            authorization = headers.getlist("authorization")
            identity = None
            if len(authorization) == 1:
                scheme, _, bearer = authorization[0].partition(" ")
                if scheme.lower() == "bearer" and bearer:
                    identity = await self._authenticate(bearer.lstrip(" "))
            if identity is None or identity.project_id not in self._projects:
                await Response(status_code=401)(scope, receive, send)
                return
            if identity.binding is not None:
                reported = headers.getlist(DIRECTORY_HEADER)
                directory = (
                    unquote(reported[0], errors="surrogateescape") if len(reported) == 1 else None
                )
                # Resolving symlinks touches the filesystem, so it runs off the event loop.
                if not await asyncio.to_thread(within_binding, identity.binding, directory):
                    await _outside_binding(identity.binding, directory)(scope, receive, send)
                    return
            scope.setdefault("state", {})["plotroom"] = ProjectRequest(
                identity, self._ledgers.get(identity.project_id), read_report(headers)
            )
        await self._app(scope, receive, send)


def _project_request(ctx: Context[Any, Request]) -> ProjectRequest:
    request = ctx.request_context.request
    if request is None:
        raise RuntimeError("MCP tool called without an HTTP request")
    caller: ProjectRequest = request.state.plotroom
    return caller


class _ToolServer(MCPServer[None]):
    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[None, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        # The allowlist guards dispatch, including handlers that do not use the command registry.
        if (
            name not in _OBSERVER_TOOLS
            and context is not None
            and _project_request(context).identity.role == OBSERVER
        ):
            refusal = err("forbidden", f"role 'observer' may not call {name}")
            return CallToolResult(
                content=[TextContent(type="text", text=json.dumps(refusal, indent=2))],
                structured_content=refusal,
            )
        return await super().call_tool(name, arguments, context)


def _private_local_request(ctx: Context[Any, Request]) -> bool:
    request = ctx.request_context.request
    if request is None:
        return False
    # Uvicorn supplies the Unix socket path and no port for the private listener.
    address = request.scope.get("server")
    return address is not None and address[1] is None and address[0].startswith("/")


async def execute_command(
    ctx: Context[Any, Request], command: str, request_id: str, args: dict[str, Any]
) -> dict[str, Any]:
    """Run a tool's command as the authenticated role on the authenticated project's ledger."""
    caller = _project_request(ctx)
    if caller.ledger is None:
        return err("unavailable", "the project ledger is unavailable")
    try:
        result = await caller.ledger.execute(
            caller.identity.role, command, request_id, args, checkout=caller.checkout
        )
    except LedgerError as exc:
        return err(exc.code, exc.message)
    return ok(result.result)


def build_app(
    project_ids: tuple[str, ...],
    allowed_hosts: Sequence[str],
    *,
    ledgers: Mapping[str, Ledger],
    authenticate: Authenticate,
    backup: Backup | None = None,
    bridge_enabled: bool = False,
    work_item_sources: Mapping[str, WorkItemSource] | None = None,
    unavailable: str | None = None,
    snapshot_budget: int = DEFAULT_SNAPSHOT_BUDGET,
    next_budget: int = DEFAULT_SNAPSHOT_BUDGET,
    search_budget: int = DEFAULT_SNAPSHOT_BUDGET,
    webhook: ASGIApp | None = None,
) -> Starlette:
    """The ASGI app serving the tool set at ``/mcp``.

    ``unavailable`` is set when the server is up but cannot honor calls (SQLite below the floor);
    every tool then answers ``unavailable``. ``webhook`` serves ``POST /webhooks/github`` after
    the host check; without it that path answers 404.
    """
    server = _ToolServer("plotroom")

    def board_access(ctx: Context[Any, Request]) -> ProjectRequest:
        caller = _project_request(ctx)
        if unavailable is not None:
            raise LedgerError("unavailable", unavailable)
        if caller.identity.role == "drain":
            raise LedgerError("forbidden", "the drain role may only use wait and outbox tools")
        return caller

    @server.tool()
    async def snapshot(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane_offset: int = 0,
        lane: str | None = None,
    ) -> dict[str, Any]:
        """Summarize the board, page through current lanes, or read a named lane in full."""
        try:
            caller = board_access(ctx)
            if lane_offset < 0:
                return err("invalid", "lane_offset must be nonnegative")
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            (
                (cursor, items, lanes, details),
                github,
                trigger_counts,
                claim_count,
                freeze_reason,
                github_error,
            ) = await caller.ledger.snapshot_observation(caller.identity.role, checklist_lane=lane)
            if lane is not None:
                for detail in details:
                    if detail.id == lane:
                        return ok(detail.render())
                return err("not_found", "current lane not found")
            return ok(
                render_snapshot(
                    caller.identity.project_id,
                    cursor,
                    items,
                    lanes,
                    snapshot_budget,
                    lane_details=details,
                    lane_offset=lane_offset,
                    github=github,
                    github_error=github_error,
                    claim_count=claim_count,
                    trigger_counts=trigger_counts,
                    freeze_reason=freeze_reason,
                )
            )
        except LedgerError as exc:
            return err(exc.code, exc.message)

    async def next_items(
        ctx: Context[Any, Request],
        offset: int = 0,
        item: str | None = None,
        kind: str | None = None,
    ) -> dict[str, Any]:
        """Page through visible next items in rank order, or read one open item in full.

        With kind (an item kind such as flake_candidate or merge_ready), page through items of
        that kind only; an unknown kind is refused with the list of item kinds.
        """
        try:
            caller = board_access(ctx)
            if not 0 <= offset <= 2**63 - 1:
                return err("invalid", "offset must be a nonnegative SQLite integer")
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            role = caller.identity.role
            if item is not None:
                if kind is not None:
                    return err("invalid", "pass item or kind, not both")
                entry = await caller.ledger.read_open_item(role, item)
                if entry is None:
                    return err("not_found", "open next item not found")
                return ok(asdict(entry))
            cursor, items = await caller.ledger.read_next(role, offset, _NEXT_PAGE_SIZE + 1, kind)
            return ok(
                render_next(
                    cursor,
                    items[:_NEXT_PAGE_SIZE],
                    offset,
                    next_budget,
                    has_more=len(items) > _NEXT_PAGE_SIZE,
                )
            )
        except LedgerError as exc:
            return err(exc.code, exc.message)

    server.tool(name="next")(next_items)

    @server.tool()
    async def search(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        text: str | None = None,
        kinds: list[str] | None = None,
        limit: int = DEFAULT_SEARCH_LIMIT,
        item_kind: str | None = None,
        since: str | None = None,
        before: str | None = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Find text in visible committed records, or search acknowledgments with item_kind.

        For acknowledged items, omit text and kinds. Supply since (inclusive) and before
        (exclusive) timestamps with timezones and page using next_offset. Use next for open items.
        """
        try:
            caller = board_access(ctx)
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            if item_kind is not None:
                if text is not None or kinds is not None:
                    return err("invalid", "item_kind cannot be combined with text or kinds")
                total, rows = await caller.ledger.search_acknowledged(
                    caller.identity.role, item_kind, since, before, offset, limit
                )
                return ok(render_acknowledged(rows, total, offset, search_budget))
            if text is None or since is not None or before is not None or offset != 0:
                return err("invalid", "provide text or item_kind; dates and offset need item_kind")
            page = await caller.ledger.search(
                text, None if kinds is None else tuple(kinds), limit, role=caller.identity.role
            )
            return ok(render_search(page, search_budget))
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def brief(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], work_item: str, worker: str
    ) -> dict[str, Any]:
        """Read a proposed lane brief filled from the ticket and current path claims."""
        try:
            caller = board_access(ctx)
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            source = (
                None
                if work_item_sources is None
                else work_item_sources.get(caller.identity.project_id)
            )
            text = await caller.ledger.brief(caller.identity.role, work_item, worker, source)
            return ok({"brief": text})
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def merge_gate(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        pr: int,
        expected_head_sha: str | None = None,
        expected_main_sha: str | None = None,
    ) -> dict[str, Any]:
        """Read the current merge readiness, checked head, and observation watermark for a PR."""
        try:
            caller = board_access(ctx)
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            verdict = await caller.ledger.merge_gate(
                caller.identity.role,
                pr,
                expected_head_sha=expected_head_sha,
                expected_main_sha=expected_main_sha,
            )
            return ok(asdict(verdict))
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def claims(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane: str | None = None,
        offset: int = 0,
        detail: bool = False,
    ) -> dict[str, Any]:
        """Page through visible claims. Use detail with a row's offset for its full reason."""
        try:
            caller = board_access(ctx)
            if not 0 <= offset <= 2**63 - 1:
                return err("invalid", "offset must be a nonnegative SQLite integer")
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            cursor, entries = await caller.ledger.read_claims(
                caller.identity.role, lane, offset, 1 if detail else _NEXT_PAGE_SIZE + 1
            )
            if detail:
                return ok({"cursor": cursor, "claims": [entry.render() for entry in entries]})
            return ok(
                render_claims(
                    cursor,
                    entries[:_NEXT_PAGE_SIZE],
                    offset,
                    next_budget,
                    has_more=len(entries) > _NEXT_PAGE_SIZE,
                )
            )
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def prs(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        state: str | None = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Page through the project's pull requests, newest first. state: open, closed or merged."""
        try:
            caller = board_access(ctx)
            if not 0 <= offset <= 2**63 - 1:
                return err("invalid", "offset must be a nonnegative SQLite integer")
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            cursor, pulls = await caller.ledger.read_pulls(
                caller.identity.role, state, offset, _NEXT_PAGE_SIZE + 1
            )
            return ok(
                render_pulls(
                    cursor,
                    pulls[:_NEXT_PAGE_SIZE],
                    offset,
                    next_budget,
                    has_more=len(pulls) > _NEXT_PAGE_SIZE,
                )
            )
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def pr_ci(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], pr: int
    ) -> dict[str, Any]:
        """Read a PR's CI state: each check's name, status and conclusion at its current head.

        A worker may read the PRs it owns (its lane's branch, or a branch no lane has whose changed
        paths it claims). When the worker is shared or holds several lanes, a session that reports
        its git checkout reads only the PRs of the lane its branch binds it to. A failed Actions
        job also gives its `job` id and whether its log is kept; read it with ci_log(job=...).
        Checks the merge gate ignores are marked `ignored`.
        """
        try:
            caller = board_access(ctx)
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            ci = await caller.ledger.read_pull_ci(
                caller.identity.role, pr, checkout=caller.checkout
            )
            return ok(ci.render())
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def ci_log(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], job: int, offset: int = 0, at: str = "start"
    ) -> dict[str, Any]:
        """Read a failing CI job's kept log: a red main job's, or a failed job of a pull request.

        A worker reads only a failed job of a PR pr_ci lets it read.

        Pages start at the log's first line or at `offset`. With at="failure" the page starts at
        the failing step's first error line, and at="step" at the failing step. Every page also
        gives step_offset and failure_offset when the log shows them, to page from there.
        A long log is kept from its end and from its first failure; a line such as
        "##[plotroom]lines 9-118 of the job log are not kept" marks what is missing, in the full
        log's line numbers, and every offset counts the lines that were kept.
        """
        try:
            caller = board_access(ctx)
            if not 0 <= offset <= 2**63 - 1:
                return err("invalid", "offset must be a nonnegative integer")
            if at not in LOG_STARTS:
                return err("invalid", "at must be start, step or failure")
            if at != "start" and offset:
                return err("invalid", "use either offset or at, not both")
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            log = await caller.ledger.read_job_log(
                caller.identity.role, job, checkout=caller.checkout
            )
            return ok(render_job_log(log, offset, next_budget, at=at))
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def overlaps(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        pr: int | None = None,
        lane: str | None = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Page through visible overlaps for one PR or lane. Use next(item=...) for full detail."""
        try:
            caller = board_access(ctx)
            if (lane is None) == (pr is None):
                return err("invalid", "provide exactly one of pr or lane")
            if pr is not None and not 0 < pr <= 2**63 - 1:
                return err("invalid", "pr must be a positive SQLite integer")
            if not 0 <= offset <= 2**63 - 1:
                return err("invalid", "offset must be a nonnegative SQLite integer")
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            cursor, items = await caller.ledger.read_overlaps(
                caller.identity.role, lane, pr, offset, _NEXT_PAGE_SIZE + 1
            )
            return ok(
                render_next(
                    cursor,
                    items[:_NEXT_PAGE_SIZE],
                    offset,
                    next_budget,
                    has_more=len(items) > _NEXT_PAGE_SIZE,
                )
            )
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def ingest(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        kind: str,
        session_id: str,
        body: str,
        lane: str | None = None,
        upstream_id: str | None = None,
        turn_index: int | None = None,
    ) -> dict[str, Any]:
        """Report a Claude turn or session message from an authenticated project session."""
        caller = _project_request(ctx)
        if caller.ledger is None:
            return err("unavailable", unavailable or "the project ledger is unavailable")
        report = SessionEvent(kind, session_id, body, upstream_id, turn_index)
        session_worker = caller.ledger.session_workers.get(session_id)
        try:
            result = await caller.ledger.ingest(
                caller.identity.role,
                report,
                lane=lane,
                session_worker=session_worker,
                checkout=caller.checkout,
            )
        except LedgerError as exc:
            return err(exc.code, exc.message)
        return ok({"event": result.event.id, "created": result.created})

    @server.tool()
    async def ack_kind(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], kind: str, request_id: str
    ) -> dict[str, Any]:
        """Acknowledge every open next item of one kind and return their IDs with the count."""
        if unavailable is not None:
            return err("unavailable", unavailable)
        return await execute_command(ctx, "ack_kind", request_id, {"kind": kind})

    @server.tool()
    async def ack(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        item: str,
        request_id: str,
        outcome: str | None = None,
    ) -> dict[str, Any]:
        """Acknowledge a next item."""
        args: dict[str, Any] = {"item": item}
        if outcome is not None:
            args["outcome"] = outcome
        if unavailable is not None:
            return err("unavailable", unavailable)
        return await execute_command(ctx, "ack", request_id, args)

    @server.tool()
    async def wait(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        cursor: int | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 - MCP tool argument
    ) -> dict[str, Any]:
        """Wait for the next visible board change, or return a cursor on timeout."""
        caller = _project_request(ctx)
        if caller.ledger is None:
            return err("unavailable", unavailable or "the project ledger is unavailable")

        async def progress(elapsed: float, total: float) -> None:
            await ctx.report_progress(elapsed, total, "Waiting for the next item")

        try:
            position, item = await caller.ledger.wait_for_item(
                caller.identity.role, cursor, timeout, progress
            )
        except LedgerError as exc:
            return err(exc.code, exc.message)
        return ok({"cursor": position, "item": item})

    @server.tool()
    async def lane_start(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane: str,
        worker: str,
        branch: str,
        work_items: list[str],
        request_id: str,
        branch_pattern: str | None = None,
    ) -> dict[str, Any]:
        """Start a lane with an optional case-sensitive branch glob for merge checks.

        A worker may hold several lanes when no branch could match the branch or glob of two.
        """
        args = {"lane": lane, "worker": worker, "branch": branch, "work_items": work_items}
        if branch_pattern is not None:
            args["branch_pattern"] = branch_pattern
        return await execute_command(
            ctx,
            "lane_start",
            request_id,
            args,
        )

    @server.tool()
    async def lane_update(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane: str,
        waiting_on: str | None,
        request_id: str,
    ) -> dict[str, Any]:
        """Report who the lane is waiting on. Pass null when it can continue."""
        return await execute_command(
            ctx,
            "lane_update",
            request_id,
            {"lane": lane, "waiting_on": waiting_on or ""},
        )

    @server.tool()
    async def lane_branch(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane: str,
        branch: str,
        request_id: str,
    ) -> dict[str, Any]:
        """Bind a lane with a branch_pattern to another branch that matches the pattern.

        Orchestrator only. A pending checklist on the old branch is invalidated."""
        return await execute_command(
            ctx, "lane_branch", request_id, {"lane": lane, "branch": branch}
        )

    @server.tool()
    async def lane_ready(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane: str,
        pr: int,
        head_sha: str,
        request_id: str,
        checklist: list[ReadyChecklistEntry] | None = None,
    ) -> dict[str, Any]:
        """Report the pull request and head ready for review with optional post-merge steps.

        A lane with a branch_pattern takes a PR on any branch the pattern matches, and is bound
        to that exact branch from then on. The pattern is cleared."""
        args: dict[str, Any] = {"lane": lane, "pr": pr, "head_sha": head_sha}
        if checklist is not None:
            args["checklist"] = [entry.model_dump() for entry in checklist]
        return await execute_command(ctx, "lane_ready", request_id, args)

    @server.tool()
    async def lane_archive(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane: str,
        request_id: str,
    ) -> dict[str, Any]:
        """Archive the lane and release its worker."""
        return await execute_command(ctx, "lane_archive", request_id, {"lane": lane})

    @server.tool()
    async def deploy_report(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane: str,
        environment: str,
        sha: str,
        state: str,
        request_id: str,
    ) -> dict[str, Any]:
        """Report a deployment status for the calling worker's lane."""
        return await execute_command(
            ctx,
            "deploy_report",
            request_id,
            {"lane": lane, "environment": environment, "sha": sha, "state": state},
        )

    @server.tool()
    async def clerk_import(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        triggers: list[TriggerImportRow],
        pulls: list[PullImportRow],
        skips: list[SkipImportRow],
        ledger_repository: str | None = None,
    ) -> dict[str, Any]:
        """Import typed clerk template rows over the private local listener."""
        if not _private_local_request(ctx):
            return err("forbidden", "clerk import requires the private local listener")
        args: dict[str, Any] = {"triggers": triggers, "pulls": pulls, "skips": skips}
        if ledger_repository is not None:
            args["ledger_repository"] = ledger_repository
        canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), allow_nan=False)
        request_id = "clerk-import:" + hashlib.sha256(canonical.encode()).hexdigest()
        return await execute_command(ctx, "clerk_import", request_id, args)

    @server.tool()
    async def checklist_import(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane: str,
        rows: list[ReadyChecklistEntry],
        request_id: str,
    ) -> dict[str, Any]:
        """Import checklist rows for the current projected PR of a lane."""
        if not _private_local_request(ctx):
            return err("forbidden", "checklist import requires the private local listener")
        return await execute_command(
            ctx,
            "checklist_import",
            request_id,
            {"lane": lane, "rows": [row.model_dump() for row in rows]},
        )

    @server.tool()
    async def checklist_done(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane: str,
        request_id: str,
        step: str | None = None,
        step_id: int | None = None,
        ref: str | None = None,
        follow_up_id: str | None = None,
    ) -> dict[str, Any]:
        """Complete a post-merge step. Use step or step_id for a PR checklist step, or
        follow_up_id for an independent step listed in snapshot(lane=...). Pass one selector.
        With no ref, use the declared ref.

        A PR checklist step can close before a poll sees the merge if GitHub confirms it.
        The result then carries "merge": "confirmed_live". Follow-ups require no GitHub read."""
        args: dict[str, Any] = {"lane": lane}
        if step is not None:
            args["step"] = step
        if step_id is not None:
            args["step_id"] = step_id
        if ref is not None:
            args["ref"] = ref
        if follow_up_id is not None:
            args["follow_up_id"] = follow_up_id
        return await execute_command(ctx, "checklist_done", request_id, args)

    @server.tool()
    async def checklist_move(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        lane: str,
        destination: str,
        request_id: str,
        step: str | None = None,
        step_id: int | None = None,
    ) -> dict[str, Any]:
        """Move an open PR checklist step from a merged lane to another live lane.

        Orchestrator only. Pass the exact step text or its step_id. The move closes the source
        step and returns the follow_up_id for the independent destination step.
        """
        args: dict[str, Any] = {"lane": lane, "destination": destination}
        if step is not None:
            args["step"] = step
        if step_id is not None:
            args["step_id"] = step_id
        return await execute_command(ctx, "checklist_move", request_id, args)

    @server.tool()
    async def freeze(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], reason: str, request_id: str
    ) -> dict[str, Any]:
        """Set this project's deploy window and give the reason shown by the merge gate."""
        return await execute_command(ctx, "freeze", request_id, {"reason": reason})

    @server.tool()
    async def unfreeze(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], request_id: str
    ) -> dict[str, Any]:
        """Clear this project's deploy window."""
        return await execute_command(ctx, "unfreeze", request_id, {})

    @server.tool()
    async def claim(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], lane: str, globs: list[str], reason: str, request_id: str
    ) -> dict[str, Any]:
        """Claim one or more paths for a lane and record the reason."""
        return await execute_command(
            ctx, "claim", request_id, {"lane": lane, "globs": globs, "reason": reason}
        )

    @server.tool()
    async def release(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], lane: str, globs: list[str], request_id: str
    ) -> dict[str, Any]:
        """Release the requested path claims for a lane."""
        return await execute_command(ctx, "release", request_id, {"lane": lane, "globs": globs})

    @server.tool()
    async def route(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], action_kind: str, lane: str, request_id: str
    ) -> dict[str, Any]:
        """Assign a lane to a hands-on action kind."""
        return await execute_command(
            ctx, "route", request_id, {"action_kind": action_kind, "lane": lane}
        )

    @server.tool()
    async def route_request(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], action_kind: str, request_id: str
    ) -> dict[str, Any]:
        """Return the assigned lane or raise a next item for the missing route."""
        return await execute_command(ctx, "route_request", request_id, {"action_kind": action_kind})

    @server.tool()
    async def budget_open(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        run: str,
        lane: str,
        cap_usd: StrictFloat,
        provider: str,
        key_scope: str,
        request_id: str,
    ) -> dict[str, Any]:
        """Register a run's spend cap and owning lane. Supply only the name of the key scope."""
        return await execute_command(
            ctx,
            "budget_open",
            request_id,
            {
                "run": run,
                "lane": lane,
                "cap_usd": cap_usd,
                "provider": provider,
                "key_scope": key_scope,
            },
        )

    @server.tool()
    async def budget_status(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], run: str | None = None
    ) -> dict[str, Any]:
        """Show current cumulative spend against caps, optionally for one run."""
        try:
            caller = board_access(ctx)
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            return ok({"budgets": await caller.ledger.budget_status(caller.identity.role, run)})
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def run_report(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], lane: str, run_id: str, state: str, request_id: str
    ) -> dict[str, Any]:
        """Record an observation of a run owned by the calling worker's lane."""
        return await execute_command(
            ctx, "run_report", request_id, {"lane": lane, "run_id": run_id, "state": state}
        )

    @server.tool()
    async def decide(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        who: str,
        exact_words: str,
        where_ref: DecisionCitation,
        governs: list[str],
        settles: list[str],
        request_id: str,
    ) -> dict[str, Any]:
        """Record the human's verbatim decision and the tickets and asks it applies to.

        Cite a projected comment with kind github_comment, repository, issue, and comment_id.
        Cite a chat source with kind chat and its opaque ref.
        """
        return await execute_command(
            ctx,
            "decide",
            request_id,
            {
                "who": who,
                "exact_words": exact_words,
                "where_ref": where_ref.model_dump(),
                "governs": governs,
                "settles": settles,
            },
        )

    @server.tool()
    async def decisions(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], governs: str | None = None
    ) -> dict[str, Any]:
        """List recorded decisions, optionally filtered by one exact governed ticket reference."""
        try:
            caller = board_access(ctx)
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            return ok(
                {"decisions": await caller.ledger.list_decisions(caller.identity.role, governs)}
            )
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def ask(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        issue: StrictInt,
        text: str,
        options: list[str],
        comment_id: StrictInt,
        request_id: str,
    ) -> dict[str, Any]:
        """Record an ask citing an existing projected comment on a GitHub issue."""
        return await execute_command(
            ctx,
            "ask",
            request_id,
            {"issue": issue, "text": text, "options": options, "comment_id": comment_id},
        )

    @server.tool()
    async def asks(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], stale_only: bool = False
    ) -> dict[str, Any]:
        """List recorded asks, optionally limiting results to active stale conditions."""
        try:
            caller = board_access(ctx)
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            return ok({"asks": await caller.ledger.list_asks(caller.identity.role, stale_only)})
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def goal_set(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], name: str, text: str, request_id: str
    ) -> dict[str, Any]:
        """Store a validated operator goal under the given name."""
        return await execute_command(ctx, "goal_set", request_id, {"name": name, "text": text})

    @server.tool()
    async def goal(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], name: str | None = None
    ) -> dict[str, Any]:
        """Evaluate a named goal or all stored goals and report every remaining issue."""
        try:
            caller = board_access(ctx)
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            return ok(await caller.ledger.goal(caller.identity.role, name))
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def trigger(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request],
        predicate: dict[str, Any],
        action: dict[str, Any],
        request_id: str,
        lane: str | None = None,
        mode: Literal["once", "every"] = "once",
        imported_fired: StrictBool = False,
    ) -> dict[str, Any]:
        """Register a once or every trigger. A predicate can be {"pr_merged":{"number":42}} or use
        branch_glob instead of number. all_of and any_of take arrays of predicates.
        Use {"checklist_empty":{"lane":"name"}} to react when the last active step closes.
        An action object names one of notify_orchestrator (text), send (worker, text),
        mark (lane, state), or propose_archive (lane). On the private local listener,
        imported_fired records a previously fired once trigger without delivering it.
        """
        args: dict[str, Any] = {"predicate": predicate, "action": action}
        if lane is not None:
            args["lane"] = lane
        if mode != "once":
            args["mode"] = mode
        if imported_fired:
            if not _private_local_request(ctx):
                return err("forbidden", "imported_fired requires the private local listener")
            args["imported_fired"] = True
        return await execute_command(ctx, "trigger", request_id, args)

    @server.tool()
    async def triggers(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], lane: str | None = None
    ) -> dict[str, Any]:
        """List trigger states and bindings, optionally for a single lane."""
        try:
            caller = board_access(ctx)
            if caller.ledger is None:
                raise LedgerError("unavailable", "the project ledger is unavailable")
            return ok({"triggers": await caller.ledger.list_triggers(caller.identity.role, lane)})
        except LedgerError as exc:
            return err(exc.code, exc.message)

    @server.tool()
    async def cancel(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], trigger_id: str, request_id: str
    ) -> dict[str, Any]:
        """Cancel a trigger before it fires."""
        return await execute_command(ctx, "cancel", request_id, {"trigger_id": trigger_id})

    @server.tool()
    async def outbox_lease(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], request_id: str, consumer_id: str
    ) -> dict[str, Any]:
        """Lease the next Claude outbox message. Generate a UUIDv4 consumer ID per drain process.

        Use a fresh request ID for new work. A retry from the same consumer returns its original
        lease and expiry. Deliver only while the lease is current.
        """
        try:
            scoped_request = lease_request_id(consumer_id, request_id)
        except LedgerError as exc:
            return err(exc.code, exc.message)
        return await execute_command(ctx, "outbox_lease", scoped_request, {})

    @server.tool()
    async def outbox_done(  # pyright: ignore[reportUnusedFunction]
        ctx: Context[Any, Request], act_id: str, request_id: str
    ) -> dict[str, Any]:
        """Complete the current lease after delivery. Pass its opaque act_id."""
        return await execute_command(ctx, "outbox_done", request_id, {"act_id": act_id})

    if bridge_enabled:

        @server.tool()
        async def bridge_receive(  # pyright: ignore[reportUnusedFunction]
            ctx: Context[Any, Request], board: str, message_id: StrictInt, sender: str, body: str
        ) -> dict[str, Any]:
            """Commit a claimed Switchboard message before acknowledging it on the relay."""
            return await execute_command(
                ctx,
                "bridge_receive",
                f"{board}:{message_id}",
                {"board": board, "message_id": message_id, "sender": sender, "body": body},
            )

        @server.tool()
        async def bridge_lease(  # pyright: ignore[reportUnusedFunction]
            ctx: Context[Any, Request], request_id: str, consumer_id: str, board: str
        ) -> dict[str, Any]:
            """Claim the next pending Switchboard delivery for this bridge."""
            try:
                scoped = lease_request_id(consumer_id, request_id)
            except LedgerError as exc:
                return err(exc.code, exc.message)
            return await execute_command(ctx, "bridge_lease", f"{board}:{scoped}", {"board": board})

        @server.tool()
        async def bridge_done(  # pyright: ignore[reportUnusedFunction]
            ctx: Context[Any, Request], act_id: str
        ) -> dict[str, Any]:
            """Finish the current delivery lease after the relay accepts the send."""
            return await execute_command(ctx, "bridge_done", act_id, {"act_id": act_id})

    app = server.streamable_http_app(
        stateless_http=True,
        transport_security=TransportSecuritySettings(allowed_hosts=list(allowed_hosts)),
    )

    async def health(_request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def readiness(request: Request) -> Response:
        project = request.path_params.get("project")
        if project is not None and project not in project_ids:
            return JSONResponse({"status": "unknown_project"}, status_code=404)
        selected = project_ids if project is None else (str(project),)
        states = {
            name: "ready" if unavailable is None and name in ledgers else "unavailable"
            for name in selected
        }
        ready = bool(states) and all(state == "ready" for state in states.values())
        return JSONResponse(
            {"status": "ready" if ready else "unavailable", "projects": states},
            status_code=200 if ready else 503,
        )

    async def backup_project(request: Request) -> Response:
        if backup is None:
            return Response(status_code=404)
        caller: ProjectRequest = request.state.plotroom
        if caller.identity.role != "orchestrator":
            return Response(status_code=403)
        if caller.ledger is None:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        project = caller.identity.project_id
        expected = request.query_params.get("project")
        if expected is not None and expected != project:
            return Response(status_code=403)
        try:
            name = await backup(project)
        except LedgerError:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"project": project, "file": name}, status_code=201)

    app.routes.extend(
        [
            Route("/backup", backup_project, methods=["POST"]),
            Route("/healthz", health),
            Route("/readyz", readiness),
            Route("/readyz/{project}", readiness),
        ]
    )
    app.add_middleware(
        _AccessMiddleware,
        projects=frozenset(project_ids),
        ledgers=ledgers,
        allowed_hosts=allowed_hosts,
        authenticate=authenticate,
        webhook=webhook,
    )
    return app
