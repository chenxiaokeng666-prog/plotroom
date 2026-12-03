---
id: 7
type: bug
title: "The merge gate never passes a Dependabot PR"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: medium
severity: P3
tracker_id: "338"
remote: "https://github.com/mgd43b/plotroom/issues/338"
tracker_status: done
---

# The merge gate never passes a Dependabot PR

## Description

The Merge gate (`scripts/merge_gate.py`, required by the ruleset) passes a PR only when some commit of it has a completed success or neutral "Kody Code Review" run, or when it is provably Release Please's version bump. Kody does not review PRs that Dependabot opens, so a Dependabot PR fails the gate forever, however green its other checks are. No Dependabot PR has ever merged in this repository; #320 (the Docker base image `python:3.14-slim-trixie` to `3.15-slim-trixie`) has sat blocked since 2026-12-02 with every other check green.

## Reproduction

1. Dependabot opens a PR from a branch of this repository (for example #320, one `FROM` line in `Dockerfile`).
2. CI's `check`, `helm`, `image` and `image-arm64` jobs pass.
3. The Merge gate fails: "no 'Kody Code Review' run finished with success or neutral on any commit of this PR ... (check runs named 'Kody Code Review' seen: none)".

Expected: a Dependabot PR that only bumps dependency versions can merge once its checks pass, the way a Release Please version bump can.

## Cause Hypothesis

The gate's only exemption from the Kody rule is the Release Please one. A Dependabot exemption must be as narrow and provable as that one: the PR's author is the Dependabot app (not just a `dependabot/` branch name, which anyone with push access can create), the head branch is in this repository, the base is `main`, and the final diff touches only dependency manifests (for example `Dockerfile` `FROM` lines, `uv.lock`, the dependency entries of `pyproject.toml`, `uses:` lines in `.github/workflows/`), changing nothing but versions. A commit pushed onto the PR by anyone else ends the exemption.

## Acceptance Criteria

1. **A Dependabot version bump passes the gate**
   **Given** a PR opened by the Dependabot app from a branch of this repository into `main` whose final diff changes only dependency versions in dependency manifests
   **When** the Merge gate judges it with no Kody run
   **Then** it passes, and the gate's output says it was accepted as a Dependabot version bump
2. **Nothing else rides on the exemption**
   **Given** a PR on a `dependabot/` branch not opened by the Dependabot app, a Dependabot PR from a fork, one with a commit by another author, or one whose diff changes anything but versions in dependency manifests
   **When** the Merge gate judges it with no Kody run
   **Then** it refuses, as it does today, and still fails closed on a read it cannot complete
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction, and one covers each refusal in 2
4. **The rule is documented**
   **Given** `docs/auto-merge.md` and the gate script's docstring
   **When** a reader looks up what the gate accepts
   **Then** both describe the Dependabot exemption and its limits

## References

- blocked PR — https://github.com/mgd43b/plotroom/pull/320
- the gate — scripts/merge_gate.py, docs/auto-merge.md

## Notes

- Decision: 2026-12-03, filed on mgd43b's go-ahead: "File and fix it".
- Done: 2026-12-03, verified live: Dependabot PR #320 passed the Merge gate with `ok (accepted as a Dependabot version bump)` and merged as ee91e1b. Built in https://github.com/mgd43b/plotroom/pull/342; issue #338 closed.
