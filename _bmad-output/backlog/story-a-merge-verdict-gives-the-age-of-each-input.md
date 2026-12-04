---
id: 15
type: story
title: "A merge verdict gives the age of each input"
parent: none
covers: []
after: []
refined: false
hitl: false
risk: low
tracker_id: "367"
remote: "https://github.com/mgd43b/plotroom/issues/367"
tracker_status: backlog
---

# A merge verdict gives the age of each input

## Description

A merge verdict's `as_of` is the oldest timestamp among the snapshot inputs in its watermark (`GATE_AS_OF_IS` in `src/plotroom/core/merge_gate.py`), which can include inputs a rule never evaluated when an earlier rule refused first. In a trial, that was the pull request row, which `pull_max_age` allows to be up to (60 + 2) times `poll_seconds` old, while the checks were minutes old. An operator read `as_of` as the age of all the evidence and took a REFUSE for a stale read. The verdict should say which input is oldest, and how old each input is, so `as_of` cannot be misread.

## Requirements

Verify: a verdict names the input its `as_of` comes from (pull request, list poll, checks, statuses, comparison, main, and so on) and carries each input's own observation time or age. An existing client that reads only `as_of` sees no change in its value. `docs/tools.md` explains the fields. Tests cover a verdict whose oldest input is the pull row and one whose oldest input is main.

## References

- src/plotroom/core/merge_gate.py (`GATE_AS_OF_IS`, `evaluate_gate`)
- found in a trial on 0.3.1, 2026-12-04

## Notes

- Decision: 2026-12-04, filed on mgd43b's go-ahead: "File all four".
