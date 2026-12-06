---
id: 34
type: bug
title: "With wait_for_main_tip on, the merge gate refuses most calls when polls are longer than the tip grace"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "405"
remote: "https://github.com/mgd43b/plotroom/issues/405"
tracker_status: done
---

# With wait_for_main_tip on, the merge gate refuses most calls when polls are longer than the tip grace

## Description

0.4.4 (#401, Refs #398) added `wait_for_main_tip`, which is off by default. With it on, `_rule_main_tip` in `src/plotroom/core/merge_gate.py` refuses with `main_tip_unfinished` ("the main CI read is older than the tip grace period") whenever the stored main CI read is older than `main_tip_grace_seconds`, which defaults to 90. The stored read is renewed once a poll. When `poll_seconds` is longer than the grace, the stored read is past the grace for most of each poll, so the gate refuses otherwise mergeable pull requests for most of the time.

A pinned call does not recover either. `Ledger.merge_gate` in `src/plotroom/core/ledger.py` returns the stored verdict when it is not MERGE, before it runs the live confirm (`confirm_merge_gate`). The live recheck therefore runs only when the stored read is inside the grace. Verdicts the daemon recomputes in `src/plotroom/core/merge_controller.py` more than one grace after the main read, within one poll, refuse too. So a merge-ready item can open and close inside one poll.

The key does two jobs: it is the maximum age of the main CI evidence and the wait for a CI run to be dispatched on a new tip. Raising it, which is the only workaround today (600 s works at a 300 s poll), lets an unpinned read or a merge-ready item rest on a main read from before a merge for a full poll, and makes a tip that never gets a run wait 10 to 15 minutes instead of about 5.

Seen on 0.4.4 in a trial on 2026-12-05, before any upgrade, with the published 0.4.4 `Ledger.merge_gate` against a copy of a private consumer repository's ledger. With a 300 s poll (79 polls, median gap 300 s, 262 to 343 s) and one otherwise mergeable pull request, pinned calls with the stored main read 30 or 89 s old returned MERGE after a live recheck. At 91, 150 and 290 s they returned REFUSE `main_tip_unfinished` and the live recheck did not run. That is about 70% of the time. The default `poll_seconds` is 60, which is inside the default grace, so default settings are not affected.

## Acceptance Criteria

1. **A pinned call is not refused for the age of the stored read alone**
   **Given** `wait_for_main_tip` on, an otherwise mergeable pull request and a stored main CI read older than its allowed age, with main's tip dispatched and green
   **When** a call to `merge_gate` pinned to the head is made
   **Then** it rereads main's CI live and returns MERGE. It does not return the stored refusal
2. **Evidence age and dispatch wait are separate**
   **Given** any `poll_seconds`
   **When** the gate judges a tip that has no CI run yet, and separately judges the age of the stored main read
   **Then** the dispatch wait and the allowed evidence age are separate limits: either two settings, or the evidence age is derived from the poll period. Neither limit forces the other to grow
3. **Unpinned readers stay safe**
   **Given** a merge on main after the stored main read
   **When** an unpinned `merge_gate` call or the merge-ready item is evaluated
   **Then** it never reports MERGE on a main read older than the allowed evidence age, as today
4. **Config cannot make the gate refuse by construction**
   **Given** a configuration where the allowed evidence age is shorter than the poll period
   **When** the daemon starts
   **Then** it rejects the configuration with a clear message, or derives a value that works. It does not start and refuse most calls
5. **Tests and docs**
   **Given** the test suite and `docs/features.md`
   **When** a reader looks up `wait_for_main_tip` and its settings
   **Then** tests that fail before the fix cover 1 to 4 (including a poll of 300 s), and the docs say how the settings relate to `poll_seconds`

## References

- src/plotroom/core/merge_gate.py
- src/plotroom/core/ledger.py
- src/plotroom/core/merge_controller.py
- src/plotroom/app/config.py
- docs/features.md
- related: #398, #401
- found in a trial on 0.4.4, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "Yes, file it".
- Upgrade guidance for a consumer with `poll_seconds` above 90 until this lands: keep `wait_for_main_tip` off, or raise `main_tip_grace_seconds` above the poll period and accept the wider evidence window.
- Verification scope, 2026-12-05: The trial verified pinned rechecks and dispatch expiry against a copy of its ledger. Tests covered unpinned reads and configuration. The measured dispatch lag informed the updated guidance in `docs/running.md`. [Closing comment](https://github.com/mgd43b/plotroom/issues/405#issuecomment-7443752149)
