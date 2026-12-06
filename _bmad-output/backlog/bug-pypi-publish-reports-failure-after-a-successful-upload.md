---
id: 2
type: bug
title: "PyPI publish reports failure after a successful upload"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "301"
remote: "https://github.com/mgd43b/plotroom/issues/301"
tracker_status: done
---

# PyPI publish reports failure after a successful upload

## Description

The release workflow's PyPI job uploads the wheel and source archive, then checks PyPI for the verified distribution set and fails when PyPI has not listed them within its retry window. The files are on PyPI, and rerunning the failed job passes. Each release so far has needed that rerun, so a successful publish looks like a failed one until someone checks.

## Reproduction

1. Release run 46676467215 (0.1.2), job `publish_pypi`, step "Verify published PyPI hashes": `Release operation refused: the verified distribution set is incomplete on PyPI`.
2. Minutes later, PyPI's simple index and `pypi/plotroom/0.1.2/json` listed `plotroom-0.1.2-py3-none-any.whl` and `plotroom-0.1.2.tar.gz`.
3. A failed-job rerun of the same run passed.
4. The 0.1.1 release hit the same failure after its upload.

Expected: the job passes once PyPI lists the uploaded files, and fails only when they are really missing or differ.

## Cause Hypothesis

`verify_pypi` polls PyPI's JSON API while files are missing: six attempts, five seconds apart, so a window of about 30 seconds. Both release runs used that loop, so PyPI's listing lagged the upload by longer than that window.

## Acceptance Criteria

1. **A successful upload is reported as a success**
   **Given** an upload that PyPI lists only after a short delay
   **When** the PyPI job verifies the published files
   **Then** it passes once the files appear with the verified hashes, and fails with a clear reason if they do not appear within a bounded time or their hashes differ
2. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction, and one covers each related case the fix touched
3. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, or the report was mistaken, with the evidence recorded in Notes; this supersedes 1 and 2

## References

- parent — none (release process; epic 1 R10 in `_bmad-output/initiative-orchestration-control-plane/tickets/epic-server-and-ledger/epic-server-and-ledger.md`)
- run — https://github.com/mgd43b/plotroom/actions/runs/46676467215

## Notes

- Decision: 2026-12-01, mgd43b: "Yes, file them" (the three release-process fixes found while releasing 0.1.2).
- Built: https://github.com/mgd43b/plotroom/pull/303
- Verification scope, 2026-12-01: Main CI passed before closure. The next release was to verify that PyPI publishing passes on its first attempt. [Closing comment](https://github.com/mgd43b/plotroom/issues/301#issuecomment-7317867855)
