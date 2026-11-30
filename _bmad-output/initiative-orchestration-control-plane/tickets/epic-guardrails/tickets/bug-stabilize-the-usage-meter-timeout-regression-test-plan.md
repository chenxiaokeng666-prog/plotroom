---
status: built
baseline_revision: 94ea5fd1041214d5ee576b183ba1982d34dcd56a
route: oneshot
route_source: pinned
review: quick
review_source: pinned
lenses_ran: [quick]
context:
  - tests/test_budgets.py
  - src/plotroom/app/runtime.py
---

# Stabilize the usage meter timeout regression test

<frozen-after-approval>

## Intent

Keep the runtime meter deadline and real ledger tick. Observe the stalled meter receiving cancellation and give the ledger commit its own test watchdog. Preserve the assertions for the committed tick, unchanged budget and warning state, and subsequent recovery. Leave production code unchanged.

</frozen-after-approval>

## Implementation Notes

The stalled fixture signals when the runtime cancels its meter wait. Separate watchdogs allow up to five seconds for that signal and ten more seconds for the tick to finish. A task group owns the tick task and joins it on failure. Tick, spend, item, and recovery assertions still exercise the real ledger.

## Review Triage Log

- Quick review checked the runtime cancellation and ledger ordering. Corrected the review plan's runtime path. No code findings.

## Verification

- Main's [original Python 3.15 failure](https://github.com/mgd43b/plotroom/actions/runs/46459210620/job/141990489420) logged the meter timeout before the test deadline cancelled the ledger write. The specific CI delay remains unknown.
- A temporary instrumented writer added a 4.25-second wait after the one-second runtime meter timeout. The original test failed at its outer deadline under locked Python 3.15. The patched test passed with the same delay under locked Python 3.14 and 3.15.
- The focused budget, budget-ratio, and writer suite passed 66 tests on each locked Python version.
- Ruff lint and format, full Pyright, and the core dependency check passed under both locked versions.

Built: [test change](https://github.com/mgd43b/plotroom/commit/0c574270977147c3ddc86f685c60b43235ce1ecc).
