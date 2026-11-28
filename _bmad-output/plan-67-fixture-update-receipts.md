---
title: 'Bind fixture update receipts to durable authorization'
type: bugfix
ticket: '3'
created: '2026-11-28'
status: built
baseline_revision: 'd24931cc854a0bc9a6c3676c000582bbf579f99c'
route: oneshot
route_source: pinned
risk: high
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent">

## Intent

Prevent a fixture branch-update effect from being retried after an uncertain response or credited to contradictory evidence. Persist both evaluated pins and the action identity before the call. Receipt recovery is read-only after uncertainty. A conclusive refusal may enable a new pair of pins, while replay of an evaluated pair stays declined. Keep regular serving read-only.

</frozen-after-approval>

## Implementation Notes

Use existing event journal and action writer. A successful dispatch or recovery requires the exact durable receipt identity and base. Legacy pending actions lack a recoverable authorization and refuse. Keep the existing fixture provider boundary.

The baseline accepted a conflict receipt for a different base. The new dispatcher records the evaluated base and head before the call, then rechecks the gate inside the effect turn. Once it loses certainty, the key can look up a receipt only. A conclusive no-effect response allows reevaluation at a different base. A previously authorized pair remains consumed.

A receipt must match the operation, repository, PR, head, base, and action key. A mismatch stays pending. Legacy queued updates lack the new authorization evidence and fail closed. Ordinary CLI composition continues to skip fixture writes.

The [approved branch-update observation](https://github.com/mgd43b/plotroom/actions/runs/46011166846) used the native expected-head guard and verified the observed resulting commit. GitHub exposes no atomic expected-base condition or caller-keyed receipt for update-branch, so the real provider cannot satisfy this fixture contract. Production activation requires an independently enforced both-ref operation and durable lookup of a scoped receipt. #67 remains open.

## Plan Change Log

## Review Triage Log

- Verified and addressed. The effect-interruption probe did not cover the gap after authorization commits. Added an actual caller cancellation test at that boundary, reopened the project store, and checked receipt-only recovery with unchanged and moved base pins.
- Ticket identity checked. Frontmatter ticket 3 is the canonical story ID and maps to GitHub #67.

## Verification

- Both locked interpreters (3.14 and 3.15) passed all 90 focused fixture tests. Cases cover late head/base movement, loss of response, caller cancellation before submission, SQLite restart, repeated evidence, unavailable and contradictory receipts, and real-API fixture injection refusal. Ruff, Pyright, and the dependency check passed. Independent quick review and follow-up inspection cleared the patch.
