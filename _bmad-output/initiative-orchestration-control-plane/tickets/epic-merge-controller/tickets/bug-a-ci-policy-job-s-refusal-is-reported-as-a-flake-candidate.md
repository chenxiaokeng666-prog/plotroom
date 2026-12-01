---
id: 22
type: bug
title: "A CI policy job's refusal is reported as a flake candidate"
parent: epic-merge-controller
covers: [R6]
after: [6]
refined: false
hitl: false
risk: low
tracker_id: "276"
remote: "https://github.com/mgd43b/plotroom/issues/276"
tracker_status: backlog
---

# A CI policy job's refusal is reported as a flake candidate

## Description

Any failure annotation on a file the PR did not change opens a pr_unchanged_test candidate, so a repository's merge-policy job that refuses while main is red (annotation path in the workflow folder, title the job name) is reported as a flaky test. Found in a trial of 0.1.1 on a private repository (2026-11-30) and checked against the code on main fa26935.

## Requirements

Verify: A fixture policy job that fails on an untouched workflow path opens no flake candidate when configured as a policy or ignored check, and a real test failure outside the PR's files still opens one.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/284
