---
title: "Tell a lane its PR merged"
type: feature
ticket: '12'
created: '2026-11-30'
status: built
baseline_revision: '75986fcf46af685ffe92e7dcd0cd0241774d0804'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent">

## Intent

**Problem:** A worker learns its PR merged only if the orchestrator hand-builds a trigger for it, so lanes sit idle after merges.

**Approach:** When a merge observation is first recorded, queue one existing `send` action to the lane's worker through its configured route; a worker with no route opens an orchestrator item. Document both routes.

## Boundaries & Constraints

**Always:** Reuse the `send` action, the outbox and drain (Claude) and the Switchboard adapter (Codex); key the action by the merge observation event so a restart cannot repeat it.

**Never:** Add a new channel or delivery path, or edit `docs/features.md` or `docs/auto-merge.md` (another lane owns them).

</frozen-after-approval>

## Code Map

- `src/plotroom/core/lane_merge_notice.py` -- lane lookup, message, `notify_lane_merged`, `lane_merge_unrouted` item
- `src/plotroom/core/merge_controller.py` -- `observe_merge` calls it once, when `MERGE_OBSERVED` is created
- `src/plotroom/core/catalog.py` -- the catalog carries `delivery_routes`; `ledger.py` passes them to the controller
- `docs/lane-merge-notices.md` -- how to configure both routes
- `tests/test_lane_merge_notice.py`; fixture updates in `tests/test_merge_controller_e2e.py` and `tests/test_epic_two_acceptance.py`

## Tasks & Acceptance

**Execution:**
- [x] Notice, item kind, hook, catalog wiring, documentation
- [x] Tests for the Verify line; update shared fixtures for the merge-record read (#279)

**Acceptance Criteria:**
- Given a Codex lane's PR and a Claude lane's PR merge, then the relay gets one send and the outbox one message, each with the PR and merge commit.
- Given a restart and a repeated poll, then no second message is queued.
- Given a lane whose worker has no route, then one `lane_merge_unrouted` item opens for the orchestrator.

## Implementation Notes

The lane is found by the merge gate's branch rule (a pattern lane included) and, when several lanes match, by the PR number it named; a lane's `pr` is cleared at merge, so the branch rule has to come first. The hook runs only on `receipt.created` of the observation, which already fires once per `repository#number@merge_sha`. Lanes of unrouted workers in existing fixtures now open the new item; fixtures were adjusted only where they counted calls.

## Verification

**Commands:**
- `uv run pytest -q tests/test_lane_merge_notice.py tests/test_merge_controller_e2e.py tests/test_clerk_pilot.py tests/test_trigger_actions.py` -- expected: pass

## Review Triage Log

One quick lens over the combined diff (five tickets), then triage by the coordinator's lane.

- low, patched in the plan: the lane is found by the gate's branch rule (patterns included), then by the PR number; the plan text said the reverse. A lane's `pr` is cleared at merge, so the branch rule has to come first.
- low, left: when several current lanes match a branch and none named the PR ready, nobody is told and no item opens (the gate also treats this as ambiguous).
- low, patched: an identifier used the British spelling of canceled.
