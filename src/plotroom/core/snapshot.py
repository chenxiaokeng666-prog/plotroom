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
from plotroom.core.lanes import Lane
from plotroom.core.next_items import Item
from plotroom.core.pulls import PullListing
from plotroom.ports.search import SearchPage

DEFAULT_SNAPSHOT_BUDGET = 2000
MIN_BOARD_BUDGET = 256
LOG_SEGMENT_WIDTH = 1000  # a longer log line is paged in segments of this many characters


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
        if not _add(board, listed, asdict(item), budget):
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


def render_job_log(log: dict[str, Any], offset: int, budget: int) -> dict[str, Any]:
    """One budgeted page of a kept job log, by line offset."""
    lines = [
        line[start : start + LOG_SEGMENT_WIDTH]
        for line in str(log["text"]).splitlines()
        for start in range(0, max(len(line), 1), LOG_SEGMENT_WIDTH)
    ]
    data: dict[str, Any] = {
        "job": log["job"],
        "run": log.get("run"),
        "truncated": log["truncated"],
        "bytes": log["bytes"],
        "total_lines": len(lines),
        "offset": offset,
        "lines": [],
    }
    page: list[str] = data["lines"]
    for index in range(offset, len(lines)):
        page.append(lines[index])
        if not _fits(data, budget):
            page.pop()
            if not page:  # one line wider than the whole page: cut it
                width = max(1, budget)
                page.append(lines[index][:width])
                while not _fits(data, budget) and width > 1:
                    width //= 2
                    page[0] = lines[index][:width]
                data["next_offset"] = index + 1
                return data
            data["next_offset"] = index
            return data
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
    for index, (row, minimal) in enumerate(rows, start=offset):
        data["next_offset"] = index + 1
        if _add(data, page, row, budget):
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
