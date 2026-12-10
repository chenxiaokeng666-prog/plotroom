---
id: 54
type: bug
title: "A PR with 300 or more changed files never passes the overlap rule, and its reason says to update the branch"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
---

# A PR with 300 or more changed files never passes the overlap rule, and its reason says to update the branch

## Description

The overlap rule hits GitHub's 300-file compare cap whenever either side of the comparison has 300 or more changed files: the PR's own side or the default branch's side. The reason always says the PR's merge base is far behind and that updating the branch will help. For a PR that itself changes 300 or more files, that is wrong. Updating the branch does not change the PR's own file count, so the PR refuses with `overlap_unreadable` for good, even when it is up to date with the default branch.

## Reproduction

This was found by reading the code while investigating the trial's 300-file cap refusals, not seen in the trial. The trial's cap refusals were all on the default branch's side: a PR about 1,470 commits behind, with 3 changed files. Updating that PR cleared them.

With a mock GitHub, on main:

1. Open a PR whose head changes 300 files and whose merge base is 2 files behind the default branch's tip.
2. Let the poller read the PR's comparison.
3. Read `merge_gate` for the PR.

Actual: the comparison is stored as unreadable with the 300-file cap cause. `merge_gate` refuses with `overlap_unreadable`: GitHub's compare lists at most 300 changed files and the PR's merge base is that far behind the default branch; update the branch so the merge base moves. After the branch is updated, the refusal is the same.

Expected: the PR reaches an overlap verdict, or a refusal that names the PR's own size, not its distance from the default branch.

A scratch probe of the comparison read on main gave the first half of this result. Merge base 2 files behind, PR side 300 files: stored unreadable, cause `files_cap`.

## Cause Hypothesis

The comparison reads two compares from the merge base, one to the PR's head and one to the default branch's tip, and stops at the cap on either. There is one cap cause and one message, written for the default-branch side. GitHub's pull request files endpoint pages its list, 100 files a page, and the poller already reads it for other uses, but the overlap rule does not use it.

`src/` on main is identical to v0.7.0.

## Acceptance Criteria

1. **A large PR that is up to date reaches a verdict**
   **Given** an open PR with 300 or more changed files, within what GitHub lists for a pull request, whose merge base has fewer than 300 changed files on the default branch's side
   **When** the poller reads its comparison and `merge_gate` is read
   **Then** the overlap rule reaches a verdict: no overlap passes, and overlapping files refuse with the stale-CI reason that lists them.
2. **A PR past what GitHub can list says so**
   **Given** an open PR with more changed files than GitHub can list for a pull request
   **When** `merge_gate` is read
   **Then** the refusal names the PR's own size as the cause, and does not tell the author to update the branch.
3. **The default-branch side is unchanged**
   **Given** a PR whose merge base has 300 or more changed files on the default branch's side
   **When** `merge_gate` is read
   **Then** the refusal is the same as today: the 300-file compare cap, and update the branch.
4. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers a 300-file PR 2 files behind the default branch. Others cover a PR past the pull request listing limit and the default-branch side at the cap.
5. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** a 300-file PR already reaches a verdict, with the evidence recorded in Notes. This supersedes 1 to 4.

## Boundaries

- A truncated file list is never treated as complete.
- What counts as overlap, the stale-CI refusal and the `allow-overlap` label do not change.
- A cap cause stays standing (no re-read) until the head or the default branch's tip moves.

## References

- Comparison causes — docs/features.md, GitHub section ("the file list reached GitHub's 300-file compare limit")
- GitHub REST — [Compare two commits](https://docs.github.com/en/rest/commits/commits#compare-two-commits) (at most 300 changed files for the whole comparison, on the first page only)
- GitHub REST — [List pull requests files](https://docs.github.com/en/rest/pulls/pulls#list-pull-requests-files) (paged, 100 files a page, with a documented maximum)
- Related — epic-merge-controller ticket 21, "Overlap stays unreadable when main is far past a PR's merge base" (chose to name the cap and the branch update)

## Notes

- Risk is medium: a large PR, such as a generated or vendored change, is blocked at the gate with advice that does not help. The workaround is a merge outside the gate.
- Open question: which source should list a PR's own files past 300? Options are the pull request files endpoint, at one call per 100 files, or another source the builder finds. Whichever it is must cover the same net change as the compare from the merge base.
- Code locations, for the builder: `_file_pair` and `_net_paths` in `src/plotroom/adapters/github/pull_comparison.py`; the cause text in `COMPARISON_CAUSES` in `src/plotroom/core/github_projection.py`.
