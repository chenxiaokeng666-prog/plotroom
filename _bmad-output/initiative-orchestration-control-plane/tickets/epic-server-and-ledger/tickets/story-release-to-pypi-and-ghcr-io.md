---
id: 11
type: story
title: "Release to PyPI and ghcr.io"
parent: epic-server-and-ledger
covers: [R10]
after: [10, 15]
refined: true
hitl: true
risk: low
tracker_id: "25"
assignee: "mgd43b"
remote: "https://github.com/mgd43b/plotroom/issues/25"
tracker_status: backlog
---

# Release to PyPI and ghcr.io

## Description

release-please on Conventional Commits keeps a release PR; merging it after CI passes publishes wheels to PyPI through trusted publishing and the image to ghcr.io. The owner creates the PyPI project's trusted publisher and allows the workflow to push to ghcr.io.

## Requirements

Verify: A first release publishes plotroom to PyPI and the image to ghcr.io only after CI succeeds on the release commit, and uvx plotroom serve runs from the published wheel.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-server-and-ledger/epic-server-and-ledger.md

## Notes

- Hands on: the release workflow to epic 11's chart publishing (entry 11.5).

### First public release (2026-11-28)

- [Plotroom v0.1.0](https://github.com/mgd43b/plotroom/releases/tag/v0.1.0) points to `c5033a8d84662954237b68d0394eef45e235dee4`. Both locked Python jobs, image, and Helm passed in [main CI attempt 1](https://github.com/mgd43b/plotroom/actions/runs/46186264879) before [public package promotion](https://github.com/mgd43b/plotroom/actions/runs/46187484289). Promotion attempt 1 published the image and Python distributions.
- [PyPI 0.1.0](https://pypi.org/project/plotroom/0.1.0/) lists wheel SHA-256 `f87b8d7609cd8ef88d8badaf6e89efd6be09b6c8ecc24507b0d8b5789ff0a07e` and sdist SHA-256 `3aed626a37209751f20358bbab78089dc7d56cc484d60df9b069c56877302f4e`, both matching the release build. The two Trusted Publishing attestations verified. A clean `uvx` resolved the exact public version, started `plotroom serve` on loopback, passed readiness, and answered an authenticated snapshot.
- An anonymous fresh pull of `ghcr.io/mgd43b/plotroom@sha256:04b98397d15586fa37e7f77d5b15f35ad937282ec4cdb9fa090c4e3aa86540f3` matched the release version, source and revision labels. The pulled image passed local runtime readiness with networking disabled.
- Release Please opened the bot proposal in [PR #246](https://github.com/mgd43b/plotroom/pull/246). The approved CI ran, and the installed Kodus review skipped the bot-authored proposal. The maintainer reissued the identical head in [PR #247](https://github.com/mgd43b/plotroom/pull/247). The installed review completed and the clerk gated the PR with zero closing references.
- [First finalization](https://github.com/mgd43b/plotroom/actions/runs/46186914716) stopped before writes because the installed Kodus summary had truncated the Release Please description. The sanitized description was restored on the merged PR before the next run.
- The [finalization run](https://github.com/mgd43b/plotroom/actions/runs/46187323256) created the release and tag before failing release bookkeeping. The explicit [promotion run](https://github.com/mgd43b/plotroom/actions/runs/46187484289) used the same verified tag and published both packages. After both public artifacts verified, the merged PR was marked `autorelease: tagged`.
