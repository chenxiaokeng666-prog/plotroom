---
id: 20
type: bug
title: "Surface pending branch-update receipt reconciliation"
parent: epic-merge-controller
covers: [R3, R5]
after: ["1.6", "1.7"]
refined: false
hitl: false
risk: medium
tracker_id: "257"
remote: "https://github.com/mgd43b/plotroom/issues/257"
tracker_status: backlog
---

# Surface pending branch-update receipt reconciliation

## Description

A branch update whose response was lost can stay pending after restart without a visible reconciliation item. The responsible operator needs one durable item while the existing receipt-only recovery waits for a verified outcome.

## Reproduction

A disposable local fixture lost a branch-update response after the update request. On restart, the worker observed one receipt read and no duplicate provider writes. The action stayed pending while both operator boards showed no reconciliation item. This is separate from the real-provider proof held under #67.

## Cause Hypothesis

The receipt-only recovery path preserves an uncertain action without projecting that uncertainty as an operator item.

## Acceptance Criteria

1. Exercise the lost-response and restart path with the existing loopback fixture. Missing, unavailable, or contradictory receipts leave the same action pending. No further provider update is submitted and the prior receipt-only protections remain in effect.
2. Expose one durable reconciliation item to the orchestrator, deduplicated by the original action's stable key across repeated reads and restart. Check list and direct read against the intended role boundary. Keep unrelated workers, clerk, bridge and drain outside that item audience, and retain existing conflict routing.
3. An exact receipt matching the durable authorization completes the original outcome and retires the reconciliation item without another write. A mismatched receipt cannot retire it. Exercise both locked Python versions at the normal runtime entry point.
4. Keep the change local to receipt visibility and reconciliation. Preserve the #67 live verification scope and state and the existing write gate. No new provider adapter, live mutation, or runtime activation.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md, R3 and R5
- next-item and action inputs — https://github.com/mgd43b/plotroom/issues/17 and https://github.com/mgd43b/plotroom/issues/18
- existing receipt-only recovery — https://github.com/mgd43b/plotroom/pull/244
- separate live acceptance — https://github.com/mgd43b/plotroom/issues/67
