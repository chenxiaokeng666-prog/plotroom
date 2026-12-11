---
id: 66
type: bug
title: "The quick start can install Plotroom on an older managed Python whose SQLite is below the floor"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P2
tracker_id: "461"
remote: "https://github.com/mgd43b/plotroom/issues/461"
tracker_status: backlog
---

# The quick start can install Plotroom on an older managed Python whose SQLite is below the floor

## Description

The README's main install path selects Python with `--python 3.14 --managed-python` and says this gives a uv-managed Python with a compatible SQLite. A user who already has an older uv-managed 3.14 keeps it: `--managed-python` only requires a managed interpreter, it does not upgrade one. Older 3.14 patch releases bundle SQLite below Plotroom's floor, so the daemon starts unready. The diagnostic then says to use a uv-managed Python, which the user already has.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. In a uv installation directory holding only managed CPython 3.14.4 (SQLite 3.50.4), follow the quick start.
2. Start the daemon and request `/readyz/<project>`.

Actual: 503, with `SQLite 3.50.4 is below the floor (...); use a uv-managed Python`.

Expected: the quick start installs onto a managed Python with a compatible SQLite, and the diagnostic says how to get one when the current one is too old.

Confirmed on main `9a98895` by reading `uv tool install --help` (`--managed-python` only requires a managed version) and `uv python install --help` (`--upgrade` moves to the latest patch), and by running two managed interpreters on one machine: 3.14.4 bundles SQLite 3.50.4, 3.14.10 bundles 3.53.1.

## Cause Hypothesis

The main path omits the upgrade step that the alternate `uvx` path already has, and the diagnostic text predates the case where the managed Python itself is too old.

## Acceptance Criteria

1. **The quick start gets a current managed Python**
   **Given** a machine with an older managed 3.14 already installed
   **When** the user follows the quick start
   **Then** Plotroom is installed on a Python whose SQLite meets the floor, and the text no longer says `--managed-python` alone guarantees one
2. **The diagnostic names the fix**
   **Given** a daemon on a Python whose SQLite is below the floor
   **When** it reports not ready
   **Then** the message tells a user who already has a uv-managed Python how to get one that meets the floor
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the diagnostic text and the quick-start step
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the quick start already upgrades, with the evidence recorded in Notes; this supersedes 1 to 3

## References

- parent — none
- Install — README.md, "Quick start"
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "The quick-start Python selector can leave the daemon unready"
- Related — https://github.com/mgd43b/plotroom/issues/283 (setup documentation; does not cover the upgrade)

## Notes

- Code locations, for the builder: the floor diagnostic in `src/plotroom/app/sqlite_floor.py`.
- Risk: low, because documentation and a diagnostic only.
