---
id: 21
type: bug
title: "outside_gate_merge items never close when controller_merges is false"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "362"
remote: "https://github.com/mgd43b/plotroom/issues/362"
tracker_status: backlog
---

# outside_gate_merge items never close when controller_merges is false

## Description

With `controller_merges = false`, nearly every ordinary merge is classed `outside_gate` and opens an `outside_gate_merge` item that nothing closes. A merge is classed `gated` only while a `merge_ready` item is open at the moment the merge is observed, and with a polling period of minutes auto-merge usually lands first. In a trial on 0.4.0 most such merges had every required check green before the merge; only a few had a failed gate check or merged before CI finished. Those few are buried.

## Reproduction

1. Configure `controller_merges = false`.
2. Open a pull request, let its required checks pass, and merge it before the next poll offers `merge_ready`.
3. An `outside_gate_merge` item opens and stays open.

## Cause Hypothesis

`observe_merge` in `src/plotroom/core/merge_controller.py` classes the merge from the open `merge_ready` item alone and raises the item at once. The checks at merge time are never consulted.

## Acceptance Criteria

1. **A clean merge opens no item**
   **Given** `controller_merges = false` and a merge outside the gate whose required checks had all passed by the merge time, with no unresolved review thread
   **When** the pull request's evidence has been read after the merge
   **Then** no `outside_gate_merge` item opens, and the outcome is recorded as an event
2. **A real problem opens one**
   **Given** a required check that had failed, or had not finished, by the merge time, or an unresolved review thread
   **When** the evidence has been read after the merge
   **Then** an item opens and names the problem
3. **Unreadable evidence fails closed**
   **Given** the evidence cannot be read for an hour after the merge was observed
   **When** the next tick runs
   **Then** an item opens saying it could not be checked
4. **Required checks can be named**
   **Given** `required_checks` in the project's GitHub settings
   **When** a merge is judged
   **Then** only those names are judged; without it, every check not in `ignore_checks` that had started by the merge is
5. **The backlog can be closed**
   **Given** items opened by an earlier version
   **When** the upgraded daemon ticks
   **Then** those whose cached evidence shows a clean merge close
6. **Bulk acknowledgement**
   **Given** several open items of one acknowledgeable kind
   **When** the orchestrator acknowledges the kind
   **Then** all of them close; single acknowledgement is unchanged
7. **controller_merges = true is unchanged**
   **Given** `controller_merges = true`
   **When** a merge outside the gate is observed
   **Then** the item opens at once, as today
8. **Tests and docs**
   **Given** the test suite and the docs
   **When** a reader looks up merge items
   **Then** tests that fail before the fix cover 1 to 6, and the docs describe them

## References

- src/plotroom/core/merge_controller.py (`observe_merge`)
- found in a trial on 0.4.0, 2026-12-04; first filed from a trial on 0.3.1

## Notes

- Decision: 2026-12-04, filed and built on mgd43b's go-ahead: "file and build - use a single session for all of it".
- Assumption: review threads are judged as read after the merge, since GitHub records no thread state at the merge time.
