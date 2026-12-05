"""The stdio proxy behind ``plotroom connect --stdio`` (AD-7).

Except for the local ``session_worktree`` tool, it forwards JSON-RPC message bodies unchanged as
HTTP POSTs and derives the HTTP envelope from the message: the protocol-version, method and name
headers in the 2026 era, and the negotiated version after ``initialize`` in the handshake era. Calls
run concurrently and SSE responses are relayed as they arrive. Stdout carries protocol only; logs
go to stderr.
"""

from __future__ import annotations

import asyncio
import fcntl
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import stat
import struct
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Mapping
from contextlib import aclosing, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from threading import Thread
from typing import Any, BinaryIO, Protocol, cast
from urllib.parse import quote_from_bytes, urlsplit, urlunsplit

import httpx
from mcp.shared.inbound import (
    MCP_METHOD_HEADER,
    NAME_BEARING_METHODS,
    InboundLadderRejection,
    classify_inbound_request,
    encode_header_value,
)
from mcp_types import PROTOCOL_VERSION_META_KEY, CallToolRequestParams, CallToolResult, TextContent
from mcp_types.jsonrpc import JSONRPC_VERSION
from pydantic import ValidationError

from plotroom.adapters.mcp.checkout import (
    AncestorProcesses,
    ancestor_processes,
    report_headers,
    selected_checkout,
    session_checkout,
)
from plotroom.core.envelope import err, ok
from plotroom.core.lane_binding import SessionCheckout

log = logging.getLogger("plotroom.proxy")

JSONRPC_INTERNAL_ERROR = -32603
LISTEN_METHOD = "subscriptions/listen"  # 2026 era: a request whose stream ends only when canceled
DEFAULT_MAX_PENDING = 256
_PARTIAL_LINE_DRAIN_SECONDS = 1.0
_SELECTED_CHECKOUT_TIMEOUT = 2.0
_MAX_SELECTED_CHECKOUT_READS = 4
_BASE_HEADERS = {
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}
_BEARER = re.compile(r"[A-Za-z0-9._~+/-]+=*")
DIRECTORY_HEADER = "x-plotroom-cwd"  # read by the server's access check for a bound token
_WORKTREE_TOOL = {
    "name": "session_worktree",
    "description": (
        "Select this session's lane worktree on the machine running the proxy. "
        "Later calls report its current Git branch to the local Plotroom daemon."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"directory": {"type": "string", "description": "Absolute worktree path."}},
        "required": ["directory"],
    },
}


class UpstreamStartError(Exception):
    """The server the proxy fronts is not running and could not be started; the text says why."""


class _PeerStream(Protocol):
    def get_extra_info(self, info: str) -> socket.socket | None: ...

    async def aclose(self) -> None: ...


def _peer_pid(sock: socket.socket) -> int:
    if sys.platform == "darwin":
        # macOS sys/un.h: SOL_LOCAL = 0, LOCAL_PEERPID = 2. Python exports neither.
        return sock.getsockopt(0, 2)
    if sys.platform == "linux":
        credentials = struct.Struct("iII")  # struct ucred: pid, uid, gid
        return credentials.unpack(
            sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size)
        )[0]
    raise OSError("Unix socket peer PID verification is unavailable on this platform")


