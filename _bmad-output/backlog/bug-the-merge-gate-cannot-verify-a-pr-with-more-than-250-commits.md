---
id: 58
type: bug
title: "The merge gate cannot verify a PR with more than 250 commits"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P2
tracker_id: "453"
remote: "https://github.com/mgd43b/plotroom/issues/453"
tracker_status: backlog
---

# The merge gate cannot verify a PR with more than 250 commits

## Description

The gate reads every commit of a PR to check commit messages for closing keywords. It reads GitHub's PR commits endpoint, which returns at most 250 commits, and then requires the count to match the PR's commit count. A PR with 251 or more commits is refused as `pull_text_unreadable` however long it waits.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Serve a PR whose detail reports 251 commits; the PR commits endpoint returns pages of 100, 100 and 50.
2. Let the gate read the PR text.

Actual: `ValueError: incomplete PR commit list`, and the gate refuses with `pull_text_unreadable`. With 250 commits the read succeeds.

Expected: all 251 commits are read and checked.

Reproduced on main `9a98895` in an adapter test against a mocked API.

## Cause Hypothesis

The adapter reads only the capped endpoint. GitHub documents the cap and that another endpoint must be used past it.

## Acceptance Criteria

1. **A long PR's commits are all read**
   **Given** a PR with more than 250 commits
   **When** the gate reads its text
   **Then** every commit from the base to the head is read and checked, and the gate can pass
2. **A short read still fails closed**
   **Given** a commit list whose count or last commit does not match the PR
   **When** it is read
   **Then** the gate refuses as `pull_text_unreadable`, as now
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 3

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "The merge gate cannot verify a PR with more than 250 commits"
- GitHub — https://docs.github.com/en/rest/pulls/pulls#list-commits-on-a-pull-request
- Merge gate — docs/tools.md, `merge_gate` (closing keywords in commit messages)
- Related — https://github.com/mgd43b/plotroom/issues/447, another GitHub listing cap

## Notes

- Assumption: past 250 commits, read a paged comparison from the PR's base commit to its head, which bounds the list at the base and reports a total to check against. Listing commits from the head has no base cutoff once main has been merged into the branch.
- Code locations, for the builder: the commit read in `src/plotroom/adapters/github/pr_details.py`; `compare_commits` in the pull comparison adapter.
- The comparison read is the one backlog 52 and 54 (#445, #447) change; build this after them or on top of their merge.
- Risk: medium, because a wrong commit read can let a closing keyword through the gate or block long PRs.
