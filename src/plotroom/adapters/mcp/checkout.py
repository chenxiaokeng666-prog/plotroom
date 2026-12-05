"""The git checkout a stdio session works in: resolved by the proxy and carried in headers.

The files git keeps are read directly, so no process is started for a call, and nothing is cached:
a branch switch shows in the next request.

A client either starts the proxy in the session's worktree or starts it in the main checkout while
the client itself works in the worktree. So when the proxy's own directory is a main checkout, the
working directory of its parent is looked at too, ``uv`` and ``uvx`` launchers not counting as a
parent. Nothing above the parent is read: a client started in the main checkout never takes the
lane of whatever started it. A client can also name its worktree explicitly.
"""

from __future__ import annotations

import ctypes
import os
import re
import stat
import struct
import sys
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import cache
from itertools import islice
from pathlib import Path
from typing import Protocol
from urllib.parse import quote_from_bytes, unquote

from plotroom.core.lane_binding import CHECKOUT_STATES, SessionCheckout

CHECKOUT_HEADER = "x-plotroom-checkout"
WORKTREE_HEADER = "x-plotroom-worktree"
BRANCH_HEADER = "x-plotroom-branch"
DEFAULT_BRANCH_HEADER = "x-plotroom-default-branch"
MAX_ANCESTORS = 8  # how far to look past launchers for the parent
_LAUNCHERS = frozenset({"uv", "uvx"})  # they stay as the parent and share the proxy's directory
_MAX_FILE_BYTES = 8192  # a .git, HEAD or commondir file holds one path or ref
_BRANCH_REF = "ref: refs/heads/"
_REFTABLE_BRANCH = ".invalid"  # what HEAD says when the refs are kept elsewhere
_OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_UNREADABLE = SessionCheckout("unreadable")

# A process's ancestors as (process name, working directory), the nearest first.
type AncestorProcesses = Callable[[], Iterable[tuple[str, str]]]


@dataclass(frozen=True)
class _Resolved:
    checkout: SessionCheckout
    root: str | None = None
    common: str | None = None  # the git directory the checkout shares with its other worktrees

    @property
    def linked(self) -> bool:
        return self.common is not None and self.checkout.state != "main"


def _line(path: str) -> str:
    """The content of a small regular file, without its line end; OSError for anything else."""
    # Opening a FIFO without O_NONBLOCK would wait for a writer.
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("not a regular file")
        content = bytearray()
        while chunk := os.read(descriptor, _MAX_FILE_BYTES + 1 - len(content)):
            content += chunk
        if len(content) > _MAX_FILE_BYTES:
            raise OSError("file is too large")
    finally:
        os.close(descriptor)
    return os.fsdecode(bytes(content)).rstrip("\r\n")


def _default_branch(common: str) -> str | None:
    prefix = "ref: refs/remotes/origin/"
    try:
        line = _line(os.path.join(common, "refs", "remotes", "origin", "HEAD"))
    except OSError:
        return None
    return line.removeprefix(prefix) or None if line.startswith(prefix) else None


def _main_checkout(root: str, git_directory: str) -> _Resolved:
    checkout = SessionCheckout("main", root, default_branch=_default_branch(git_directory))
    return _Resolved(checkout, root, git_directory)


def _checkout_at(root: str) -> _Resolved:
    """The checkout whose ``.git`` is in ``root``."""
    dot_git = os.path.join(root, ".git")
    if stat.S_ISDIR(os.stat(dot_git).st_mode):
        return _main_checkout(root, os.path.realpath(dot_git, strict=True))
    line = _line(dot_git)
    if not line.startswith("gitdir: "):
        return _Resolved(_UNREADABLE, root)
    git_directory = os.path.realpath(os.path.join(root, line.removeprefix("gitdir: ")), strict=True)
    try:
        shared = _line(os.path.join(git_directory, "commondir"))
    except FileNotFoundError:
        return _main_checkout(root, git_directory)  # a submodule, or a separate git directory
    common = os.path.realpath(os.path.join(git_directory, shared), strict=True)
    try:
        head = _line(os.path.join(git_directory, "HEAD"))
    except OSError:
        return _Resolved(SessionCheckout("unreadable", root), root, common)
    branch = head.removeprefix(_BRANCH_REF) if head.startswith(_BRANCH_REF) else None
    if branch and branch != _REFTABLE_BRANCH:
        state = "worktree"
    elif _OBJECT_ID.fullmatch(head):
        state, branch = "detached", None
    else:
        state, branch = "unreadable", None
    checkout = SessionCheckout(state, root, branch, _default_branch(common))
    return _Resolved(checkout, root, common)


def _resolve(directory: str) -> _Resolved:
    """The checkout ``directory`` is in: the first one holding a ``.git``, walking up."""
    try:
        # A removed worktree must not resolve to the checkout above it.
        start = Path(os.path.realpath(directory, strict=True))
        if not stat.S_ISDIR(os.stat(start).st_mode):
            return _Resolved(_UNREADABLE)
        for candidate in (start, *start.parents):
            try:
                os.lstat(candidate / ".git")
            except FileNotFoundError:
                continue
            return _checkout_at(str(candidate))
    except OSError, ValueError:
        return _Resolved(_UNREADABLE)
    return _Resolved(SessionCheckout("none"))


def _parent_directory(ancestors: AncestorProcesses) -> str | None:
    """Where the parent works: the first ancestor that is not a launcher."""
    try:
        for name, cwd in islice(ancestors(), MAX_ANCESTORS):
            if name not in _LAUNCHERS:
                return cwd
    except Exception:  # an ancestor that cannot be read ends the walk
        return None
    return None


