"""Which lane a session of a shared worker token works on.

Lane sessions that read one tracked MCP config share one worker token, so the token alone does
not say which lane a call is about. The stdio proxy reports the git checkout the session works
in, and for such a worker the daemon binds the session to the one open lane of that worker the
checkout's branch matches. The binding never grants anything: only the authenticated worker's own
lanes are candidates, and its identity and role stay what the token says. The client reports its
own checkout, so this tells sessions apart to stop mistakes and is not access control.
"""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING

from plotroom.core.merge_lane import lane_matches_branch
from plotroom.core.roles import WORKER_FAMILY, role_family

if TYPE_CHECKING:
    from collections.abc import Collection

    from plotroom.core.lanes import Lane
    from plotroom.core.unit_of_work import UnitOfWork
    from plotroom.ports.store import Transaction

CHECKOUT_STATES = frozenset({"worktree", "detached", "main", "none", "unreadable"})
_ASSUMED_DEFAULT_BRANCHES = frozenset({"main", "master"})  # when nothing names the default


@dataclass(frozen=True)
class SessionCheckout:
    """The git checkout a session reported. Only ``worktree``, a linked worktree on a branch,
    can bind a session; the other states say why there is no branch to go by."""

    state: str  # one of CHECKOUT_STATES
    worktree: str | None = None  # the checkout's root directory
    branch: str | None = None
    default_branch: str | None = None


@dataclass(frozen=True)
class SessionScope:
    """What a scoped session may act on: its bound lane, or none. ``reason`` is the sentence a
    refusal uses. With ``writes_only`` the scope limits writes and leaves CI reads to the role."""

    lane: str | None
    reason: str
    writes_only: bool = False


# A client that reports nothing, for a worker whose lanes it therefore cannot be told apart by.
NO_REPORT = SessionScope(
    None,
    "this session reports no working tree and its worker has several lanes, so it is read-only "
    "until it reports a binding (it is probably a pre-0.4.0 client: restart the session)",
    writes_only=True,
)


def _unbound(why: str) -> SessionScope:
    return SessionScope(None, f"this session is bound to no lane: {why}")


def _no_branch(checkout: SessionCheckout) -> str:
    at = "" if checkout.worktree is None else f" at {checkout.worktree}"
    if checkout.state == "detached":
        return f"its worktree{at} has a detached HEAD"
    if checkout.state == "main":
        return f"it works in a main checkout only{at}, not in a linked worktree"
    if checkout.state == "none":
        return "its directory is not a git checkout"
    return "its directory or the git state there is unreadable"


async def _default_branches(
    reader: Transaction | UnitOfWork, checkout: SessionCheckout, repository: str | None
) -> frozenset[str]:
    from plotroom.core.github_projection import MAIN  # it imports the lanes, which import this

    found: set[str] = set()
    if repository is not None:
        main = await reader.github_resource(repository, MAIN, "")
        branch = None if main is None else main.attributes.get("branch")
        if isinstance(branch, str) and branch:
            found.add(branch)
    if checkout.default_branch:
        found.add(checkout.default_branch)
    return frozenset(found) or _ASSUMED_DEFAULT_BRANCHES


async def session_scope(
    reader: Transaction | UnitOfWork,
    role: str,
    checkout: SessionCheckout | None,
    *,
    shared: Collection[str],
    repository: str | None,
) -> SessionScope | None:
    """The scope of a call by ``role`` from ``checkout``, read in the caller's transaction.

    None means the call is not scoped and the role alone decides: the caller is no worker, or its
    worker holds fewer than two open lanes and either reported nothing or is not declared shared.
    A worker with two or more whose client reported nothing is read-only (``NO_REPORT``).
    """
    if role_family(role) != WORKER_FAMILY:
        return None
    worker = role.removeprefix("worker:")
    lanes = await reader.worker_lanes(worker)
    if checkout is None:
        return NO_REPORT if len(lanes) > 1 else None
    if worker not in shared and len(lanes) < 2:
        return None
    branch = checkout.branch
    if checkout.state != "worktree" or not branch:
        return _unbound(_no_branch(checkout))
    if branch in await _default_branches(reader, checkout, repository):
        return _unbound(f"its branch {branch!r} is the default branch")
    matches = [lane for lane in lanes if lane_matches_branch(lane, branch)]
    if not matches:
        return _unbound(f"no lane of this worker matches its branch {branch!r}")
    if len(matches) > 1:
        names = " and ".join(repr(lane.id) for lane in matches)
        return _unbound(f"its branch {branch!r} matches lanes {names}")
    [lane] = matches
    return SessionScope(
        lane.id, f"this session is bound to lane {lane.id!r} by its branch {branch!r}"
    )


