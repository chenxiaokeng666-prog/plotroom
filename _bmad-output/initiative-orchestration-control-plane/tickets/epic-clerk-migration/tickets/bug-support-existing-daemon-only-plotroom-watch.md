---
id: 8
type: bug
title: "Support existing-daemon-only plotroom watch"
parent: epic-clerk-migration
covers: [R2]
after: [1, "1.9"]
refined: false
hitl: false
risk: medium
tracker_id: "256"
remote: "https://github.com/mgd43b/plotroom/issues/256"
tracker_status: backlog
---

# Support existing-daemon-only plotroom watch

## Description

Rearming a local watcher with a config can start a fresh daemon after an intentional stop. Provide an explicit existing-local watch mode for the cutover procedure while preserving ordinary watch behavior.

## Reproduction

On verified main 781d11c2, the documented local watch rearm against a deliberately stopped disposable daemon publishes a new ready listener. The existing-local stdio connector refuses against the same stopped fixture. Existing watch tests pass but do not establish this opt-in boundary.

## Cause Hypothesis

The watch command starts the ordinary stdio connector and cannot request its existing-local daemon check.

## Acceptance Criteria

1. Expose an explicit existing-local option on watch. With a stopped local daemon and an otherwise valid config and local credential, a real CLI invocation fails without starting a daemon or publishing a listener. Reuse existing-local validation and keep the same local-only credential and endpoint rules.
2. With an already running local daemon, the option resumes from the supplied cursor and returns the next visible item and correct resume cursor. Preserve wait and wake behavior and refusal if the daemon stops.
3. Preserve ordinary local watch auto-start and explicit remote watch behavior. Add deterministic disposable regressions for both Python versions without starting a pilot.
4. Document the opt-in rearm invocation in the clerk guidance and hand it off for the private pilot packet. Leave pilot execution and the existing #110 acceptance criteria and links unchanged.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-clerk-migration/epic-clerk-migration.md, R2
- existing-local selector — https://github.com/mgd43b/plotroom/issues/108
- watch behavior — https://github.com/mgd43b/plotroom/issues/21
- verified baseline CI — https://github.com/mgd43b/plotroom/actions/runs/46303024766
