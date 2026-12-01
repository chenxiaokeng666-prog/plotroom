---
id: 13
type: story
title: "Setup and client documentation from the 0.1.1 trial"
parent: epic-clerk-migration
covers: [R6]
after: [9, 10, 11, 12, 2.20, 2.21, 2.22, 2.23, 4.21, 4.22, 4.23]
hitl: true
risk: low
tracker_id: "283"
remote: "https://github.com/mgd43b/plotroom/issues/283"
tracker_status: backlog
---

# Setup and client documentation from the 0.1.1 trial

## Description

The README and docs cover what the trial had to discover: which GitHub token reads a private repository (R2) and the permissions the App needs; plotroom connect --existing-local, shown in --help and used in the client snippets; that lane_ready needs the PR open at that head; the fixed local tokens file and what plotroom token issue writes there; watcher_not_running items and how a long-running plotroom watch clears them; that every role sees every tool and calls are checked; goal_set's text argument; a copy-paste Codex configuration with per-tool approval; the default port and how to change it; Python 3.14 and uvx --managed-python; one lane per worker and archiving; how long the first poll takes. Found in a trial of 0.1.1 on a private repository (2026-11-30) and checked against the code on main fa26935.

## Requirements

Verify: Every item above appears in the README or docs with a working example, plotroom connect --help lists --existing-local, and a person following only the docs sets up a Claude Code and a Codex worker against a local daemon.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-clerk-migration/epic-clerk-migration.md
- Decision: 2026-12-01, from the 0.1.2 trial: also document how flake candidates treat CI policy jobs. A failure annotation under `.github/` is never an unchanged-path candidate, on a PR or across heads, without any setting. On a PR, `ignore_checks` keeps a named job's unchanged-path candidates out, which matters for a policy job whose annotations point outside `.github/`; give an example for that case. Fail-then-pass candidates on the same head do not consult `ignore_checks`. The 0.1.2 trial still saw policy-job candidates, so first check which kind they were.

## Notes

- Built: https://github.com/mgd43b/plotroom/pull/309