def _glob_tokens(pattern: str) -> list[str]:
    """``fnmatchcase``'s units: ``*``, ``?``, a whole bracket class, or one character."""
    tokens: list[str] = []
    index, end = 0, len(pattern)
    while index < end:
        start = index
        index += 1
        if pattern[start] == "[":
            close = index
            if close < end and pattern[close] == "!":
                close += 1
            if close < end and pattern[close] == "]":
                close += 1
            while close < end and pattern[close] != "]":
                close += 1
            if close < end:  # an unclosed "[" is an ordinary character
                index = close + 1
        tokens.append(pattern[start:index])
    return tokens


def _alphabet(text: str) -> frozenset[str]:
    """Enough characters to tell any two units of ``text`` apart: every character it names and
    both neighbors, since a class or range can only change at a character that is written."""
    points = {ord(char) + step for char in text for step in (-1, 0, 1)}
    return frozenset(chr(point) for point in points if 0 <= point <= 0x10FFFF)


# A key as one set of admitted characters per position; None is a ``*``.
type _Key = list[frozenset[str] | None]


def _compile(key: str, glob: bool, alphabet: frozenset[str]) -> _Key:
    if not glob:
        return [frozenset((char,)) for char in key]
    return [
        None if unit == "*" else frozenset(c for c in alphabet if fnmatchcase(c, unit))
        for unit in _glob_tokens(key)
    ]


def _intersect(left: _Key, right: _Key) -> bool:
    """Whether some string matches both keys."""
    pending = [(0, 0)]
    seen = {(0, 0)}
    while pending:
        i, j = pending.pop()
        if i == len(left) and j == len(right):
            return True
        left_star = i < len(left) and left[i] is None
        right_star = j < len(right) and right[j] is None
        steps: list[tuple[int, int]] = []
        if left_star:
            steps.append((i + 1, j))  # the star matches nothing more
        if right_star:
            steps.append((i, j + 1))
        if i < len(left) and j < len(right):  # both take the same next character
            first, second = left[i], right[j]
            if first is None:
                if second:
                    steps.append((i, j + 1))
            elif second is None:
                if first:
                    steps.append((i + 1, j))
            elif not first.isdisjoint(second):
                steps.append((i + 1, j + 1))
        for step in steps:
            if step not in seen:
                seen.add(step)
                pending.append(step)
    return False


def keys_can_match(left: str, left_glob: bool, right: str, right_glob: bool) -> bool:
    """Whether a branch name and a branch pattern, or two of either, can match a common string.

    A glob is read as ``fnmatchcase`` reads it; anything else is taken literally.
    """
    alphabet = _alphabet(left + right)
    return _intersect(_compile(left, left_glob, alphabet), _compile(right, right_glob, alphabet))


def _keys(lane: Lane) -> list[tuple[str, bool]]:
    pattern = lane.branch_pattern
    return [(lane.branch, False), *(() if pattern is None else ((pattern, True),))]


def overlapping_keys(left: Lane, right: Lane) -> tuple[str, str] | None:
    """The first pair of the two lanes' branch keys that can match one branch, or None."""
    for first, first_glob in _keys(left):
        for second, second_glob in _keys(right):
            if keys_can_match(first, first_glob, second, second_glob):
                return first, second
    return None
