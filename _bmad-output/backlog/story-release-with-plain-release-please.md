---
id: 4
type: story
title: "Release with plain Release Please: merging the release PR publishes"
parent: none
covers: []
after: []
refined: false
hitl: false
risk: medium
tracker_id: "312"
remote: "https://github.com/mgd43b/plotroom/issues/312"
tracker_status: done
---

# Release with plain Release Please: merging the release PR publishes

## Description

Releasing takes several hand-run steps: a pinned propose dispatch, edited release notes, a pinned finalize dispatch, then manual recovery when finalize fails at its PR-label step (on both 0.1.1 and 0.2.0). Replace this with standard Release Please. Release Please runs on every push to main and opens or updates the release PR when there are unreleased releasable changes. Merging it creates the tag and GitHub release. Publishing to PyPI and ghcr.io then runs from that release with no dispatch and no pinned inputs. Release notes must not close issues, and a release's merge must not depend on main staying still afterward. mgd43b, 2026-12-01: "redesign - quit making things complex".

## Requirements

Verify: on a fixture or dry run, a push to main with a releasable (for example `fix:`) commit opens or updates the Release Please PR, and a push with only non-releasable commits opens none; merging it creates the tag and release at its merge commit and starts publishing with no manual dispatch; a later merge to main does not block the release; the release notes contain no closing keywords; the release PR still passes Merge gate without a Kody review. The next real release (0.2.1 or 0.3.0) is the live check.

## References

- workflow — .github/workflows/release.yml
- release procedure — _bmad-output/initiative-orchestration-control-plane/tickets/epic-server-and-ledger/tickets/story-release-to-pypi-and-ghcr-io-plan.md
- prior fixes — https://github.com/mgd43b/plotroom/issues/299, https://github.com/mgd43b/plotroom/issues/300, https://github.com/mgd43b/plotroom/issues/301

## Notes

- Decision: 2026-12-01, mgd43b: "redesign - quit making things complex". Simplicity wins over the pinned owner-dispatch gates; keep only what standard Release Please and trusted publishing need.
- Built: https://github.com/mgd43b/plotroom/pull/314
- Verified 2026-12-02: release 0.2.1 went from push to publish with no manual step (release run 46850667690).