def session_checkout(directory: str | None, ancestors: AncestorProcesses) -> SessionCheckout:
    """The checkout of a session whose proxy runs in ``directory``.

    From a main checkout, the parent's directory counts instead when it is in a linked worktree
    of the same repository.
    """
    if directory is None:
        return _UNREADABLE
    own = _resolve(directory)
    if own.checkout.state != "main" or (parent := _parent_directory(ancestors)) is None:
        return own.checkout
    found = _resolve(parent)
    return found.checkout if found.linked and found.common == own.common else own.checkout


def selected_checkout(worktree: str, repository: str | None) -> SessionCheckout:
    """Resolve a named directory without falling back to the proxy's checkout or its parent."""
    selected = _resolve(worktree)
    if selected.linked and (repository is None or selected.common != _resolve(repository).common):
        return _UNREADABLE
    return selected.checkout


def parse_stat_parent(content: bytes) -> int:
    """The parent pid in ``/proc/<pid>/stat``. The command name before it, in parentheses, may
    itself hold spaces and parentheses."""
    return int(content[content.rindex(b")") + 1 :].split()[1])


def _linux_name(pid: int) -> str:
    return os.fsdecode(Path(f"/proc/{pid}/comm").read_bytes().removesuffix(b"\n"))


def _linux_cwd(pid: int) -> str:
    return os.readlink(f"/proc/{pid}/cwd")


def _linux_parent(pid: int) -> int:
    return parse_stat_parent(Path(f"/proc/{pid}/stat").read_bytes())


# macOS <sys/proc_info.h>: proc_pidinfo's flavors, and where the fields read here sit.
_PROC_PIDTBSDINFO, _BSDINFO_SIZE = 3, 136  # struct proc_bsdinfo
_PARENT_OFFSET = 16  # its pbi_ppid
_NAME_OFFSET, _NAME_SIZE = 48, 16  # its pbi_comm
_PROC_PIDVNODEPATHINFO, _VNODEPATHINFO_SIZE = 9, 2352  # struct proc_vnodepathinfo
_CWD_OFFSET, _PATH_SIZE = 152, 1024  # its pvi_cdir.vip_path


@cache
def _libproc() -> ctypes.CDLL:
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    library.proc_pidinfo.argtypes = (
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    )
    library.proc_pidinfo.restype = ctypes.c_int
    return library


def _pid_info(pid: int, flavor: int, size: int) -> bytes:
    buffer = ctypes.create_string_buffer(size)
    if _libproc().proc_pidinfo(pid, flavor, 0, buffer, size) != size:
        raise OSError(ctypes.get_errno(), "proc_pidinfo gave no full answer")
    return buffer.raw


def _darwin_name(pid: int) -> str:
    info = _pid_info(pid, _PROC_PIDTBSDINFO, _BSDINFO_SIZE)
    return os.fsdecode(info[_NAME_OFFSET : _NAME_OFFSET + _NAME_SIZE].split(b"\0", 1)[0])


def _darwin_cwd(pid: int) -> str:
    info = _pid_info(pid, _PROC_PIDVNODEPATHINFO, _VNODEPATHINFO_SIZE)
    path = info[_CWD_OFFSET : _CWD_OFFSET + _PATH_SIZE]
    end = path.index(b"\0")
    if not end:
        raise OSError("the process has no working directory")
    return os.fsdecode(path[:end])


def _darwin_parent(pid: int) -> int:
    info = _pid_info(pid, _PROC_PIDTBSDINFO, _BSDINFO_SIZE)
    return struct.unpack_from("=I", info, _PARENT_OFFSET)[0]


def ancestor_processes() -> Iterator[tuple[str, str]]:
    """This process's ancestors as (name, working directory), the nearest first, each read only
    when asked for. Raises ``OSError`` or ``ValueError`` at one that cannot be read."""
    if sys.platform == "linux":
        name, cwd, parent = _linux_name, _linux_cwd, _linux_parent
    elif sys.platform == "darwin":
        name, cwd, parent = _darwin_name, _darwin_cwd, _darwin_parent
    else:
        return
    pid = os.getppid()
    while pid > 1:
        yield name(pid), cwd(pid)
        pid = parent(pid)


def report_headers(checkout: SessionCheckout) -> dict[str, str]:
    headers = {CHECKOUT_HEADER: checkout.state}
    for name, value in (
        (WORKTREE_HEADER, checkout.worktree),
        (BRANCH_HEADER, checkout.branch),
        (DEFAULT_BRANCH_HEADER, checkout.default_branch),
    ):
        if value is not None:
            headers[name] = quote_from_bytes(os.fsencode(value), safe="/")
    return headers


class _Headers(Protocol):
    def getlist(self, key: str) -> list[str]: ...


def read_report(headers: _Headers) -> SessionCheckout | None:
    """The checkout a request reports, or None when it reports none at all.

    A repeated, unknown or incomplete report is ``unreadable``: a client that tried to report
    must not pass for one that cannot.
    """
    states = headers.getlist(CHECKOUT_HEADER)
    if not states:
        return None
    values = [
        headers.getlist(name) for name in (WORKTREE_HEADER, BRANCH_HEADER, DEFAULT_BRANCH_HEADER)
    ]
    if len(states) != 1 or states[0] not in CHECKOUT_STATES or any(len(v) > 1 for v in values):
        return _UNREADABLE
    worktree, branch, default = (unquote(v[0], errors="replace") if v else None for v in values)
    if states[0] == "worktree" and not branch:
        return _UNREADABLE
    return SessionCheckout(states[0], worktree, branch, default)
