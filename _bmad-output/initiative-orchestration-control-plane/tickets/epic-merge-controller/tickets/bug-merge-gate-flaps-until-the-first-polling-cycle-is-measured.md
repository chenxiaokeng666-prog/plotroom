---
id: 29
type: bug
title: "merge_gate flaps until the first polling cycle is measured"
parent: epic-merge-controller
covers: [R1, R3]
after: [27]
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "326"
remote: "https://github.com/mgd43b/plotroom/issues/326"
tracker_status: done
---

# merge_gate flaps until the first polling cycle is measured

## Description

`merge_gate` stretches its evidence window to the measured polling cycle (#315), but no cycle has been measured until the first one ends. Until then the configured two-minute window applies, and a first cycle slower than that turns fresh evidence stale, so the gate flaps between `checks_pending` and `pr_stale` or `checks_stale` for the first few minutes after start-up.

## Reproduction

1. Start 0.2.2 cold (a fresh ledger with no stored poll-cycle measurement) on a large private repository (about 770 merged PRs, several open) at the default `poll_seconds` (60).
2. Poll `merge_gate` every 20 s for an open PR with CI running.
3. The first cycle took 189 s. For about three minutes the answer flapped between pending and stale; once the window stretched to the measured cycle (409 s, later 503 s), it held steady for the remaining 22 minutes.

Expected: a steady `checks_pending` from the moment the first detail pass publishes the PR's CI evidence.

## Cause Hypothesis

On a cold start (no stored `poll_cycle` measurement in the ledger), `cycle_period` is `None` until the first cycle completes, and `widen_for_cycle` in `src/plotroom/core/merge_gate.py` then returns the configured policy. A restart with an existing ledger can reload a previous measurement, so a reproduction must start cold. The cycle in progress (time since it started) is a lower bound on the period, and could widen the window until the first measurement lands.

## Acceptance Criteria

1. **The gate is steady from start-up**
   **Given** a cold start with no stored poll-cycle measurement, an open PR with CI running, and a first polling cycle slower than the configured window
   **When** `merge_gate` is called repeatedly during that first cycle, after the first detail pass has published the PR's CI evidence
   **Then** it answers `checks_pending` from then on, never `pr_stale` or `checks_stale`, and a poller that has stopped still turns stale
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction, and one covers each related case the fix touched
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, or the report was mistaken, with the evidence recorded in Notes; this supersedes 1 and 2

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md
- live MERGE check — https://github.com/mgd43b/plotroom/issues/278

## Notes

- Decision: 2026-12-02, from the 0.2.2 trial on a private repository; mgd43b's go-ahead: "Yes, fix them".
- Done: 2026-12-02, verified live on 0.2.3 by the trial on a private repository (cold start, first cycle 178 s, steady answers after it; 2, 1 and 1 changes in 15 min); issue #326 closed.
