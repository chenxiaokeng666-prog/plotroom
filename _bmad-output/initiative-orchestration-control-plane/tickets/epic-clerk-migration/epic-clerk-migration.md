---
tracker_id: "9"
remote: https://github.com/mgd43b/plotroom/issues/9
type: epic
title: "Clerk migration"
parent: initiative-orchestration-control-plane
covers: [R23]
sources: []
companions:
  - _bmad-output/initiative-orchestration-control-plane/architecture-orchestration-control-plane/architecture-orchestration-control-plane.md
after: []
refined: true
risk: low
---

# Clerk migration

## Description

The clerk's markdown ledger and triggers are imported through the server's commands, and the clerk runs its merge sweep and triggers on plotroom's MCP calls with no cutover day.

## Outcome

The clerk moves from markdown files onto plotroom without a cutover day.

## Requirements

- R1 (parent R23; spine AD-3, AD-15): plotroom import loads the clerk's triggers.md and ledger.md through the running server's commands as orchestrator, fired triggers as fired, prose triggers as items to bind, and a second import changes nothing.
- R2 (parent R23): The clerk runs its merges and triggers on plotroom's tools for a working day, after which the hand-run clerk is retired from the repository.
- R3 (parent R23; decision 2026-11-30): Each observed merge is recorded with its merge commit, merge time, the merger's login and whether GitHub auto-merge was armed, by whom and when, within one poll of the merge.
- R4 (parent R23; decision 2026-11-30): One call lists the project's PRs with number, title, head SHA and branch, state, draft, merge state, labels, merge time, merge commit, merger, auto-merge and owning lane.
- R5 (parent R23; decision 2026-11-30): When main's latest completed CI run goes red, the orchestrator gets one item naming the run, the failing jobs and tests and a short log excerpt for each failing test, with the full job logs kept where the orchestrator can read them.
- R6 (parent R23; decision 2026-11-30): When a lane's PR merges, the lane's worker is told once through its configured channel, and the route for Claude and Codex workers is set up from documented configuration.

## Constraints

- From the initiative: C1 (the clerk decides nothing), C7.
- From the spine: AD-3, AD-8 and AD-15 bind this epic's stories.

## Done when

- `plotroom import` loads a sample ledger and triggers file through the server's commands, with fired triggers as fired and prose triggers as next items.
- The clerk session runs its sweep and triggers on plotroom's tools for a working day.
- No file outside tests/fixtures tells a session to run the hand-run clerk's scripts, and the copied clerk skill is gone.

## Boundaries

- Out: changing the clerk's role.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/initiative-orchestration-control-plane.md, Requirements R23
- architecture — _bmad-output/initiative-orchestration-control-plane/architecture-orchestration-control-plane/architecture-orchestration-control-plane.md

## Notes

- Waits on epic-server-and-ledger, story by story, for: the writer-rule table, lanes and wait().
- Waits on epic-briefs-and-checklists, story by story, for: checklist rows for imported post-merge steps.
- Waits on epic-triggers, story by story, for: trigger records and fired state.
- Waits on epic-merge-controller, story by story, for: MERGE next items and merge_gate for the clerk's sweep.
- Unknown: What the clerk's ledger.md holds (checklists, decisions or asks would add epics 6 and 7 as prerequisites); the clerk spike in epic 1 answers it.
- Decision: 2026-11-22, build order 1 (triggers import, the tracer), 2 (ledger import, waiting on the clerk spike for what live ledgers hold), 3 (a person runs the clerk on plotroom for a working day), 4 (retire the hand-run clerk), with a refactor sweep (5) and an end-to-end suite (6). Prerequisites are story by story, with no whole-epic gate.
- Decision: 2026-11-22, from the set check: imported FIRED triggers use an orchestrator-only imported_fired argument and imported checklist rows an orchestrator-only checklist_import; fire-time message fields import as fixed text; epic 6's checklists replace the clerk's catch-all merge trigger; retiring the clerk keeps a pinned safemerge.sh under tests/fixtures.
- Native acceptance dependency: #110 supplies the working-day clerk evidence required by R2 and the working-day Done-when criterion.
- Decision: 2026-11-30, mgd43b chose "Add to epic 9" for the clerk-parity gaps found in a trial of 0.1.1 (R3-R6). Entries 9-12 build them, and entry 13 documents what the trial had to discover; all five come before the working-day pilot (entry 3, #110), which now waits on them.
