---
id: 35
type: bug
title: "A roll-up job whose failed step has another name is not seen as a roll-up"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "407"
remote: "https://github.com/mgd43b/plotroom/issues/407"
tracker_status: backlog
---

# A roll-up job whose failed step has another name is not seen as a roll-up

## Description

0.4.4 (#400, Refs #396) leaves a generic roll-up job out of flake candidates when another failed job in the same attempt already opened one. `src/plotroom/adapters/github/ci.py` sets `checks_dependencies` only when every failed step's name is one of three fixed names ("check job results", "check matrix results", "check ci results"). `is_rollup_job` in `src/plotroom/core/merge_flakes.py` falls back to the job's name ("ci checks", "roll-up", "rollup") only when `checks_dependencies` is None, that is, when no failed step is known. A roll-up whose failed step has any other name gets `checks_dependencies = False`, so it is never treated as a roll-up, even when the job itself is named "CI checks".

Seen in a trial on 0.4.4 on a private consumer repository, 2026-12-05: the roll-up job is named "CI checks" and has one step, "Every check passed". In 3 of 3 failed roll-ups that have step metadata, `checks_dependencies` was False. A roll-up candidate from before the upgrade is still open.

## Acceptance Criteria

1. **A roll-up is recognized by more than three step names**
   **Given** a failed job that only reports that the jobs it needs failed (one failed step, the runner's generic exit message, no annotation that names a test), with a step name other than the three fixed ones
   **When** flake candidates are derived
   **Then** it is treated as a roll-up when another failed job in the same attempt already opened a candidate
2. **Named roll-ups are recognized when steps are known**
   **Given** a failed job named "CI checks", "roll-up" or "rollup" whose failed step name is known
   **When** flake candidates are derived
   **Then** the name counts as it does when no step is known
3. **A real failure is not hidden**
   **Given** a failed job that runs tests or a build and has a failed step of its own
   **When** flake candidates are derived
   **Then** it opens its own candidate, as today
4. **Tests and docs**
   **Given** the test suite and `docs/features.md`
   **When** a reader looks up how roll-ups are recognized
   **Then** tests that fail before the fix cover 1 to 3, and the docs say how a roll-up is recognized (and how a repository can name its own, if that is the chosen fix)

## References

- src/plotroom/adapters/github/ci.py
- src/plotroom/core/merge_flakes.py
- docs/features.md
- related: #396, #400
- found in a trial on 0.4.4, 2026-12-05

## Notes

- Decision: 2026-12-05, filed on mgd43b's go-ahead: "File all seven"; to be built in one Claude session as a single PR ("i want it in a single PR").
