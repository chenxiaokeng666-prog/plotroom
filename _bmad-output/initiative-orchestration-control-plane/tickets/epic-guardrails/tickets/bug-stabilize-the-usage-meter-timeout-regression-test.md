---
id: 8
type: bug
title: "Stabilize the usage-meter timeout regression test"
parent: epic-guardrails
covers: [R1, R2]
after: [1]
refined: true
hitl: false
risk: medium
tracker_id: "264"
remote: "https://github.com/mgd43b/plotroom/issues/264"
tracker_status: done
---

# Stabilize the usage-meter timeout regression test

## Description

The synthetic usage-meter timeout test can exhaust its outer watchdog while the ledger is still completing a tick. Keep its runtime assertions and an independent finite watchdog with scope appropriate to the test.

## Observed failure

The first Python 3.15 job on main 94ea5fd failed in
test_usage_meter_timeout_preserves_budget_and_tick_progress. The outer
asyncio.timeout(5) expired while tick_if_due awaited ledger.run after
meter timeout handling. Python 3.14 and the other jobs passed. This is
one observed failing run. Confirm the timing diagnosis before scope changes.

## Acceptance Criteria

1. Keep the intentionally stalled synthetic meter and prove the production
   meter timeout returns control to the tick path. Preserve actual durable
   ledger progress, unchanged recorded spend and threshold items, and
   recovery and next threshold after a later valid observation.
2. Keep an independent finite watchdog that catches a hung test. Fix the
   test boundary without weakening the runtime meter timeout, ledger
   semantics, or behavioral assertions. If evidence instead identifies a
   production hang, report the exact finding before widening this bug.
3. Verify the focused test on both locked Python versions and all exact
   main-fix CI jobs. Retain the original failed run. No CI rerun to obtain green,
   provider calls, paid trial, or other feature work.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-guardrails/epic-guardrails.md, R1 and R2
- synthetic budget and meter contract — https://github.com/mgd43b/plotroom/issues/101
- first failing Python 3.15 job — https://github.com/mgd43b/plotroom/actions/runs/46459210620/job/141990489420
- Build plan — [bug-stabilize-the-usage-meter-timeout-regression-test-plan.md](bug-stabilize-the-usage-meter-timeout-regression-test-plan.md)
