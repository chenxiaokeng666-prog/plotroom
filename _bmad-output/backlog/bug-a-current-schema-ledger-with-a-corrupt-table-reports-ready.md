---
id: 64
type: bug
title: "A current-schema project file with a corrupt table reports ready"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "459"
remote: "https://github.com/mgd43b/plotroom/issues/459"
tracker_status: backlog
---

# A current-schema project file with a corrupt table reports ready

## Description

The running guide says a project whose file is corrupt reports unavailable while healthy projects stay usable. For a file already at the current schema, startup checks only the migration table and what the opening snapshot reads. A damaged page in another table passes: the project reports ready, and the first read of that table fails with `database disk image is malformed`.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Migrate a disposable project file and close it.
2. Damage the root page of an unused table, such as `decisions`.
3. Start the daemon beside a healthy project and request `/readyz/<project>`.

Actual: 200 with `status=ready`. A full `PRAGMA quick_check(1)` reports a b-tree error, and a read of `decisions` raises `database disk image is malformed`.

Expected: the damaged project reports unavailable, and the healthy one stays ready.

Reproduced on main `9a98895` with a daemon test (port 0, temporary data directory): `assert 200 == 503`, on five runs out of five.

## Cause Hypothesis

A change for the backup deadline (74d784a, Refs #23) narrowed the check on a file already at the current revision from a full quick check to the migration table plus the startup snapshot, so that startup does not read every page. The documented promise was not narrowed with it.

## Acceptance Criteria

1. **A damaged table makes its project unavailable**
   **Given** a current-schema project file with a corrupt page in any table
   **When** the daemon has started and its background check of that file has finished
   **Then** that project's readiness reports unavailable and its tools answer `unavailable`, while other projects stay ready
2. **Startup stays as fast as today**
   **Given** a large, healthy project file at the current schema
   **When** the daemon starts
   **Then** the project becomes ready without waiting for a scan of every page
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the project already reports unavailable, with the evidence recorded in Notes; this supersedes 1 to 3

## Boundaries

- A file that needs a migration keeps its current checks and backup.
- A healthy project's readiness is never withdrawn by another project's check.

## References

- parent — none
- Readiness contract — docs/running.md, "If a backup fails or exceeds its 60-second deadline, or if a project file is corrupt"
- Requirement — _bmad-output/initiative-orchestration-control-plane/tickets/epic-server-and-ledger/tickets/story-safe-migrations-across-project-files.md, Description
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "A current-schema SQLite ledger can report ready with an unreadable table"

## Notes

- Assumption: keep the documented promise rather than narrow it. A full quick check runs once per start, after the project is ready, on its own read-only connection; a failure makes the project unavailable. The cost 74d784a avoided stays off the startup path.
- Code locations, for the builder: the current-revision check in `src/plotroom/adapters/store_sqlite/migrate.py`; the startup read in `src/plotroom/app/serve.py`.
- Risk: medium, because a wrong check can withdraw a healthy project.
