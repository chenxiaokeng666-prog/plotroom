---
title: 'Release with plain Release Please: merging the release PR publishes'
type: feature
ticket: 'story-release-with-plain-release-please'
created: '2026-12-02'
status: in-review
baseline_revision: 'fcfb4fbef0a127801c2382fa7fbe2ef783ee4283'
route: full
route_source: pinned
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Releasing takes a pinned propose dispatch, hand-edited notes, a pinned finalize dispatch, and manual recovery when finalize fails (0.1.1 and 0.2.0). mgd43b, 2026-12-01: "redesign - quit making things complex".

**Approach:** Standard Release Please. Every push to main runs the pinned official action, which opens or updates the release PR. Merging that PR creates the tag and GitHub release at the merge commit, and the same workflow run then builds and publishes to ghcr.io and PyPI from that commit. A manual dispatch by tag is kept only to publish an existing tag again.

## Boundaries & Constraints

**Always:** Keep publishing in `release.yml` (the PyPI trusted publisher is bound to that file name). Keep the two-architecture image, the hash and provenance checks, and the PyPI listing wait. Keep Merge gate's Release Please exemption (#299). No `cancel-in-progress: true` near publishing.

**Never:** No live release, tag or publish while building. No pinned-input gates, owner-dispatch checks, main-tip checks or merge hold (#300). No closing keywords in release notes.

</frozen-after-approval>

## Code Map

- `.github/workflows/release.yml` -- replaced: `release-please` job on push to main; `plan`, two native builds, `publish_ghcr`, `publish_pypi` chained from its outputs; `workflow_dispatch` with a `tag` input for republishing.
- `deploy/release_publish.py` -- keeps bundle, GHCR, PyPI verification; loses owner dispatch, CI proof and re-check hooks; gets a tag-to-commit check.
- `deploy/release_candidate.py` -- keeps the build and the helpers `chart_release.py` imports (`prove`, `github`, `archive`, `run`, `BUILD_ENV`); `build()` and the CLI lose the CI arguments.
- `deploy/release_please_gate.py`, `deploy/release_please_ops.cjs`, `deploy/release-please/`, `tests/test_release_please_*` -- deleted.
- `release-please-config.json` -- adds `"changelog-type": "github"` so `Refs #n` footers cannot become "closes #n".
- `scripts/merge_gate.py` -- removes the release hold, keeps `release_please_only`; `.github/workflows/merge-gate-rerun.yml` no longer listens for the release workflow; `.github/workflows/ci.yml` drops the Release Please adapter step.
- `docs/releasing.md`, `docs/auto-merge.md`, the release plan under `_bmad-output/initiative-orchestration-control-plane/` -- operator notes for the new flow.

## Tasks & Acceptance

**Execution:**
- [x] `.github/workflows/release.yml` -- rewrite as above -- one trigger-to-publish chain
- [x] `deploy/release_publish.py`, `deploy/release_candidate.py` -- strip the pinned-input gates -- publishing starts from a tag and a commit
- [x] delete the Release Please operations scripts, their tests and the lock package -- replaced by the pinned action
- [x] `release-please-config.json` -- notes without closing keywords
- [x] `scripts/merge_gate.py`, `merge-gate-rerun.yml`, `ci.yml`, tests -- drop the hold and the adapter test
- [x] docs and release plan -- new flow, one-time settings, republish

**Acceptance Criteria:**
- Given a push to main with releasable commits, when the workflow runs, then the release PR is opened or updated and nothing publishes.
- Given the release PR merges, when the workflow runs, then `release_created` starts both builds at the merge commit with no dispatch input, then GHCR, then PyPI.
- Given another PR merges right after, then the release is not held, blocked or built from the wrong commit.
- Given Release Please notes for commits with `Refs #n`, then they contain no "closes".
- Given the release PR (branch, base, only the four release files), then Merge gate passes it without a Kody review.
- Given a failed publish, when `tag` is dispatched, then the build and publish run again from that tag's commit and accept existing identical registry content.

## Implementation Notes

- Settings (read, not changed): Actions may open PRs; PyPI's trusted publisher is bound to `release.yml`, environment Any, so publishing stays in that file. A release PR opened with the default token starts no CI or Merge gate (seen on #311), so the workflow uses `secrets.UPDATE_BEHIND_TOKEN || github.token` (the existing token, same scopes; coordinator decision 2026-12-02, no new secret).
- `release-please-action` v5.0.0 pinned by SHA; it bundles release-please 17.6.0, the version the repository used before. Its `sha` output is the PR's merge commit.
- No workflow-level concurrency: a pending release run replaced by a newer one would be lost; only the short `release_please` job serializes, and Release Please acts on current state.
- The CI-run proof is dropped: the release PR already passed the required checks, up to date with main. The tag-to-commit and version-file checks stay.
- Dispatch skips `release_please`, so each later job's `if` names its needs (a skipped ancestor would skip them); the workflow-shape test asserts it.
- Outside the owned paths, needed to stay green: `ci.yml` (adapter test step), `merge-gate-rerun.yml` and `merge_gate_rerun.py` (release listener and docstring).
- Superseded and left for the ticketer: `bug-finalize-fails-when-main-moves-after-the-release-pr-merges`.

## Plan Change Log

## Review Triage Log

## Verification

**Commands:**
- `actionlint .github/workflows/*.yml` -- expected: no findings
- `uv run pytest -n 4 tests/test_release_publish.py tests/test_release_index.py tests/test_release_candidate.py tests/test_merge_gate*.py tests/test_chart_release.py` -- expected: pass
- `uv run ruff check deploy scripts tests && uv run ruff format --check deploy scripts tests` -- expected: pass

**Manual checks (done):**
- Offline, the pinned release-please 17.6.0 renders a `Refs #n` footer as "closes [#n]" with default notes; `changelog-type: github` builds notes from GitHub's generate-notes (read-only call for v0.2.0: no "closes") and `PullRequestBody` parses the resulting body back to one release with the right version and the full notes.