@dataclass(frozen=True)
class LocalEndpoint:
    """The lock owner's published endpoint, verified on each Unix connection before HTTP writes."""

    url: str
    host: str = field(compare=False)  # Readiness may choose another Host on the same listener.
    socket_path: str
    pid: int

    @asynccontextmanager
    async def stream(
        self, method: str, *, content: bytes | None = None, headers: Mapping[str, str] | None = None
    ) -> AsyncGenerator[httpx.Response]:
        verified = False

        async def verify(event: str, info: dict[str, Any]) -> None:
            nonlocal verified
            if event == "connection.connect_unix_socket.complete":
                peer = cast(_PeerStream, info["return_value"])
                try:
                    sock = peer.get_extra_info("socket")
                    verified = sock is not None and _peer_pid(sock) == self.pid
                except OSError:
                    verified = False
                if not verified:
                    await peer.aclose()
                    raise httpx.ConnectError("local daemon identity could not be verified")
            elif event == "http11.send_request_headers.started" and not verified:
                raise httpx.ConnectError("local daemon identity could not be verified")

        # One request per client. Use a fresh kernel peer check for readiness, dispatch, and retry.
        transport = httpx.AsyncHTTPTransport(uds=self.socket_path, trust_env=False)
        async with (
            httpx.AsyncClient(
                transport=transport, timeout=httpx.Timeout(10.0, read=None), trust_env=False
            ) as http,
            http.stream(
                method,
                self.url,
                content=content,
                headers={**(headers or {}), "host": self.host},
                extensions={"trace": verify},
            ) as response,
        ):
            yield response


type _Endpoint = str | LocalEndpoint


def envelope_headers(message: Mapping[str, Any], negotiated: str | None) -> dict[str, str]:
    """The HTTP headers for one outgoing message.

    A message whose ``params._meta`` carries a protocol version is in the 2026 era: the headers
    mirror it. Otherwise it is in the handshake era: ``initialize`` carries no version header, and
    every later message carries the version that ``initialize`` negotiated.
    """
    headers = dict(_BASE_HEADERS)
    params: Any = message.get("params")
    meta: Any = params.get("_meta") if isinstance(params, dict) else None  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
    version: Any = meta.get(PROTOCOL_VERSION_META_KEY) if isinstance(meta, dict) else None  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
    method = message.get("method")
    if isinstance(version, str) and isinstance(method, str):
        headers["mcp-protocol-version"] = version
        headers[MCP_METHOD_HEADER] = method
        name_key = NAME_BEARING_METHODS.get(method)
        if name_key is not None and isinstance(params, dict):
            name: Any = params.get(name_key)  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
            if isinstance(name, str):
                headers["mcp-name"] = encode_header_value(name)
    elif method != "initialize" and negotiated is not None:
        headers["mcp-protocol-version"] = negotiated
    return headers


def _error_response(request_id: Any, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": JSONRPC_INTERNAL_ERROR, "message": message},
    }


def _pipe_fd(stream: BinaryIO, *, anonymous_only: bool = False) -> int | None:
    try:
        fd = stream.fileno()
        info = os.fstat(fd)
        if stat.S_ISFIFO(info.st_mode) and (not anonymous_only or info.st_nlink == 0):
            return fd
        return None
    except OSError, ValueError:
        return None


def _input_fd(stream: BinaryIO) -> int | None:
    try:
        fd = stream.fileno()
        mode = os.fstat(fd).st_mode
        if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode) or os.isatty(fd):
            return fd
    except OSError, ValueError:
        pass
    return None


@contextmanager
def _nonblocking(fd: int) -> Generator[None]:
    # Do not share a changed status flag with the launcher while waiting for readiness.
    blocking = os.get_blocking(fd)
    if blocking:
        os.set_blocking(fd, False)
    try:
        yield
    finally:
        if blocking:
            os.set_blocking(fd, True)


