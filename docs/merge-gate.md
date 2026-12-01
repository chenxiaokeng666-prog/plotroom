# The Merge gate (this repository's CI)

`ci.yml` runs the `check (python 3.14)` and `check (python 3.15)` jobs plus the image and Helm
jobs, and ends with a `Merge gate` job (pull requests only).

## Why it exists

Kody reviews a pull request's first head and posts no `Kody Code Review` check on later pushes. A
required check of that name therefore leaves every PR with a later push BLOCKED, and auto-merge
cannot fire. The `Merge gate` job turns that one review into a check every head gets.

## What it checks

`scripts/merge_gate.py` (standard library only, `GITHUB_TOKEN` with `contents`, `pull-requests`
and `checks` read) passes when all of these hold:

1. The `check` jobs succeeded.
2. Some commit of the PR has a `Kody Code Review` check run from the Kody GitHub App
   (id `5822892`, the app that branch protection pins; override with `KODY_APP_ID`) that is
   `COMPLETED` with conclusion `SUCCESS` or `NEUTRAL`. A later head with no Kody run is fine; a
   skipped, failed, cancelled or still running Kody run does not count.
3. If the PR's final diff has code (anything outside `_bmad-output/`, `docs/` and Markdown files),
   the PR's diff as of at least one Kody-reviewed commit (base to that commit) has code too. Kody
   reviews the whole PR as of the commit it ran on, so a review carried by a docs-only commit still
   covers the code pushed before it; a review made while the PR held only the ticket tree or docs
   does not cover code added later.

It fails closed: an API error, a truncated page or an unexpected answer is a failure.

## Re-running

The job runs with CI, which is usually before Kody finishes. `merge-gate-rerun.yml` runs
`scripts/merge_gate_rerun.py` from the default branch when Kody's check completes, when a review
is submitted, and when a CI run for a PR fails. It re-runs only the `Merge gate` job, and only when
the rule above would now pass and the `check` jobs succeeded, so it cannot loop. It checks out its
script from the default branch and does not use `pull_request_target`. (For the review trigger,
GitHub uses the PR's own copy of the workflow file; the other two triggers use the default
branch's.) A gate that fails because Kody had not finished stays red until Kody's check completes,
then goes green on the re-run; the clerk's gate waits for a failing check to clear.

## Limits

- The job comes from the PR's own workflow file, like any other CI job, so a PR that edits the
  gate is judged by its own edit. Review changes to `scripts/merge_gate.py` and `ci.yml` by hand.
- A review is not tied to later code beyond the guard above: this gate trusts one Kody review for
  the whole PR, by design.

## Post-merge steps

1. Confirm on a live PR that it works: push after Kody's review and check that `Merge gate` goes
   green (Kody's `check_run` trigger cannot be exercised before this lands on main).
2. Then, for the owner: in main's branch protection, replace the required check
   `Kody Code Review` with `Merge gate` (keep the two `check (python ...)` checks or drop them,
   since the gate requires them). Until then the job is informational.
