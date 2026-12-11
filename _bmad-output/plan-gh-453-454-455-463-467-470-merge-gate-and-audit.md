---
title: 'Read every commit of a long PR, judge outside merges as the gate does, and resume a frozen branch update'
type: bugfix
ticket: ''
created: '2026-12-10'
status: built
baseline_revision: '9a988954fc8b8005cebbb89db412ea600bc4728c'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md', '_bmad-output/backlog/bug-the-merge-gate-cannot-verify-a-pr-with-more-than-250-commits.md', '_bmad-output/backlog/bug-the-outside-merge-audit-can-miss-a-check-that-was-red-at-merge-time.md', '_bmad-output/backlog/bug-the-outside-merge-audit-can-count-one-check-twice-toward-the-minimum.md', '_bmad-output/backlog/bug-the-outside-merge-audit-can-pass-a-merge-over-a-failed-legacy-status.md', '_bmad-output/backlog/bug-a-deploy-freeze-strands-a-fixture-branch-update-after-unfreeze.md', '_bmad-output/backlog/bug-a-merge-webhook-leaves-the-outside-merge-audit-waiting-for-the-poll.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Backlog 58, 59, 60, 68, 72 and 75 (#453, #454, #455, #463, #467, #470), from the 2026-12-10 bug hunt
against main `9a98895`. The gate cannot read a PR with more than 250 commits; the outside-merge audit misses a
failure GitHub later overwrote, counts a check and a same-named status twice, passes a merge over a failed status
when no minimum is set, and waits for the scheduled poll after a merge webhook; a branch update a freeze stopped
before sending is never sent.

**Approach:** Past 250 commits, read a paged comparison of the PR's base with its head. The audit also counts kept
failures, matches status names to check names ignoring case, reads statuses for every waiting merge (scheduled and
webhook reads alike) and waits until they are read. An authorization after a decline that sent nothing names the
attempt. One `fix:` PR; the owner's go-ahead on 2026-12-10 was "have a session fix those".

## Boundaries & Constraints

**Always:** a commit list whose count, base or final commit does not match fails closed as today; a decline after a
send still blocks a replay on unchanged evidence; the live gate's verdicts are unchanged.

**Never:** read the PR's base for a PR within the 250 cap; walk history from the head without a base cutoff.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| 251 commits | PR commits endpoint capped at 250 | all 251 read from the comparison | count or head mismatch: incomplete list |
| Run failed by the merge, later succeeded | kept failure, same ID | `checks_failed` | |
| Failure fixed before the merge | both observations before the merge | passed | |
| `Test` run and `test` status, minimum 2 | both pass | one check: `checks_unfinished` | names differing beyond case: two |
| Failed status, no minimum | scheduled polls | `checks_failed` | statuses unread: wait |
| Merge webhook | targeted read of a waiting merge | statuses read, review recorded | |
| Freeze after authorization | decline `sent: false`, unfreeze | update sent | decline after a send: no replay |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/github/pr_details.py` -- `fetch_pull_text`, `PULL_COMMITS_CAP`.
- `src/plotroom/core/outside_merge.py` -- `review_merge`; `prior_check_failures` from `merge_flakes`.
- `src/plotroom/adapters/github/details.py` -- `_status_heads`, `_forced_pull`.
- `src/plotroom/core/branch_updates.py` -- `authorize_branch_update(after_unsent=...)`; `src/plotroom/app/runtime.py` passes it.
- `docs/features.md` ("Merges made outside the gate"), `docs/tools.md` (`pull_text`, `freeze`).

## Tasks & Acceptance

**Execution:**
- [x] each file above -- as the Approach says
- [x] `tests/test_merge_audit_and_commit_reads.py` -- one test per matrix row; `tests/test_outside_merge.py` updated for unread statuses

**Acceptance Criteria:**
- Given the six tickets' criteria, when the suite runs, then each has a test that failed on `9a98895` and passes now.

## Implementation Notes

- The live gate refuses without `min_checks` (`minimum_checks_unconfigured`), so status reads for waiting merges were gated on it by coincidence; the docs count every context.

## Plan Change Log

## Review Triage Log

Pass 1 (quick lens): 4 findings. high 1, medium 2, low 1, false 0, maybe-false 0.

| # | Finding | Verdict | Route | Evidence / action |
|---|---|---|---|---|
| 1 | A retry keyed by attempt, once sent, lets a later round authorize the plain key and send again | high | patch | `authorize_branch_update` now refuses when any authorization of the same main SHA (plain or attempt-keyed) was declined after a send; `test_evidence_sent_once_is_never_authorized_again`. |
| 2 | Folding a status into a check by name changes which bucket `ignore_checks` filters | medium | patch | Buckets keep their own names; case folds only in the `min_checks` count, as `_rule_checks` does; parity test for both directions. |
| 3 | The tick sweep (`statuses_as_read`) can no longer retire an earlier item with no statuses read | medium | patch | The sweep waits for statuses only with a minimum, as before; `test_the_tick_judges_an_earlier_item_by_the_statuses_as_last_read` unchanged and passing. |
| 4 | Matrix rows and criteria without tests (fail closed past 250; fixed before the merge; distinct names) | low | patch | `test_a_long_prs_commit_read_still_fails_closed[short,wrong_head,base_moved]`, `test_a_same_id_failure_rerun_to_success_before_the_merge_still_passes`, `test_outside_merge_audit_counts_differently_named_checks_apart`. |

## Verification

**Commands:**
- `uv run pytest -n auto --dist worksteal -rf` (3.14 and `UV_PYTHON=3.15`) -- expected: all pass
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright && uv run python tests/depcheck.py` -- expected: clean