class StdioProxy:
    """Relays newline-delimited JSON-RPC between a client's stdio and the daemon's HTTP endpoint."""

    def __init__(
        self,
        url: str,
        *,
        stdin: BinaryIO | None = None,
        stdout: BinaryIO | None = None,
        http: httpx.AsyncClient | None = None,
        max_pending: int = DEFAULT_MAX_PENDING,
        ensure: Callable[[], Awaitable[_Endpoint | None]] | None = None,
        bearer: str | None = None,
        current_endpoint: Callable[[], Awaitable[LocalEndpoint | None]] | None = None,
        directory: str | None = None,
        ancestors: AncestorProcesses = ancestor_processes,
        repository_root: str | None = None,
    ) -> None:
        if bearer is not None and not _BEARER.fullmatch(bearer):
            raise EndpointError("invalid bearer token")
        check_endpoint(url, credentialed=bearer is not None)
        self._target: _Endpoint = url
        self._bearer = bearer
        self._directory = directory  # an override; otherwise read afresh for each request
        self._ancestors = ancestors  # where the client may work, when the proxy does not
        self._repository_root = repository_root
        self._selected_worktree: str | None = None
        self._selected_checkout_slots = asyncio.BoundedSemaphore(_MAX_SELECTED_CHECKOUT_READS)
        self._shown_url = _display_url(url)
        self._max_pending = max_pending
        self._tasks: set[asyncio.Task[None]] = set()
        self._orphaned_writes: set[asyncio.Future[None]] = set()
        self._partial_write: asyncio.Future[None] | None = None
        self._stdin = stdin if stdin is not None else sys.stdin.buffer
        # Built-in process input has no earlier buffered reads. Injected streams retain readline().
        self._stdin_fd = _input_fd(self._stdin) if stdin is None else None
        self._input_ready = asyncio.Event()
        self._stdout = stdout if stdout is not None else sys.stdout.buffer
        self._stdout_fd = _pipe_fd(self._stdout) if stdout is None else None
        self._http = http
        self._https_bearer_transport: httpx.AsyncHTTPTransport | None = None
        if (
            http is None
            and ensure is None
            and bearer is not None
            and urlsplit(url).scheme == "https"
        ):
            try:
                # The transport reads the CA environment. Proxy discovery belongs to the client.
                self._https_bearer_transport = httpx.AsyncHTTPTransport(trust_env=True)
            except OSError as exc:
                raise EndpointError("cannot load configured HTTPS CA trust") from exc
        self._write_lock = asyncio.Lock()
        self._inflight: dict[Any, asyncio.Task[None]] = {}
        self._streams: set[asyncio.Task[None]] = set()
        self._gone = False
        self._negotiated: str | None = None
        self._ensure = ensure
        self._current_endpoint = current_endpoint
        self._starting: asyncio.Task[_Endpoint | None] | None = None
        self._ready = ensure is None

    async def _input_lines(self) -> AsyncGenerator[bytes]:
        fd = self._stdin_fd
        if fd is None:
            while not self._gone and (line := await asyncio.to_thread(self._stdin.readline)):
                yield line
            return

        loop = asyncio.get_running_loop()
        try:
            loop.add_reader(fd, self._input_ready.set)
            pending = bytearray()
            turn = asyncio.Event()

            async def let_forwarding_run() -> None:
                # Give forwarding tasks and their done callbacks a turn.
                loop.call_soon(turn.set)
                await turn.wait()
                turn.clear()

            while not self._gone:
                await self._input_ready.wait()
                self._input_ready.clear()
                if self._gone:
                    break
                try:
                    with _nonblocking(fd):
                        chunk = os.read(fd, 64 * 1024)
                except BlockingIOError:
                    continue
                if not chunk:
                    if pending:
                        await let_forwarding_run()
                        if not self._gone:
                            yield bytes(pending)  # readline also returns an unterminated line
                    break
                first, *rest = chunk.split(b"\n")
                pending.extend(first)
                if rest:
                    yield bytes(pending)
                    for line in rest[:-1]:
                        await let_forwarding_run()
                        if self._gone:
                            return
                        yield line
                    pending = bytearray(rest[-1])
        finally:
            loop.remove_reader(fd)

    async def run(self) -> None:
        """Drain in-flight calls on input EOF and abort them if stdout disconnects."""
        owned = self._http is None
        http = self._http or httpx.AsyncClient(
            transport=self._https_bearer_transport,
            timeout=httpx.Timeout(10.0, read=None),
            trust_env=self._bearer is None,
        )
        tasks = self._tasks
        # The selector reports an EOF/error on a pipe's write end when the peer closes it
        # (the same read-side watch used by asyncio's Unix write-pipe transport). On macOS a
        # named FIFO can signal readability while its reader is still open.
        loop = asyncio.get_running_loop()
        output_fd = _pipe_fd(self._stdout, anonymous_only=sys.platform == "darwin")
        if (
            output_fd is not None
            and fcntl.fcntl(output_fd, fcntl.F_GETFL) & os.O_ACCMODE != os.O_WRONLY
        ):
            output_fd = None  # a read/write FIFO can become readable from our own output

        def output_closed() -> None:
            assert output_fd is not None
            loop.remove_reader(output_fd)
            self._client_gone()

        try:
            if output_fd is not None:
                loop.add_reader(output_fd, output_closed)
            async with aclosing(self._input_lines()) as lines:
                async for line in lines:
                    body = line.strip()
                    if not body:
                        continue
                    try:
                        message: Any = json.loads(body)
                    except ValueError:  # bad JSON or invalid UTF-8
                        log.error("dropped a line that is not JSON")
                        continue
                    if not isinstance(message, dict):
                        log.error("dropped a message that is not a JSON object")
                        continue
                    if self._gone:
                        break
                    if self._over_limit(message):  # pyright: ignore[reportUnknownArgumentType]
                        self._reject_busy(message)  # pyright: ignore[reportUnknownArgumentType]
                        continue
                    task = self._dispatch(http, body, message)  # pyright: ignore[reportUnknownArgumentType]
                    if task is not None:
                        tasks.add(task)
                        task.add_done_callback(tasks.discard)
            # stdin closed: the client is shutting down. A listen stream has no end of its own, so
            # it would hold this process open forever; every other call may still be answered.
            for stream in self._streams:
                stream.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            if output_fd is not None:
                loop.remove_reader(output_fd)
            try:
                if self._stdout_fd is not None:
                    await self._finish_pipe_writes()
            finally:
                if owned:
                    await http.aclose()

    async def _finish_pipe_writes(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

        # After EOF, ordinary replies have drained. Drop unused canceled writes, but
        # let a line already on the wire finish if the reader is still consuming it.
        partial = self._partial_write
        for write in self._orphaned_writes:
            if write is not partial:
                write.cancel()
        if partial is not None and not self._gone:
            await asyncio.wait({partial}, timeout=_PARTIAL_LINE_DRAIN_SECONDS)
        for write in self._orphaned_writes:
            write.cancel()
        await asyncio.gather(*self._orphaned_writes, return_exceptions=True)

    def _over_limit(self, message: Mapping[str, Any]) -> bool:
        """Too much work is pending; a cancel still gets through, since it frees work."""
        return (
            message.get("method") != "notifications/cancelled"
            and len(self._tasks) + len(self._orphaned_writes) >= self._max_pending
        )

    def _reject_busy(self, message: Mapping[str, Any]) -> None:
        """Answer an over-limit request without waiting on stdout, which may be what is stuck."""
        request_id = message.get("id")
        log.error("too many pending requests; dropped one")
        answerable = (
            message.get("method") is not None and _valid_id(request_id) and request_id is not None
        )
        if answerable and len(self._tasks) + len(self._orphaned_writes) < 2 * self._max_pending:
            refusal = asyncio.ensure_future(
                self._emit(
                    _error_response(request_id, "plotroom proxy has too many pending requests")
                )
            )
            self._tasks.add(refusal)
            refusal.add_done_callback(self._tasks.discard)

    def _dispatch(
        self, http: httpx.AsyncClient, body: bytes, message: dict[str, Any]
    ) -> asyncio.Task[None] | None:
        method = message.get("method")
        request_id = message.get("id")
        if not _valid_id(request_id):
            log.error("dropped a message whose id is not a string or an integer")
            return None
        if method == "notifications/cancelled":
            # Stateless HTTP has no session to forward a cancel to; aborting the request's own
            # POST is the signal (a request the server already answered has nothing to cancel).
            params: Any = message.get("params")
            target: Any = params.get("requestId") if isinstance(params, dict) else None  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
            if target is not None and _valid_id(target) and (pending := self._inflight.get(target)):
                pending.cancel()
            return None
        if (local_reply := self._select_worktree(message)) is not None:
            task = asyncio.ensure_future(self._emit(local_reply))
        else:
            task = asyncio.ensure_future(
                self._forward(http, body, message, worktree=self._selected_worktree)
            )
        if method == LISTEN_METHOD:
            self._streams.add(task)
            task.add_done_callback(self._streams.discard)
        if method is not None and request_id is not None:
            self._inflight[request_id] = task

            def forget(done: asyncio.Task[None], rid: Any = request_id) -> None:
                if self._inflight.get(rid) is done:  # a reused id may already name a newer task
                    del self._inflight[rid]

            task.add_done_callback(forget)
        return task

    def _select_worktree(self, message: Mapping[str, Any]) -> dict[str, Any] | None:
        """Handle a local selection in input order, before another request can be dispatched."""
        params = message.get("params")
        request_id = message.get("id")
        if (
            message.get("method") != "tools/call"
            or message.get("jsonrpc") != JSONRPC_VERSION
            or request_id is None
            or not isinstance(params, dict)
            or cast("dict[str, Any]", params).get("name") != _WORKTREE_TOOL["name"]
            or self._bearer is None
            # Config-derived connections use the verified local socket once the daemon is ready.
            or (self._current_endpoint is None and not _is_local(self._target))
        ):
            return None
        metadata = cast("dict[str, Any]", params).get("_meta")
        if (
            isinstance(metadata, dict)
            and PROTOCOL_VERSION_META_KEY in metadata
            and isinstance(
                classify_inbound_request(
                    message, headers=envelope_headers(message, self._negotiated)
                ),
                InboundLadderRejection,
            )
        ):
            return None
        try:
            call = CallToolRequestParams.model_validate(params, strict=True)
        except ValidationError:
            return None
        if call.task is not None:
            return None
        directory = (call.arguments or {}).get("directory")
        valid = isinstance(directory, str) and os.path.isabs(directory) and "\0" not in directory
        if valid:
            self._selected_worktree = directory
            data = ok({"directory": directory})
        else:
            data = err("invalid", "directory must be an absolute filesystem path")
        result = CallToolResult(
            content=[TextContent(type="text", text=json.dumps(data))],
            structured_content=data,
            is_error=not valid,
        )
        return {
            "jsonrpc": JSONRPC_VERSION,
            "id": request_id,
            "result": result.model_dump(by_alias=True, exclude_none=True),
        }

    async def _ensure_ready(self) -> asyncio.Task[_Endpoint | None] | None:
        """Wait until the server is up, starting it once however many requests wait on it.

        A start that reports where the server listens (a daemon on a port of its own choosing) moves
        the proxy there. Returns the start this request relied on, so a refusal can tell whether
        that start is still the current one.
        """
        if self._ensure is None:
            return None
        if self._ready:
            previous = self._starting
            current = (
                self._target if self._current_endpoint is None else await self._current_endpoint()
            )
            if self._ready and current == self._target:
                return self._starting
            if self._starting is previous:
                self._ready = False
                self._starting = None
        starting = self._starting
        if (
            starting is None
            or starting.cancelled()
            or (starting.done() and starting.exception() is not None)
        ):
            starting = self._starting = asyncio.ensure_future(self._ensure())
        # Shielded: one canceled request must not abort the start the others are waiting on.
        target = await asyncio.shield(starting)
        if self._current_endpoint is not None and not isinstance(target, LocalEndpoint):
            raise UpstreamStartError("no verified local daemon endpoint is available")
        if target is not None:
            url = target.url if isinstance(target, LocalEndpoint) else target
            check_endpoint(url, credentialed=self._bearer is not None)
            self._target = target
            self._shown_url = _display_url(url)
        self._ready = True
        return starting

    async def _forward(
        self,
        http: httpx.AsyncClient,
        body: bytes,
        message: dict[str, Any],
        *,
        worktree: str | None,
        retried: bool = False,
    ) -> None:
        request_id = message.get("id")
        is_request = message.get("method") is not None and request_id is not None
        answered = False
        relied_on: asyncio.Task[_Endpoint | None] | None = None
        try:
            relied_on = await self._ensure_ready()
            headers = envelope_headers(message, self._negotiated)
            target = self._target
            credentialed_local = self._bearer is not None and _is_local(target)
            if self._bearer is not None:
                headers["authorization"] = f"Bearer {self._bearer}"
                # A bound token needs to know where its caller runs, and a shared one which
                # checkout. Only a local daemon is told: a remote endpoint does not share this
                # filesystem and learns nothing about it.
                if credentialed_local:
                    directory = (
                        self._directory if self._directory is not None else _working_directory()
                    )
                    if directory is not None:
                        headers[DIRECTORY_HEADER] = quote_from_bytes(
                            os.fsencode(directory), safe="/"
                        )
                    headers.update(await self._checkout_headers(directory, worktree))
            stream = (
                target.stream("POST", content=body, headers=headers)
                if isinstance(target, LocalEndpoint)
                else http.stream("POST", target, content=body, headers=headers)
            )
            async with stream as response:
                content_type = response.headers.get("content-type", "")
                advertise_worktree = (
                    credentialed_local
                    and response.is_success
                    and message.get("method") == "tools/list"
                )
                if "text/event-stream" in content_type:
                    async for payload in _sse_payloads(response):
                        relayed = await self._relay(payload, message, advertise_worktree)
                        answered = answered or (relayed and _answers(payload, request_id))
                    if is_request and not answered:
                        log.error("event stream ended without a response to request %s", request_id)
                        await self._emit(
                            _error_response(
                                request_id, "plotroom server ended the stream without a response"
                            )
                        )
                    return
                raw = await response.aread()
                if raw.strip() and await self._relay(raw.strip(), message, advertise_worktree):
                    return
                if is_request or response.status_code >= 400:  # a notification's 202 is expected
                    log.error("daemon answered HTTP %s with no JSON-RPC body", response.status_code)
                if is_request:
                    reason = _refusal(response.status_code, raw) or (
                        f"plotroom server answered HTTP {response.status_code} without a reply"
                    )
                    await self._emit(_error_response(request_id, reason))
        except asyncio.CancelledError:
            raise
        except BrokenPipeError:
            raise
        except UpstreamStartError as exc:
            log.error("plotroom is not running: %s", exc)
            if is_request:
                await self._emit(_error_response(request_id, f"plotroom is not running: {exc}"))
        except httpx.ConnectError as exc:
            if self._https_bearer_transport is not None and (cert_error := _certificate_error(exc)):
                detail = f"TLS certificate verification failed: {cert_error}"
                log.error("%s", detail)
                if is_request:
                    await self._emit(_error_response(request_id, detail))
                return
            if self._ensure is not None and not retried:
                # Refused before any byte was sent, so the daemon never saw it: start it and retry.
                # Several requests refused together share one restart: only the first one to get
                # here retires the start they all relied on.
                if self._starting is relied_on:
                    self._ready = False
                    self._starting = None
                await self._forward(http, body, message, worktree=worktree, retried=True)
                return
            log.error("cannot reach plotroom at %s: ConnectError", self._shown_url)
            if is_request:
                await self._emit(
                    _error_response(
                        request_id,
                        f"cannot reach plotroom at {self._shown_url}; run `plotroom serve`",
                    )
                )
        except httpx.HTTPError as exc:
            # the exception's text can repeat the full URL, so only its type is logged
            log.error("cannot reach plotroom at %s: %s", self._shown_url, type(exc).__name__)
            if is_request and not answered:  # a stream cut after its response needs no second one
                await self._emit(
                    _error_response(
                        request_id,
                        f"cannot reach plotroom at {self._shown_url}; run `plotroom serve`",
                    )
                )
        except Exception as exc:
            # e.g. a method name that cannot be an HTTP header: answer instead of leaving it hanging
            log.error("could not forward a message: %s", type(exc).__name__)
            if is_request and not answered:
                await self._emit(
                    _error_response(request_id, "the message cannot be forwarded to plotroom")
                )

    async def _checkout_headers(
        self, directory: str | None, worktree: str | None
    ) -> dict[str, str]:
        """The checkout the session works in, read afresh so a branch switch shows at once."""
        try:
            if worktree is None:
                checkout = await asyncio.to_thread(session_checkout, directory, self._ancestors)
            else:
                repository = (
                    self._repository_root if self._repository_root is not None else directory
                )
                checkout = await self._read_selected_checkout(worktree, repository)
            return report_headers(checkout)
        except Exception as exc:  # the call still goes; the daemon is told nothing could be read
            log.warning("could not read the session's checkout: %s", type(exc).__name__)
            return report_headers(SessionCheckout("unreadable"))

    async def _read_selected_checkout(
        self, worktree: str, repository: str | None
    ) -> SessionCheckout:
        """A named path can stall in the filesystem. Keep those reads away from stdio's executor."""
        loop = asyncio.get_running_loop()
        result: asyncio.Future[SessionCheckout | Exception] = loop.create_future()
        slots = self._selected_checkout_slots

        def finish(outcome: SessionCheckout | Exception) -> None:
            # A timed-out read holds its slot until the underlying filesystem call returns.
            slots.release()
            if not result.done():
                result.set_result(outcome)

        def read() -> None:
            try:
                outcome: SessionCheckout | Exception = selected_checkout(worktree, repository)
            except Exception as exc:
                outcome = exc
            with suppress(RuntimeError):  # the proxy can exit while a read still runs
                loop.call_soon_threadsafe(finish, outcome)

        async with asyncio.timeout(_SELECTED_CHECKOUT_TIMEOUT):
            await slots.acquire()
            try:
                Thread(target=read, daemon=True).start()
            except Exception:
                slots.release()
                raise
            outcome = await result
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def _client_gone(self) -> None:
        """Nobody reads stdout any more: abort every call, so the server stops working for them."""
        self._gone = True
        self._input_ready.set()
        for task in list(self._tasks):
            task.cancel()

    async def _relay(
        self, payload: bytes, request: Mapping[str, Any], advertise_worktree: bool
    ) -> bool:
        """Write one server message to stdout; ``False`` when it is not JSON-RPC."""
        try:
            decoded: Any = json.loads(payload)
        except ValueError:
            return False
        if not isinstance(decoded, dict) or "jsonrpc" not in decoded:
            return False
        reply = cast("dict[str, Any]", decoded)
        if request.get("method") == "initialize":
            result = reply.get("result")
            version: Any = result.get("protocolVersion") if isinstance(result, dict) else None  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
            if isinstance(version, str):
                self._negotiated = version
        elif advertise_worktree:
            _advertise_worktree(reply, request)
        await self._emit(reply)
        return True

    async def _emit(self, message: dict[str, Any]) -> None:
        await self._write(json.dumps(message, separators=(",", ":")).encode())

    async def _write(self, payload: bytes) -> None:
        # A canceled caller must not release the lock while its protocol line is still being
        # written. The write it leaves behind counts toward the pending limit until it finishes.
        write = asyncio.ensure_future(self._locked_write(payload))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            if not write.done():
                self._orphaned_writes.add(write)
                write.add_done_callback(self._orphaned_writes.discard)
            raise

    async def _locked_write(self, payload: bytes) -> None:
        async with self._write_lock:
            try:
                if (fd := self._stdout_fd) is None:
                    await asyncio.to_thread(self._write_blocking, payload)
                else:
                    await self._write_pipe(fd, payload + b"\n")
            except BrokenPipeError:
                log.error("stdout closed; the client is gone")
                self._client_gone()

    async def _write_pipe(self, fd: int, line: bytes) -> None:
        # Write directly so an interrupted flush cannot leave bytes for Python to retry at exit.
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        remaining = memoryview(line)
        try:
            while remaining:
                try:
                    with _nonblocking(fd):
                        written = os.write(fd, remaining)
                    remaining = remaining[written:]
                    if remaining:
                        self._partial_write = asyncio.current_task()
                except BlockingIOError:
                    loop.add_writer(fd, ready.set)
                    try:
                        await ready.wait()
                        ready.clear()
                    finally:
                        loop.remove_writer(fd)
        finally:
            self._partial_write = None

    def _write_blocking(self, payload: bytes) -> None:
        """Runs off the event loop for streams outside the process pipe path."""
        self._stdout.write(payload + b"\n")
        self._stdout.flush()


class EndpointError(ValueError):
    """The server URL cannot be used safely."""


def check_endpoint(url: str, *, credentialed: bool = False) -> None:
    """Refuse non-HTTP endpoints and require HTTPS for remote credentials."""
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError as exc:
        raise EndpointError("the endpoint URL has an invalid port") from exc
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host:
        raise EndpointError("the endpoint must be an http or https URL with a host")
    if credentialed and parts.username is not None:
        raise EndpointError("the endpoint cannot contain user info when a bearer token is supplied")
    carries_secret = credentialed or bool(parts.username or parts.password or parts.query)
    if parts.scheme == "http" and carries_secret and not _is_loopback(host):
        raise EndpointError(
            "refusing to send a credential in a plaintext http URL to a non-local host; use https"
        )


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _certificate_error(exc: BaseException) -> str | None:
    cause: BaseException | None = exc
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, ssl.SSLCertVerificationError):
            return cause.verify_message
        # HTTPcore can suppress the TLS exception's context when reraising its connection error.
        cause = cause.__cause__ or cause.__context__
    return None


