---
id: 72
type: bug
title: "A deploy freeze can strand a fixture branch update after unfreeze"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "467"
remote: "https://github.com/mgd43b/plotroom/issues/467"
tracker_status: backlog
---

# A deploy freeze can strand a fixture branch update after unfreeze

## Description

In fixture automatic-update mode, a deploy freeze that lands between authorization and submission is recorded as a decline with nothing sent. After unfreeze, the same action cannot get a new authorization for the unchanged PR and main heads, so it stays queued and the update is never sent.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Queue an eligible branch update and let the gate authorize it.
2. Freeze before submission; the decline records `sent: false` and the provider sees no call.
3. Unfreeze with both heads unchanged and run action rounds.

Actual: the rounds report no work, the action stays pending and the provider still has no calls.

Expected: the update is sent after unfreeze.

Reproduced on main `9a98895` in a runtime test with three attempts allowed.

## Cause Hypothesis

The authorization key is the action and main head only. After a decline that sent nothing, re-authorizing finds the old authorization and defers every round.

## Acceptance Criteria

1. **A freeze delays the update, it does not cancel it**
   **Given** a branch update declined by a freeze with nothing sent
   **When** the freeze lifts with the heads unchanged
   **Then** the update is authorized again and sent
2. **A sent update is not replayed**
   **Given** a branch update declined after it was sent
   **When** the action runs again on unchanged evidence
   **Then** no second update is sent, as now
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 3

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "A deploy freeze can strand a fixture branch update after unfreeze"
- Deploy window — docs/tools.md, `freeze` and `unfreeze`
- Related — https://github.com/mgd43b/plotroom/issues/67 (rule 4; land this before its live re-check closes)

## Notes

- Code locations, for the builder: the authorization key in `src/plotroom/core/branch_updates.py`; the retry and freeze checks in `src/plotroom/app/runtime.py`.
- Risk: medium, because a wrong key can replay a branch update.
