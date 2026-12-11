"""Budgeted rendering of project board, next-item and search pages (AD-13)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict
from typing import Any, cast

from plotroom.core.claims import OVERLAP_KINDS, Claim
from plotroom.core.envelope import ok
from plotroom.core.events import LedgerError
from plotroom.core.github import GITHUB_AS_OF_IS, GitHubSummary
from plotroom.core.job_failure import locate_failure
from plotroom.core.lanes import Lane
from plotroom.core.main_red import MAIN_RED
from plotroom.core.next_items import Item
from plotroom.core.pulls import PullListing
from plotroom.ports.search import SearchPage

DEFAULT_SNAPSHOT_BUDGET = 2000
MIN_BOARD_BUDGET = 256
STEP_PREVIEW_WIDTH = 60
LOG_SEGMENT_WIDTH = 1000  # a longer log line is paged in segments of at most this many characters


def estimate_tokens(text: str) -> int:
    """Approximate tokens by counting UTF-8 bytes in groups of four."""
    return (len(text.encode("utf-8")) + 3) // 4


def _fits(data: dict[str, Any], budget: int) -> bool:
    # The MCP SDK emits this indented tool envelope as text.
    return estimate_tokens(json.dumps(ok(data), ensure_ascii=False, indent=2)) <= budget


def _add(
    data: dict[str, Any], rows: list[dict[str, Any]], row: dict[str, Any], budget: int
) -> bool:
    rows.append(row)
    if _fits(data, budget):
        return True
    rows.pop()
    return False


def _add_item(
    data: dict[str, Any], rows: list[dict[str, Any]], row: dict[str, Any], budget: int
) -> bool:
    if _add(data, rows, row, budget):
        return True
    if row["kind"] != MAIN_RED:
        return False
    # The row is a copy of the item. Shorten long labels before dropping its log evidence.
    context = row["context"]
    reports = list(context.get("jobs", ()))
    if "root_cause" in context:
        reports.append(context["root_cause"])
    shortened = False
    for report in reports:
        step = report.get("failing_step")
        if isinstance(step, str) and len(step) > STEP_PREVIEW_WIDTH:
            report["failing_step"] = step[: STEP_PREVIEW_WIDTH - 1] + "…"
            shortened = True
    return shortened and _add(data, rows, row, budget)


def render_search(page: SearchPage, budget: int) -> dict[str, Any]:
    hits: list[dict[str, Any]] = []
    data: dict[str, Any] = {"hits": hits, "omitted": page.total}
    if page.mode is not None:
        data["mode"] = page.mode
    if page.fallback_reason is not None:
        data["fallback_reason"] = page.fallback_reason
    if not _fits(data, budget):
        raise LedgerError("unavailable", "search reply exceeds the configured token budget")
    for hit in page.hits:
        data["omitted"] = page.total - len(hits) - 1
        row = {"id": hit.id, "kind": hit.kind, "excerpt": hit.excerpt}
        if _add(data, hits, row, budget):
            continue
        if not hits:
            excerpt = hit.excerpt
            if hit.match_span is not None:
                start, end = hit.match_span
                excerpt = excerpt[start:end]
                row["excerpt"] = excerpt
                if _add(data, hits, row, budget):
                    continue
            if len(excerpt) > 80:
                row["excerpt"] = excerpt[:80] + "…"
                if _add(data, hits, row, budget):
                    continue
        data["omitted"] += 1
        break
    return data


def render_acknowledged(
    rows: list[dict[str, Any]], total: int, offset: int, budget: int
) -> dict[str, Any]:
    """Page through acknowledgment evidence, with the original item context where it fits."""
    hits: list[dict[str, Any]] = []
    data: dict[str, Any] = {"hits": hits, "omitted": total, "next_offset": None}
    for row in rows:
        position = len(hits) + 1
        data["omitted"] = total - position
        data["next_offset"] = offset + position if position < total else None
        if _add(data, hits, row, budget):
            continue
        if not hits:
            summary = {key: row[key] for key in ("id", "kind", "state", "seq", "acknowledged_at")}
            if _add(data, hits, summary, budget):
                break
            raise LedgerError("unavailable", "acknowledged item exceeds the search token budget")
        data["omitted"] = total - len(hits)
        data["next_offset"] = offset + len(hits)
        break
    return data


def render_snapshot(
    project_id: str,
    cursor: int,
    items: list[Item],
    lanes: dict[str, int],
    budget: int,
    *,
    lane_details: list[Lane] | None = None,
    lane_offset: int = 0,
    github: GitHubSummary | None = None,
    github_error: str | None = None,
    claim_count: int = 0,
    trigger_counts: dict[str, int] | None = None,
    freeze_reason: str | None = None,
) -> dict[str, Any]:
    listed: list[dict[str, Any]] = []
    board: dict[str, Any] = {
        "project": project_id,
        "cursor": cursor,
        "lanes": lanes,
        "open_items": dict(Counter(item.kind for item in items)),
        "claims": claim_count,
        "overlaps": sum(item.kind in OVERLAP_KINDS for item in items),
        "items": listed,
        "left_out": len(items),
    }
    if trigger_counts:
        board["triggers"] = trigger_counts
    if github is not None:
        board["open_prs"] = github.open_prs
        summary: dict[str, Any] = {
            "available": github_error is None,
            "as_of": github.as_of,
            "as_of_is": GITHUB_AS_OF_IS,
        }
        if github.backfill is not None:
            summary["backfill"] = github.backfill.render()
        if github.age_seconds is not None:
            summary["age_seconds"] = github.age_seconds
        if github.holding_until is not None:
            summary["holding"] = {
                "until": github.holding_until,
                "reason": "GitHub rate-limit floor; this is the last state read",
            }
        if github.last_webhook_poll_at is not None:
            summary["last_webhook_poll_at"] = github.last_webhook_poll_at
        if github_error is not None:
            summary["error"] = github_error
        board["github"] = summary
    page: list[dict[str, Any]] = []
    if lane_details:
        board["lane_details"] = page
        if lane_offset < len(lane_details):
            board["next_lane_offset"] = lane_offset
    if freeze_reason is not None:
        board["freezes"] = {"deploy": {"reason": freeze_reason}}
        if not _fits(board, budget):
            board["freezes"] = {"deploy": {"reason_omitted": True}}
    if not _fits(board, budget):
        raise LedgerError("unavailable", "snapshot summary exceeds the configured token budget")
    if github is not None and github.failing:
        first_lane = lane_details[lane_offset : lane_offset + 1] if lane_details else []
        _add_failing(board, github.failing, page, first_lane, budget)
    if lane_details:
        for index, lane in enumerate(lane_details[lane_offset:], start=lane_offset):
            board["next_lane_offset"] = index + 1
            if not _add(board, page, lane.render(), budget) and not _add(
                board, page, {"id": lane.id, "details_omitted": True}, budget
            ):
                if not page:
                    raise LedgerError(
                        "unavailable", "lane summary exceeds the configured token budget"
                    )
                board["next_lane_offset"] = index
                break
        else:
            board.pop("next_lane_offset", None)
    for item in items:
        board["left_out"] = len(items) - len(listed) - 1
        if not _add_item(board, listed, asdict(item), budget):
            board["left_out"] += 1
            break
    # Refusals take only the budget the lanes and items left over.
    if github is not None and github.unreadable:
        unreadable: list[dict[str, Any]] = []
        cast("dict[str, Any]", board["github"])["unreadable"] = unreadable
        for entry in github.unreadable:
            if not _add(board, unreadable, entry, budget):
                break
        if not unreadable:
            del cast("dict[str, Any]", board["github"])["unreadable"]
    return board


def _add_failing(
    board: dict[str, Any],
    entries: tuple[dict[str, Any], ...],
    page: list[dict[str, Any]],
    first_lane: list[Lane],
    budget: int,
) -> None:
    """List the failing reads of the default branch ahead of lanes and items.

    They say why every merge is refused, and the items that refusal opens would crowd them out.
    A tight board keeps each read's name and start, and room for the first lane's row.
    """
    summary = cast("dict[str, Any]", board["github"])
    listed: list[dict[str, Any]] = []
    summary["failing"] = listed
    page.extend({"id": lane.id, "details_omitted": True} for lane in first_lane)
    for entry in entries:
        _add(board, listed, {"resource": entry["resource"], "since": entry["since"]}, budget)
    for index, (entry, short) in enumerate(zip(entries, list(listed), strict=False)):
        listed[index] = entry
        if not _fits(board, budget):
            listed[index] = short
    page.clear()
    if not listed:
        del summary["failing"]


def render_next(
    cursor: int,
    items: list[Item],
    offset: int,
    budget: int,
    *,
    has_more: bool = False,
) -> dict[str, Any]:
    return _render_page(
        cursor,
        ((asdict(item), {"id": item.id, "kind": item.kind}) for item in items),
        "items",
        offset,
        budget,
        has_more=has_more,
    )


def render_claims(
    cursor: int,
    claims: list[Claim],
    offset: int,
    budget: int,
    *,
    has_more: bool,
) -> dict[str, Any]:
    return _render_page(
        cursor,
        ((claim.render(), {"offset": index}) for index, claim in enumerate(claims, offset)),
        "claims",
        offset,
        budget,
        has_more=has_more,
        omit_after_rows=False,
    )


def render_pulls(
    cursor: int,
    pulls: list[PullListing],
    offset: int,
    budget: int,
    *,
    has_more: bool,
) -> dict[str, Any]:
    return _render_page(
        cursor,
        ((pull.render(), pull.minimal()) for pull in pulls),
        "pulls",
        offset,
        budget,
        has_more=has_more,
    )


def _log_segment_width(log: dict[str, Any], budget: int, *, marked: bool = False) -> int:
    """The widest segment that fits one page alone, found once per log so every page agrees.

    A three-byte character sizes the first guess. A segment of emoji or escaped control
    characters costs more once serialized, so the width halves until this log's costliest
    segment at that width also fits a page alone.
    """
    lines = str(log["text"]).splitlines()

    def fits(segment: str) -> bool:
        probe = {
            **_log_header(log, 10**9, 10**9),
            **({"failure_offset": 10**9, "step_offset": 10**9} if marked else {}),
            "lines": [segment],
            "next_offset": 10**9,
        }
        return _fits(probe, budget)

    def costliest(width: int) -> str:
        segments = (
            line[start : start + width] for line in lines for start in range(0, len(line), width)
        )
        # Ranked as ``_fits`` counts: UTF-8 bytes of the unescaped serialization.
        return max(
            segments,
            key=lambda segment: len(json.dumps(segment, ensure_ascii=False).encode()),
            default="",
        )

    width = LOG_SEGMENT_WIDTH
    while width > 1:
        if fits("\u20ac" * width) and fits(costliest(width)):
            return width
        width //= 2
    return 1


def _log_header(log: dict[str, Any], total: int, offset: int) -> dict[str, Any]:
    return {
        "job": log["job"],
        "run": log.get("run"),
        "truncated": log["truncated"],
        "bytes": log["bytes"],
        "total_lines": total,
        "offset": offset,
    }


LOG_STARTS = ("start", "step", "failure")


def render_job_log(
    log: dict[str, Any], offset: int, budget: int, *, at: str = "start"
) -> dict[str, Any]:
    """One budgeted page of a kept job log, by segment offset.

    A line wider than a page is cut into fixed-width segments, so the whole log can be read.
    ``at`` starts the page at the failing step (``step``) or its first error line (``failure``)
    when the log shows them, and at ``offset`` otherwise. The page always says where they are.
    """
    failure = locate_failure(str(log["text"]))
    width = _log_segment_width(log, budget, marked=failure is not None)
    lines: list[str] = []
    first: list[int] = []  # the segment offset where each source line begins
    for line in str(log["text"]).splitlines():
        first.append(len(lines))
        lines.extend(line[start : start + width] for start in range(0, max(len(line), 1), width))
    marks: dict[str, int] = {}
    if failure is not None:
        marks["failure_offset"] = first[failure.line]
        if failure.step_line is not None:
            marks["step_offset"] = first[failure.step_line]
    wanted = {"step": "step_offset", "failure": "failure_offset"}.get(at)
    if wanted is not None and wanted in marks:
        offset = marks[wanted]
    data: dict[str, Any] = {**_log_header(log, len(lines), offset), **marks, "lines": []}
    if not _fits(data, budget):
        raise LedgerError("unavailable", "log page exceeds the configured token budget")
    page: list[str] = data["lines"]
    for index in range(offset, len(lines)):
        page.append(lines[index])
        data["next_offset"] = index + 1
        if not _fits(data, budget):
            page.pop()
            data["next_offset"] = index
            break
    else:
        data.pop("next_offset", None)
    if not page and offset < len(lines):
        # A page must move forward: one that cannot hold a single segment would repeat forever.
        raise LedgerError("unavailable", "log page exceeds the configured token budget")
    return data


def _render_page(
    cursor: int,
    rows: Iterable[tuple[dict[str, Any], dict[str, Any]]],
    field: str,
    offset: int,
    budget: int,
    *,
    has_more: bool,
    omit_after_rows: bool = True,
) -> dict[str, Any]:
    page: list[dict[str, Any]] = []
    data: dict[str, Any] = {"cursor": cursor, field: page}
    add_row = _add_item if field == "items" else _add
    for index, (row, minimal) in enumerate(rows, start=offset):
        data["next_offset"] = index + 1
        if add_row(data, page, row, budget):
            continue
        if (not page or omit_after_rows) and _add(
            data, page, {**minimal, "details_omitted": True}, budget
        ):
            continue
        if not page:
            raise LedgerError("unavailable", "row identity exceeds the configured token budget")
        data["next_offset"] = index
        break
    else:
        if not has_more:
            data.pop("next_offset", None)
    return data