def _is_local(target: _Endpoint) -> bool:
    if isinstance(target, LocalEndpoint):
        return True
    host = urlsplit(target).hostname
    return host is not None and _is_loopback(host)


def _working_directory() -> str | None:
    try:
        return os.getcwd()
    except OSError:  # the directory was removed under the process
        return None


def _refusal(status: int, body: bytes) -> str | None:
    """The text of a 403 refusal body (``{"error": ...}``), for a call the server turned away."""
    if status != 403:
        return None
    try:
        decoded: Any = json.loads(body)
    except ValueError:
        return None
    message: Any = decoded.get("error") if isinstance(decoded, dict) else None  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
    return message if isinstance(message, str) else None


def _valid_id(request_id: Any) -> bool:
    """JSON-RPC ids are strings, integers or absent; anything else cannot be tracked."""
    return request_id is None or (
        isinstance(request_id, str | int) and not isinstance(request_id, bool)
    )


def _display_url(url: str) -> str:
    """The endpoint without userinfo, query or fragment, for logs and error messages."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    host = f"[{host}]" if ":" in host else host
    netloc = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _answers(payload: bytes, request_id: Any) -> bool:
    """Whether the payload is the response (result or error) to ``request_id``."""
    try:
        decoded: Any = json.loads(payload)
    except ValueError:
        return False
    if not isinstance(decoded, dict):
        return False
    body = cast("dict[str, Any]", decoded)
    return body.get("id") == request_id and ("result" in body or "error" in body)


def _advertise_worktree(reply: dict[str, Any], request: Mapping[str, Any]) -> None:
    """Append the local tool once, to the first page of a successful tools/list reply."""
    request_id = request.get("id")
    if (
        request_id is None
        or reply.get("id") != request_id
        or reply.get("jsonrpc") != JSONRPC_VERSION
        or "error" in reply
    ):
        return
    params = request.get("params")
    if isinstance(params, dict) and cast("dict[str, Any]", params).get("cursor") is not None:
        return
    result = reply.get("result")
    if isinstance(result, dict) and isinstance(
        tools := cast("dict[str, Any]", result).get("tools"), list
    ):
        cast("list[object]", tools).append(_WORKTREE_TOOL)


async def _sse_payloads(response: httpx.Response):
    """Each complete SSE event's ``data`` as bytes."""
    data: list[str] = []
    async for line in response.aiter_lines():
        if line == "":
            if data:
                yield "\n".join(data).encode()
                data = []
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    if data:
        yield "\n".join(data).encode()
