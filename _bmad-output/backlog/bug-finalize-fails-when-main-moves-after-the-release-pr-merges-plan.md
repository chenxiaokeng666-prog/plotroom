---
title: 'Hold merges to main from the release PR merge until the release run ends'
type: bugfix
ticket: 'bug-finalize-fails-when-main-moves-after-the-release-pr-merges'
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

**Problem:** Finalize and publish require the release PR's merge commit to be main's tip with a green push CI run (`deploy/release_candidate.py` `prove`; `deploy/release_publish.py` `owner_dispatch`). README PR #297 merged between the release merge and finalize, and GitHub replaced the release commit's pending CI run, so 0.1.2 was tagged by hand at the wrong commit.

**Approach:** Keep the invariant and stop main from moving. `Merge gate` refuses every PR while (a) a merged Release Please PR from this repository is labeled `autorelease: pending`, or (b) a `Release preview` run that finalizes or publishes is queued or running. The rerun workflow re-evaluates open PRs when a release run completes, so the hold lifts by itself.

## Boundaries & Constraints

**Always:** Fail closed on an unreadable hold read. Count only PRs merged into `main` from the Release Please branch of this repository. Leave `prove`, `owner_dispatch` and the finalize/publish code unchanged.

**Never:** No tag or release write, no dispatch. Do not hold on an open release PR (Release Please labels it pending at creation). Do not relax the main-tip invariant: a build from an old commit needs a different trust model.

## I/O & Edge-Case Matrix

| Scenario | State | Expected | Error handling |
|---|---|---|---|
| Release merged, not finalized | a merged RP PR labeled pending | every PR refused with the PR number | none |
| Finalize/publish running | queued or in-progress run titled `Release finalize` or `Release publish`, on `main` | every PR refused | none |
| Open release PR | open, labeled pending | no hold | none |
| Finalized, run done | label is `tagged`, no live run | no hold | none |
| Preview, propose or candidate run | live run titled otherwise | no hold | none |
| Fork PR or other branch merged with the label | head not the RP branch of this repository | no hold | none |
| Read fails or lists are longer than a page | | gate refuses | fail closed |

</frozen-after-approval>

## Code Map

- `scripts/merge_gate.py` -- new `release_hold`, called from `evaluate` for every PR; GraphQL for merged labeled PRs, REST for release runs.
- `tests/test_merge_gate.py` and siblings -- `Fake` routes the hold query to an empty default.
- `.github/workflows/release.yml` -- `run-name` that names the mode.
- `.github/workflows/ci.yml` -- `merge-gate` job gains `actions: read`.
- `.github/workflows/merge-gate-rerun.yml` -- `workflow_run` also on `Release preview`.
- `docs/auto-merge.md`, `docs/releasing.md` is not owned: operator text goes in `docs/auto-merge.md` and the release plan's operator notes.

## Tasks & Acceptance

**Execution:**
- [ ] `scripts/merge_gate.py` -- add the hold -- the fix
- [ ] `.github/workflows/release.yml`, `ci.yml`, `merge-gate-rerun.yml` -- run name, permission, lift trigger
- [ ] `tests/test_merge_gate.py`, `tests/test_repo_config.py` -- matrix rows and workflow assertions
- [ ] `docs/auto-merge.md`, release plan operator notes -- hold, escape, post-merge steps

**Acceptance Criteria (refined):**
- Given the reproduction (a merged release PR labeled pending, then a docs PR), when the docs PR's gate runs, then it refuses naming the release PR, so main cannot move before finalize.
- Given the label is `tagged` and the release run has ended, then the next gate run passes the hold.
- Given a release run is queued or in progress, then the gate refuses until it completes, so publish's main-tip check still holds.
- Given a release run completes, then the rerun workflow re-evaluates every open PR.
- Given the owner removes the label or bypasses the ruleset, then a release that cannot finalize does not freeze main.

## Implementation Notes

- Decision: hold rather than finalize at an older commit. Both `owner_dispatch` (workflow SHA equals the reviewed SHA) and `prove` (reviewed SHA is main's tip, with its own green push run) would need a new trust model; the hold also keeps the release commit's pending CI run from being replaced.
- The hold depends on the ruleset's strict up-to-date rule: a PR already green when the release merges falls behind, needs a fresh CI run, and that run's gate reads the live state.
- Known gap (review of #303): a PR whose gate was already green stays mergeable when a standalone `publish` or recovery run starts, since that moves neither main nor the PR. Closing it needs a merge-time check or a refresh of green gates at publish start; left for the owner to decide, documented in `docs/auto-merge.md`.
- Limits: a failed publish left unretried while other PRs merge needs a manual release; the operator reruns the failed jobs before merging anything else.

## Plan Change Log

## Review Triage Log

## Design Notes

Release Please applies `autorelease: pending` at PR creation and Plotroom's finalize flips it to `tagged` before publish starts, so the label alone ends the hold too early; the run-title check covers publish.

## Verification

**Commands:**
- `uv run pytest tests/test_merge_gate.py tests/test_repo_config.py` -- expected: pass
- `actionlint .github/workflows/*.yml` -- expected: clean
- Built: https://github.com/mgd43b/plotroom/pull/303
