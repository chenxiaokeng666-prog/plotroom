"""Keep a long Actions job log within a size budget without losing where it failed.

A job log is read as a stream and cannot be kept whole. Its last ``keep`` bytes hold the failure
only when the failing step's own report comes last, as a pytest run's does. A test runner that
lists every test as it goes, and gives its failure details after them, can put the first failure
further back than that. So while the log streams past, this keeps two things:

- the last ``keep`` bytes, in whole lines, and
- for each step, the lines from its first failure-looking line on (``WINDOW_CHARS`` of them), and
  the line that opens the step.

When the log ends, the step that failed (the last one to report an error before Actions' post-job
cleanup, or failing that, the last post step after it to report one) is looked at. If its first
failure is inside the tail, the tail is the result, as it always was. If it came before the tail,
the result is the step's opening line, a window of the log from its first failure, and a shorter
tail, the three joined by marker lines that name the log's own line numbers of what was left
out::

    ##[group]Run npx playwright test
    ##[plotroom]lines 9-118 of the job log are not kept
    ... the window ...
    ##[plotroom]lines 703-7160 of the job log are not kept
    ... the tail ...

The result is never longer than ``keep`` plus a line. The readers of the log, ``locate_failure``
and ``ci_log``, see it as a log: offsets they report count its lines, and the markers say which
lines of the full log went missing.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

from plotroom.core.job_failure import (
    is_cleanup,
    is_error_mark,
    is_failure_line,
    is_group_end,
    is_runner_marker,
    is_step_start,
    line_text,
    tap_excused,
)

WINDOW_CHARS = 64 * 1024
MARKER_RESERVE = 96  # room for each marker line; a marker is shorter
_MARK = "##[plotroom]"
_ANY_MARK = b"##["
_CLEANUP = b"Post job cleanup."
# What a test runner's failure mark holds, as bytes: the heavy and the ballot X, the single right
# angle quote of Playwright's titles, and TAP's "not ok". Only a line with one is read for a mark.
_MARKER_BYTES = re.compile(rb"\xe2\x9c[\x96\x98]|\xe2\x80\xba|not ok ")
# What a line must hold to be read as a failure at all (a superset of ``is_failure_line``): a
# failure word, a pytest "E" line or a runner's mark. Most lines hold none, and are not decoded.
_LOOKS_FAILED = re.compile(
    rb"(?i)error|fail|fatal|exception|traceback|panic|(?-i:E {2})|\xe2\x9c[\x96\x98]|\xe2\x80\xba"
    rb"|not ok "
)
_DIRECTIVE = re.compile(rb"# (?:SKIP|TODO)\b")
HEADER_WIDTH = 512  # the opening line of a step is kept to this many bytes


@dataclass
class _Step:
    """What is held of one step: its opening line and its output from the first failure."""

    header: bytes | None  # the line that opens the step; None before the first step
    header_no: int  # its line number, 1-based; 0 before the first step
    in_header: bool = True  # still in the step's own script and environment, not its output
    first_no: int = 0  # the line number the window begins at; 0 until a failure-looking line
    lines: list[bytes] = field(default_factory=list[bytes])
    size: int = 0
    full: bool = False
    marked: bool = False  # the window starts at a test runner's mark of a failed test
    tap: int = 0  # where the step is in a TAP result a SKIP or TODO directive excuses

    def restart(self) -> None:
        self.lines = []
        self.size = 0
        self.full = False

    def add(self, no: int, raw: bytes, limit: int) -> None:
        if self.size + len(raw) > limit:
            self.full = bool(self.lines)  # a first line wider than the window anchors nothing
            return
        if not self.lines:
            self.first_no = no
        self.lines.append(raw)
        self.size += len(raw)


class LogKeeper:
    """Feed a log's chunks to ``feed``, then take what is kept from ``result``."""

    def __init__(self, keep: int, window: int = WINDOW_CHARS) -> None:
        self.keep = keep
        self.window = window
        self.total = 0
        self._pending = bytearray()
        self._line_no = 0
        self._tail: deque[tuple[int, bytes]] = deque()
        self._tail_bytes = 0
        self._dropped = False  # a line has gone from the front of the tail
        self._step = _Step(None, 0, in_header=False)
        self._failing: _Step | None = None  # the step that holds the last error before cleanup
        self._failing_error: tuple[int, bytes] | None = None  # that error's line number and text
        self._cleanup = False
        # A post step after the cleanup line that reports an error: the failing step only when
        # no step before the cleanup did, as ``locate_failure`` reads a log.
        self._post_failing: _Step | None = None
        self._post_error: tuple[int, bytes] | None = None

    def feed(self, chunk: bytes) -> None:
        self.total += len(chunk)
        parts = chunk.split(b"\n")
        lines, rest = parts[:-1], parts[-1]
        if lines:
            self._line(bytes(self._pending) + lines[0] + b"\n")
            self._pending.clear()
            for line in lines[1:]:
                self._line(line + b"\n")
        self._pending.extend(rest)
        if len(self._pending) > self.keep:  # one line longer than the budget: its end is kept
            del self._pending[: len(self._pending) - self.keep]
            self._dropped = True

    def result(self) -> bytes:
        """The kept log; its first line is a cut-through line for the reader to drop.

        A log that fits is returned whole. A longer one starts with an empty line standing for
        the line the cut went through, so a reader that drops the first line of a cut log loses
        nothing of what was kept.
        """
        if self._pending:
            self._line(bytes(self._pending))
            self._pending.clear()
        if not self._dropped:
            return b"".join(raw for _, raw in self._tail)
        # What is returned is always shorter than the log, so a reader can tell it was cut.
        room = min(self.keep, self.total - 2)
        step = self._failing_before_tail()
        if step is None:
            tail = list(self._tail)
            size = sum(len(raw) for _, raw in tail)
            while tail and size > room:
                size -= len(tail.pop(0)[1])
            return b"\n" + b"".join(raw for _, raw in tail)
        pinned = self._failing_error if self._failing is not None else self._post_error
        reserve = 4 * MARKER_RESERVE + HEADER_WIDTH
        budget = room - step.size - len(step.header or b"") - reserve
        tail = list(self._tail)
        size = sum(len(raw) for _, raw in tail)
        while tail and size > budget:
            size -= len(tail.pop(0)[1])
        first_tail = tail[0][0] if tail else self._line_no + 1
        kept = step.lines[: max(0, min(len(step.lines), first_tail - step.first_no))]
        window_end = step.first_no + len(kept)
        out = [b"\n"]
        if step.header is not None:
            out.extend(self._gap(1, step.header_no - 1))
            out.append(step.header)
        out.extend(self._gap(step.header_no + 1, step.first_no - 1))
        out.extend(kept)
        if pinned is not None and window_end <= pinned[0] < first_tail:
            # The step's own error line fell in the gap; the reader needs it to find the step.
            out.extend(self._gap(window_end, pinned[0] - 1))
            out.append(pinned[1])
            out.extend(self._gap(pinned[0] + 1, first_tail - 1))
        else:
            out.extend(self._gap(window_end, first_tail - 1))
        out.extend(raw for _, raw in tail)
        return b"".join(out)

    def _failing_before_tail(self) -> _Step | None:
        """The failed step, when its first failure is further back than the tail reaches."""
        step = self._failing if self._failing is not None else self._post_failing
        if step is None or not step.lines or not self._tail:
            return None
        return step if step.first_no < self._tail[0][0] else None

    @staticmethod
    def _gap(first: int, last: int) -> list[bytes]:
        if last < first:
            return []
        return [f"{_MARK}lines {first}-{last} of the job log are not kept\n".encode()]

    def _line(self, raw: bytes) -> None:
        self._line_no += 1
        no = self._line_no
        if len(raw) > self.keep:
            raw = raw[-self.keep :]
            self._dropped = True
        self._tail.append((no, raw))
        self._tail_bytes += len(raw)
        while self._tail_bytes > self.keep:
            self._tail_bytes -= len(self._tail.popleft()[1])
            self._dropped = True
        step = self._step
        text: str | None = None
        # Reading a line costs more than keeping it, so only the lines that can matter are read:
        # step marks, and the lines of a step's output until one looks like a failure.
        output = not step.in_header
        marks = output and not step.marked and _MARKER_BYTES.search(raw) is not None
        looks = output and not step.lines and _LOOKS_FAILED.search(raw) is not None
        looks = looks or step.tap > 0 or _DIRECTIVE.search(raw) is not None
        if _ANY_MARK in raw or _CLEANUP in raw or looks or marks:
            text = line_text(raw.decode("utf-8", errors="replace"))
        if text is not None:
            if is_cleanup(text) and not self._cleanup:
                self._cleanup = True
                # Nothing after it joins the step's window. A post step with no header of its own is
                # read, as ``locate_failure`` reads it, as part of the last step that opened.
                self._step = _Step(step.header, step.header_no, in_header=False)
                return
            if is_step_start(text):
                self._step = _Step(raw[:HEADER_WIDTH].rstrip(b"\r\n") + b"\n", no)
                return
            if step.in_header:
                if is_group_end(text):
                    step.in_header = False
                    return
                if not text.startswith("##["):
                    return
                step.in_header = False
            if is_error_mark(text):
                error = (no, raw[:HEADER_WIDTH].rstrip(b"\r\n") + b"\n")
                if self._cleanup:
                    self._post_failing, self._post_error = step, error
                else:
                    self._failing, self._failing_error = step, error
            step.tap, excused = tap_excused(step.tap, text)
            if marks and not excused and is_runner_marker(text):
                # A runner's own mark outranks what an earlier line merely looked like (a
                # server's "error" noise before the tests), as it does when the log is read.
                step.marked = True
                step.restart()
                step.add(no, raw, self.window)
                return
            if not excused and not step.lines and not step.full and is_failure_line(text):
                step.add(no, raw, self.window)
                return
        if step.lines and not step.full:
            step.add(no, raw, self.window)
