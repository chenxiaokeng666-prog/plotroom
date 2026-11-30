---
title: Surface pending branch-update receipt reconciliation
type: bugfix
ticket: 20
created: '2026-11-29'
status: built
baseline_revision: '781d11c2c9e67e3228f030028f6e171b2853c468'
route: oneshot
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
---

<frozen-after-approval reason="human-owned intent">

## Intent

A branch update with a lost response can remain pending across restart without giving the orchestrator a reconciliation item. Show one durable item tied to the existing authorization. Preserve receipt-only recovery and keep the action pending until the receipt matches that authorization.

</frozen-after-approval>

## Implementation Notes

- The receipt implementation arrived as reviewed commit `30fea97a0376647c5f3939a9e2f0244f678185f6`. Its branch-update runtime and tests are disjoint from #256.
- The existing loopback write adapter and authorization checks remain in effect. Uncertain outcomes raise one orchestrator-owned `branch_update_reconciliation` item. Exact receipts retire it and finish the original action. Existing conflict routing stays in effect.
- The fixture checks direct and list visibility, refusal for other roles, deduplication across restart, wrong and missing receipt behavior, exact completion and provider write counts. #67's live evidence and state remain separate.

## Review Triage Log

- Patched. The initial item subject included the authorization's main pin. The raise and retirement now share the original action key while the receipt still validates both exact pins.
- Added direct and list boundary checks for each excluded role, a separate project, and direct-read retirement after the exact receipt. The independent combined follow-up cleared both changes.

- Medium, opening Kodus review. Normal acknowledgment could snooze the still-unresolved receipt item. This kind now rejects acknowledgment while open and remains visible through list and direct reads until the exact receipt clears it. Other item kinds keep their acknowledgment rules.

## Verification

- Independent worker review and both locked synthetic suites on the combined branch.
- `uv run --locked python -m pytest -q tests/test_branch_updates.py tests/test_controller_fixture_merge.py tests/test_actions.py tests/test_merge_controller_e2e.py tests/test_merge_freeze.py`
- Final combined fixture run passed 116 tests on each locked Python version.

- After the acknowledgment follow-up, 117 combined tests passed on both locked Python versions.

Built: [PR #258](https://github.com/mgd43b/plotroom/pull/258).
