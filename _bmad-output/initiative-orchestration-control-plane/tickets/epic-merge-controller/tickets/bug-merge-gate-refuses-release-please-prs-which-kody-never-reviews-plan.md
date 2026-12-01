---
title: 'Merge gate passes a Release Please version-bump PR without a Kody review'
type: bugfix
ticket: '26'
created: '2026-12-01'
status: built
baseline_revision: '8a6c41042969bb0cd49054fbedaab5b7cbcad370'
route: full
route_source: auto
risk: medium
review: ''
review_source: ''
lenses_ran: []
review_loop_iteration: 0
context: ['AGENTS.md', 'docs/auto-merge.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Release PR #295 got CI but no Kody review (Kody skips PRs the Actions app opens), so `Merge gate` could not pass and the owner had to bypass the ruleset.

**Approach:** `scripts/merge_gate.py` passes a PR with no Kody review when it is provably the Release Please version bump: same-repository head branch `release-please--branches--main--components--plotroom`, base `main`, and a diff of only the four release files whose version-file lines are version lines. Everything else still needs Kody.

## Boundaries & Constraints

**Always:** Fail closed on any unreadable or truncated answer. Keep the exemption in main's copy of the script (the workflow already runs only that copy). Run the snapshot and expected-head checks on the exempt path. A refused exemption falls back to today's Kody message.

**Never:** Exempt on the branch name alone, a fork, a rename, an added or removed file, or a patch that changes anything but a version line in `pyproject.toml`, `uv.lock` or `.release-please-manifest.json`. No author check (a different token owner must not silently break the release path). No change to the Kody rule for other PRs.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected | Error handling |
|---|---|---|---|
| Release PR | branch exact, same repo, 4 files, version-only patches, changelog any text | pass, no Kody run needed | none |
| Other branch name | same diff | refused with the Kody message | none |
| Fork | `isCrossRepository` true | refused (Kody) | none |
| Extra file | any fifth path, or a rename from one | refused (Kody) | none |
| Dependency edit | `pyproject.toml` or `uv.lock` patch with a non-version line | refused (Kody) | none |
| No patch | file too large for GitHub to show a patch | refused (Kody) | none |
| Head moves while read | snapshot differs | GateError, fail closed | existing |

</frozen-after-approval>

## Code Map

- `scripts/merge_gate.py` -- `QUERY` adds `headRefName baseRefName isCrossRepository`; `read_commits` returns them; `evaluate` tries the exemption before the early "no reviewed commit" return. New `release_please_only`. Reuse `_changed_paths`, `PAGE`, `FILES_MAX`, `check_snapshot`.
- `tests/test_merge_gate.py` -- `Fake`, `payload`, `judge`; `tests/test_merge_gate_*.py` call `read_commits`/`evaluate`.
- `docs/auto-merge.md` -- rule section.
- Do not touch `.github/workflows/ci.yml`'s judge selection.

## Tasks & Acceptance

**Execution:**
- [ ] `scripts/merge_gate.py` -- add `release_please_only` and wire it into `evaluate` -- the fix
- [ ] `tests/test_merge_gate.py` -- fixtures for each matrix row, plus the reproduction (#295's real four-file diff) -- proves fix and each related case
- [ ] `docs/auto-merge.md` -- document rule 3 and its limits

**Acceptance Criteria (refined):**
- Given a PR from `release-please--branches--main--components--plotroom` in this repository to `main` whose diff is only `pyproject.toml`, `uv.lock` and `.release-please-manifest.json` version lines plus any `CHANGELOG.md` edit, when Merge gate runs with no Kody review, then it prints `ok`.
- Given any other PR, a fork, another branch name, any other file, a rename, or a non-version line in a version file, when it has no Kody review, then it refuses exactly as before.
- Given a read error, a truncated file list or a moved head, then the gate refuses.
- Given #295's file list, the test fails on the old code and passes on the new.

## Implementation Notes

- Decision: the exemption is by content of the diff, not by author, because the diff is what Kody would have reviewed; a human-pushed branch of that name with only version lines carries nothing to review.

## Plan Change Log

## Review Triage Log

## Design Notes

The release PR can carry hand edits to `CHANGELOG.md` (#295 did), so the changelog is allowed any change. The three version files must show only `version` lines, so a dependency edit cannot ride along.

## Verification

**Commands:**
- `uv run pytest tests/test_merge_gate.py tests/test_merge_gate_rule1.py tests/test_merge_gate_rule2.py tests/test_merge_gate_rule5.py tests/test_merge_gate_main.py` -- expected: pass
- Built: https://github.com/mgd43b/plotroom/pull/303
