---
title: 'A worker reads the CI state and failing-job logs of its own PRs'
type: feature
ticket: '9'
created: '2026-12-03'
status: in-progress
baseline_revision: '884367ca8ba757fd71f5521976a675c84c695ef7'
route: full
route_source: auto
risk: medium
review: ''
review_source: ''
lenses_ran: []
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** A `worker:<slug>` token gets `forbidden` from `ci_log`, `prs` and `merge_gate`, so a worker cannot see why its own PR's CI failed. `ci_log` also only serves logs kept from a red `main` run, so nothing exists to read for a PR.

**Approach:** Add one narrow read tool, `pr_ci(pr)`, and let `ci_log` serve a worker the kept log of a failing check run of a PR it owns. The poller keeps those logs through `LogKeeper` and the red-main limits, only for open PRs some active lane owns.

## Boundaries & Constraints

**Always:** A worker owns a PR when its lane owns it by the merge gate's rule (`owning_lane`: branch or pattern, else the PR number the lane named), or, when no lane matches the branch at all, when a changed path of the PR (confirmed file list at the current head) matches a glob the worker's lane claims. Same-repository heads only. A role other than a worker keeps its current reach. Any refusal is `forbidden` with one message that does not tell a missing PR from an unowned one.

**Never:** Widen any write tool; open `prs` or `merge_gate` to a worker; let a worker read a red-main job log; download a log for a PR no lane owns; add a second download path or new limits; touch `app/tokens.py` or the stdio proxy.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected | Error |
|----------|--------------|----------|-------|
| Own PR by branch | worker lane branch = PR branch | `pr_ci` lists each check's name, status, conclusion at the head | none |
| Own PR by claim | PR on another branch, no lane matches it, a file matches the worker's claim | same | none |
| Another lane's PR | other lane owns the branch, file matches my claim | refused | `forbidden` |
| Unknown or unowned PR | no such PR, or no owner | refused | `forbidden` |
| Failing owned check | check run failed, Actions app | log kept once (<= 256 KiB, markers, failure offset); `ci_log(job)` serves the worker | none |
| Red-main job or another PR's job | worker asks | refused | `forbidden` |
| Worker calls `prs`/`merge_gate` | any | refused | `forbidden` |
| No lane or archived lane | worker without active lane | refused | `forbidden` |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/worker_ci.py` -- new: ownership (`pull_owners`, `owned_open_pulls`), `read_pull_ci`, `read_owned_job_log`, failing-check selection.
- `src/plotroom/core/merge_lane.py` -- `owning_lane`, `lane_matches_branch`: reused for branch ownership.
- `src/plotroom/core/claims.py` -- `compile_glob`, `Claim`; `core/pull_overlaps.py` -- confirmed-file rule (head must match the PR head): new `confirmed_paths` helper.
- `src/plotroom/core/ledger.py` -- `read_job_log` gets the worker branch; new `read_pull_ci`. Store port gets `read_pull_ci` and `read_owned_job_log` (`ports/store.py`, `adapters/store_sqlite/store.py`).
- `src/plotroom/adapters/github/details.py` -- `poll` gets `_keep_owned_pull_logs` after `_report_red_main`, reusing `_read_job_log`'s fetch, `MAX_LOG_ATTEMPTS`, the evidence-window deadline and the rate-limit path. `adapters/github/ci.py` -- record `app_slug` in the check's details so only Actions checks are downloaded.
- `src/plotroom/adapters/mcp/server.py` -- `pr_ci` tool; `ci_log` unchanged in shape.
- `docs/tools.md`; tests: `tests/test_worker_ci.py` (new), plus the existing log tests as the pattern.

## Tasks & Acceptance

**Execution:**
- [ ] `src/plotroom/core/worker_ci.py` -- ownership and reads
- [ ] ledger, store port, sqlite store -- wire the reads
- [ ] `src/plotroom/adapters/github/details.py` -- keep owned PRs' failing-check logs; red main and PRs share one evidence-window deadline
- [ ] `src/plotroom/adapters/mcp/server.py` -- `pr_ci`
- [ ] `tests/test_worker_ci.py`, transport contract, fake store -- matrix rows
- [ ] `docs/tools.md` -- what a worker may read

**Acceptance Criteria:**
- Given the Verify list of issue #348, every item is shown by a test that runs and passes.
- Given a PR no worker owns, when the poller runs, then no log request is made for it.

## Implementation Notes

Tool surface decision: a new narrow tool `pr_ci(pr)` rather than a worker mode of `prs`, because `prs` lists and the ticket keeps it clerk and orchestrator only. `ci_log` stays one tool and gains the worker branch because its input is a job id. `pr_ci` is open to the clerk and orchestrator for any PR as well; that adds a read and changes no existing one. The job id and workflow run of a failed Actions check come from the `run_url` the poller already stores (`.../actions/runs/<run>/job/<job>`); a check with no such URL (Kodus and other apps) has no job and no log. A job counts as a PR's only when its check names the PR among its pull requests and its run is not one of main's CI runs. A claim confers ownership only from a file list read for the PR's current head, version and update time (a retarget moves the diff and leaves the head). Same-named jobs of different workflow runs stay apart in `pr_ci`.

Owned logs are kept in the existing `job_logs` resource with `pull_head_sha` in the attributes; a worker may read a log only when that head is the current head of a PR it owns. Red-main logs have no such attribute, so a worker never reads them.

Approval: the checkpoint's approval came from the coordinator's brief (it approved building #348), not from a separate prompt in this session.

Deviation to flag: the ticket says a PR "matches one of the worker's claims". `claim_owners` reads that as a claim-match only for a PR that no lane's branch rule or named PR number covers, so a worker's broad glob never opens another lane's PR (or a fork's). Alternative if the human wants the wider reading: drop the guard in `claim_owners` (one predicate, `src/plotroom/core/worker_ci.py`).

The poll's red-main pass and the PR pass share one `max_age / 4` deadline, red main first. Nothing prunes `job_logs`; a follow-up.

## Plan Change Log

## Review Triage Log

## Verification

**Commands:**
- `uv run pytest tests/test_worker_ci.py -q` -- expected: pass
- `uv run ruff check . && uv run pyright` -- expected: clean (see `.github/workflows` for the exact CI commands)
