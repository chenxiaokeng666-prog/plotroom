---
title: "One call lists the project's PRs"
type: feature
ticket: '10'
created: '2026-11-30'
status: built
baseline_revision: 'b131f1f2b2f701beeb8a2d8208b2e7cfcdd87f5c'
route: full
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent">

## Intent

**Problem:** The orchestrator can see only the open-PR count and one PR at a time, so a sweep cannot list the project's PRs with their merge facts in one call.

**Approach:** A `prs` tool pages the projection rows newest first, joined to labels, the lane table and the latest gate verdict, within the token budget.

## Boundaries & Constraints

**Always:** Use the shared budgeted paging (`next_offset`); show only the clerk and orchestrator roles; read only committed projection state.

**Never:** Make a provider call from the tool, or add a field that is not in the ticket's list (plus `as_of`).

</frozen-after-approval>

## Code Map

- `src/plotroom/core/pulls.py` -- `PullListing` and its row rendering; `merge_state`
- `src/plotroom/adapters/store_sqlite/github_sql.py` -- `list_pulls` (one query: lane, label and verdict subselects)
- `src/plotroom/core/ledger.py`, `ports/store.py`, `store.py` -- `read_pulls` with the role and state checks
- `src/plotroom/core/snapshot.py` -- `render_pulls`; `src/plotroom/adapters/mcp/server.py` -- the `prs` tool
- `0026_pull_titles.py`, `ObservedPull`/`PullRequest.title` -- the PR title was not kept before
- `tests/test_pulls.py`, `tests/test_transport_contract.py`

## Tasks & Acceptance

**Execution:**
- [x] Title column and projection; listing query; tool; role and state validation
- [x] Tests for every field, state filter, paging within budget, lane from the lane table

**Acceptance Criteria:**
- Given open, merged and closed fixture PRs and a lane on one branch, when `prs` is called, then every listed field is present and the lane is the lane table's.
- Given more rows than fit the budget, when pages are followed by `next_offset`, then each page fits and every PR appears once.

## Implementation Notes

`merge_state` is `merged` or `closed` for those states; for an open PR it is the gate's latest `MERGE` or `REFUSE` for the current head (with `refusals` codes), else `unevaluated`. Labels are `null` until read. Rows projected before the title column existed show a `null` title until GitHub reports the PR again.

## Verification

**Commands:**
- `uv run pytest -q tests/test_pulls.py tests/test_transport_contract.py tests/test_migrations.py` -- expected: pass

## Review Triage Log

One quick lens over the combined diff (five tickets), then triage by the coordinator's lane.

- seen during build, patched: lane resolution by exact branch missed pattern lanes; it now uses `owning_lane`, the merge gate's branch rule, with tests for a pattern lane and an archived lane.
- note: "merge state" is read as the gate's verdict for an open PR (see Implementation Notes); not settled by the ticket.
- Kody review, patched: the listing loaded every lane; it now loads only pattern lanes and lanes naming the page's PR numbers or branches.
