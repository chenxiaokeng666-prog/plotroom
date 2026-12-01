---
id: 23
type: bug
title: "merge_refusal items open and close repeatedly for one open PR"
parent: epic-merge-controller
covers: [R5]
after: [5]
refined: false
hitl: false
risk: low
tracker_id: "277"
remote: "https://github.com/mgd43b/plotroom/issues/277"
tracker_status: backlog
---

# merge_refusal items open and close repeatedly for one open PR

## Description

During the trial, merge_refusal items for one open PR opened and closed repeatedly as the controller re-evaluated it. The first step is a test that reproduces it; the fix keeps one item open while the refusal reason holds. Found in a trial of 0.1.1 on a private repository (2026-11-30); not yet reproduced from the code.

## Requirements

Verify: With a fixture PR whose refusal reason holds across several evaluations, one merge_refusal item stays open until the reason clears, and a changed reason updates it rather than closing and reopening.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/284
