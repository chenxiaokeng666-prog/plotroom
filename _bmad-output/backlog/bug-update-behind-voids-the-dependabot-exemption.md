---
id: 8
type: bug
title: "Updating a behind Dependabot PR voids its merge-gate exemption"
parent: none
covers: []
after: [7]
assignee: ""
refined: false
hitl: false
risk: medium
severity: P3
tracker_id: "344"
remote: "https://github.com/mgd43b/plotroom/issues/344"
tracker_status: in-progress
---

# Updating a behind Dependabot PR voids its merge-gate exemption

## Description

The Merge gate passes a Dependabot PR only while every commit on it is Dependabot's own (rule 4 in `docs/auto-merge.md`, from #338). The ruleset also requires a branch to be up to date with `main`. When `main` moves, `scripts/update_behind.sh` (run by `update-behind.yml` after every push to `main`) merges `main` into each open PR that has auto-merge on and is behind. For a Dependabot PR that merge commit is not Dependabot's, so the gate refuses the PR from then on. Dependabot also stops rebasing a PR once someone else has pushed to it. So a Dependabot PR with auto-merge on can never merge by itself. #320 merged only after two manual `@dependabot rebase` comments and a direct merge.

## Reproduction

1. Dependabot opens a version-bump PR. Its checks pass, and the gate prints `ok (accepted as a Dependabot version bump)`.
2. Auto-merge is turned on, and another PR merges into `main` before this one does.
3. `update-behind.yml` runs `update_behind.sh`, which calls `PUT /pulls/{n}/update-branch`, and GitHub adds a merge commit authored by the token's owner.
4. The gate now refuses the PR, because one of its commits is not Dependabot's.

Expected: a Dependabot PR that falls behind is brought up to date by Dependabot itself, so it stays inside rule 4 and auto-merge can finish it.

## Cause Hypothesis

`update_behind.sh` treats every PR alike. For a PR whose author is the Dependabot app (matched by identity as the gate does, not by a `dependabot/` branch name), it should post `@dependabot rebase` instead of updating the branch, and it should never push a commit to that PR. It should not post again while a request it already made is still pending (Dependabot has not pushed a new head since), so a run of pushes to `main` does not spam the PR. The comment is made with `UPDATE_BEHIND_TOKEN`, whose owner has write access. Whether that fine-grained token can comment needs checking; if it needs another permission, the docs say so.

## Acceptance Criteria

1. **A behind Dependabot PR is rebased by Dependabot**
   **Given** an open PR authored by the Dependabot app, with auto-merge on, that is behind `main`
   **When** `update_behind.sh` runs
   **Then** it comments `@dependabot rebase` on that PR and does not call update-branch for it, and its output says so
2. **No repeated requests**
   **Given** that PR already has a `@dependabot rebase` request from this script newer than its head commit
   **When** `update_behind.sh` runs again
   **Then** it posts nothing new for that PR and says a rebase is already requested
3. **Other PRs are unchanged**
   **Given** a PR not authored by the Dependabot app, including one on a `dependabot/` branch pushed by a person
   **When** `update_behind.sh` runs
   **Then** it updates the branch as it does today, and a failure to read or comment on one PR is a warning that does not stop the rest
4. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction, and tests cover 2 and 3
5. **The rule is documented**
   **Given** `docs/auto-merge.md` and the script's header comment
   **When** a reader looks up how behind PRs are updated
   **Then** both describe the Dependabot path, and the token permissions it needs

## References

- the merge-gate exemption: #338, https://github.com/mgd43b/plotroom/pull/342
- the PR that needed manual rebases: https://github.com/mgd43b/plotroom/pull/320
- the script: scripts/update_behind.sh, .github/workflows/update-behind.yml, docs/auto-merge.md

## Notes

- Decision: 2026-12-03, filed on mgd43b's go-ahead: "File and fix it".
