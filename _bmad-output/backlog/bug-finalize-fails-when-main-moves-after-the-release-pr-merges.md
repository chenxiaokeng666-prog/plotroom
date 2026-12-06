---
id: 1
type: bug
title: "Finalize fails when main moves after the release PR merges"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "300"
remote: "https://github.com/mgd43b/plotroom/issues/300"
tracker_status: done
---

# Finalize fails when main moves after the release PR merges

## Description

The release workflow's finalize step only tags and publishes when the merged Release Please PR's merge commit is still `main`'s tip, with a green CI run on it. Any merge to `main` between the release PR's merge and finalize makes finalize impossible, and the release has to be finished by hand (tag, GitHub release, then the publish path). A release should still finalize at its release commit after unrelated docs-only merges, or the workflow should prevent those merges while a release is pending.

## Reproduction

1. Release PR #295 (0.1.2) merged at `45c02dc`.
2. Before finalize ran, README PR #297 merged at `bed4551`.
3. Main's CI run on `45c02dc` (46672330845) was still pending in the `ci-refs/heads/main` concurrency group, with no jobs started, and GitHub replaced it when `bed4551`'s run queued, so `45c02dc` never had a green push run. `cancel-in-progress` applies only to pull requests, so this was the pending-run replacement, not a cancellation of a running job.
4. Finalize requires `reviewed_sha` to equal the dispatch commit (main's tip) and the release PR's merge commit to equal `reviewed_sha`. Both can't hold, so finalize could not run.
5. Workaround used on 2026-12-01: GitHub release and tag `v0.1.2` created by hand at `bed4551`, #295 relabeled `autorelease: tagged`, then `release.yml` with `publish=true` (run 46676467215).

Expected: 0.1.2 finalizes at its release commit, or the docs-only merge waits until the release is finalized.

## Cause Hypothesis

Two separate causes. First, the release tooling treats "the reviewed commit is main's current tip" as an invariant for every build and finalize path, and nothing holds merges while a release PR is merged but not finalized. Second, main's CI concurrency group keeps only one pending run, so a release commit whose run is still waiting loses that run when a newer commit lands.

## Acceptance Criteria

1. **A release can finalize after a merge lands on main**
   **Given** a merged Release Please PR and a later merge to main before finalize
   **When** the owner finalizes the release
   **Then** the release tag points at the release PR's exact merge commit, that commit has a green CI run, the GitHub release uses that tag and the published artifacts are built from that commit; or the later merge is held until finalize finishes. Either way the owner needs no manual tag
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
- release procedure — `_bmad-output/initiative-orchestration-control-plane/tickets/epic-server-and-ledger/tickets/story-release-to-pypi-and-ghcr-io-plan.md`, Release Please operator modes
- release — https://github.com/mgd43b/plotroom/releases/tag/v0.1.2

## Notes

- Decision: 2026-12-01, mgd43b: "Yes, file them" (the three release-process fixes found while releasing 0.1.2).
- Built: https://github.com/mgd43b/plotroom/pull/303
- Verification scope, 2026-12-01: Main CI passed before closure. The next release was to verify that other merges wait while the release is pending. [Closing comment](https://github.com/mgd43b/plotroom/issues/300#issuecomment-7317865542)
