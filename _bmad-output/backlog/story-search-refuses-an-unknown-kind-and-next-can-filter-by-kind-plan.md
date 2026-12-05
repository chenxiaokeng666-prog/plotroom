---
title: 'search refuses an unknown kind, and next can filter by kind'
type: feature
ticket: '40'
created: '2026-12-05'
status: built
baseline_revision: '05090fd2d7581c9c10eba6d5f077e91a95c18e25'
route: oneshot
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `search` intersects the asked kinds with the visible ones, so an unknown kind such as `flake_candidate` gives an empty page that reads as "none", and `next` cannot filter by kind.

**Approach:** `search` refuses a kind that is no search kind, listing the kinds the caller's role may search and saying it covers events, not open items. A private kind (`decision`, `ask`) asked by another role still gives no hits, as before, so the refusal reveals nothing a role could not see. `next` takes an optional `kind`, filtered in the store query so `offset` and `has_more` count that kind; an unknown item kind is refused with the list. Approval: the coordinator's brief (mgd43b: "File all seven", "i want it in a single PR").

</frozen-after-approval>

## Implementation Notes

Oneshot: about 40 lines of source in `ledger.py`, `items_sql.py`, `store.py`, the store port and `server.py`.

## Verification

**Commands:**
- `uv run pytest -q tests/test_search.py tests/test_next_kind.py tests/test_transport_contract.py tests/test_search_e2e.py` -- expected: pass

- Before the change, on unchanged source: the new tests in `tests/test_search.py` and `tests/test_next_kind.py` failed (an empty page instead of a refusal, and no `kind` argument).

## Review Triage Log

One quick lens. high 1, medium 2, low 2, false 0.

- high, patched: `tests/test_search_sources.py` asked for upper-cased kinds, which were silently dropped before and are now refused; it asks for the kind alone and checks that an upper-cased one is refused.
- medium, patched: nothing called `next` with `kind` or reached the refusals through MCP; `tests/test_transport_contract.py` now does, for `next` and `search`.
- medium, patched: the docs listed no item kinds; `docs/tools.md` now lists them.
- low, patched: the `search` bullet listed kinds twice, differently; it is one list now.
- low, patched: `next(item=..., kind=...)` ignored `kind`; the combination is refused.
