---
title: 'Fix the defects found in the 0.4.0 trial'
type: bugfix
ticket: ''
created: '2026-12-04'
status: built
baseline_revision: '285028ee96823a3bad98e310e42598b1f89a20d6'
route: full
route_source: auto
risk: high
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** A trial on 0.4.0 found seven defects (backlog tickets 20 to 26; GitHub issues 363, 362, 381, 382, 383, 384, 385): flake candidates from gate refusals, failed-then-passed checks that raise nothing, a buried `outside_gate_merge` queue, lanes that look unmerged after a merge, a green main while the tip run is unfinished, a rerun's first attempt stuck `in_progress`, and a refusal that does not say what to do.

**Approach:** Fix all seven in one PR, as mgd43b approved ("file and build - use a single session for all of it"). Each ticket file holds its acceptance criteria.

## Boundaries & Constraints

**Always:** Meet every acceptance criterion in the seven ticket files in `_bmad-output/backlog/` (ids 20 to 26). Opening a flake candidate in a new case never proves a main failure flaky. The main verdict's default is unchanged. Logs carry no secrets, download locations or provider text. The repository is public: no private names, hosts or counts from the trial.

**Never:** Touch ticket 14 (issue 366). Stop or reconfigure a running daemon. Write closing keywords. Weaken the merge gate's refusals.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Gate refusal on bare `.github`, titled or not | any pattern | no candidate | earlier ones close on the tick |
| Fail then pass on a head, only the runner's exit annotation | same head | one check-level candidate | no main proof |
| Same, JUnit deferred or unavailable on either side | same head | one check-level candidate | no main proof; annotations kept |
| Merged PR with an open JUnit read | detail pass | read again, at most 30 passes | cause logged once |
| Outside merge, `controller_merges = false` | checks passed at merge | no item; review event | unreadable for an hour: item |
| Outside merge, failed or unfinished check, unresolved thread | after the merge read | item naming it | |
| Lane PR merged | checklist open | board gives `merged_pr` | |
| Lane PR merged | no checklist, no other open PR | archive proposal | |
| Shared worker, no route | merge | item of that worker naming the lane | closes on archive |
| `wait_for_main_tip`, tip run unfinished | green from completed runs | gate refuses `main_tip_unfinished` | off by default |
| Cached earlier attempt unfinished | later attempt listed | read again | 404: dropped, not asked again |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/merge_flakes.py` -- candidate rules and retiring old candidates
- `src/plotroom/adapters/github/ci.py`, `details.py`, `junit.py`, `junit_xml.py` -- JUnit reads, workflow attempts, merged PR detail reads
- `src/plotroom/core/outside_merge.py`, `merge_controller.py` -- judging merges outside the gate
- `src/plotroom/core/lane_merge_notice.py`, `merge_notices.py`, `lanes.py`, `adapters/store_sqlite/github_sql.py` -- lanes after a merge
- `src/plotroom/core/merge_gate.py` -- `_rule_main_tip`, new policy fields
- `src/plotroom/core/item_sweep.py`, `next_items.py`, `unit_of_work.py`, `app/runtime.py` -- tick sweep and bulk ack
- `src/plotroom/adapters/store_sqlite/migrations/versions/0029_reread_merged_junit.py`

## Tasks & Acceptance

**Execution:**
- [x] ticket 20 -- bare `.github` names no test; retire candidates on the tick
- [x] ticket 22 -- check-level candidates, kept annotations, logged causes, merged PR reads
- [x] ticket 21 -- deferred review of outside merges, `required_checks`, retire, `ack_kind`
- [x] ticket 23 -- `merged_pr` on the board, archive proposal, notices close, `lane_merged`
- [x] ticket 24 -- `wait_for_main_tip`
- [x] ticket 25 -- re-read earlier attempts
- [x] ticket 26 -- refusal message

**Acceptance Criteria:**
- Given the seven ticket files, when the suite runs, then each criterion holds and a test that fails on the baseline covers each defect.

## Implementation Notes

- The merged PR is derived from the lane's active checklist when the board is read; no lane column, so older-schema stores seeded by the migration tests keep working.
- Existing tests that pinned the old behavior were updated: a titled `.github` refusal on the same head no longer opens a candidate; a failed JUnit lookup keeps the annotations; a deferred pass JUnit opens the check-level candidate at once without a main proof.

## Plan Change Log

## Review Triage Log

Pass 1: the quick lens (10 findings) and a second opinion on the same tree (2 findings of its own). high 0, medium 5, low 7, false 0, maybe-false 0.

| # | Finding | Verdict | Route | Evidence and action |
|---|---------|---------|-------|---------------------|
| 1 | Merge review ignored commit statuses without `required_checks` | medium | patch | Statuses are read for waiting merges with `min_checks`; a stale read is `unreadable`; the merge stays in the detail pass until judged. |
| 2 | An unread required status counted as unfinished at once | medium | patch | A required name absent from the checks waits for statuses read after the merge. |
| 3 | `main_tip_unfinished` hid later refusals and closed their items | medium | patch | The tip rule is asked last, of a pull request nothing else refuses. |
| 4 | An older run of the tip under rerun, listed after its success, was missed | low | patch | The scan goes on while rows are the tip's. |
| 5 | A merged lane with no checklist names no merge | low | patch | The ticket criterion claimed more than the report: narrowed to a lane with a checklist; others get the archive proposal. |
| 6 | An unresolved pass JUnit still holds back a failure that names tests | low | reject | Unchanged: such a failure waits for proof that the tests passed. The ticket criterion now says it covers failures naming no test. |
| 7 | Some `unavailable` reads logged no cause | low | patch | The unattributable path records and logs one. |
| 8 | Merged PRs held for JUnit could crowd out new merges | medium | patch | They take a detail slot only when no other merged PR wants it. |
| 9 | `checklist_import` left the archive proposal open | low | patch | It clears it, as `lane_ready` does. |
| 10 | A required name that is both check and status was judged by the check | low | patch | Both are judged. |
| 11 | The tick could not close earlier outside-gate items, whose statuses predate the merge | medium | patch | The sweep judges statuses as last read. |
| 12 | An untitled runner message on `.github` suppressed the check candidate | low | patch | Only a titled annotation there is a stated reason. |

Pass 2: the pull request's review (4 threads). medium 3, false 1.

| # | Finding | Verdict | Route | Evidence and action |
|---|---------|---------|-------|---------------------|
| 13 | An unfinished tip run listed behind another commit's success was missed | medium | patch | With the setting on, the tip's runs are asked for by its commit; evidence that never asked is refused. |
| 14 | Migration 0029 requeues merged PRs whose JUnit reads resolved | false | reject | `junit_state` is written only for deferred, retry_deferred and unavailable reads; a resolved record has no such key, and the escaped text inside a value does not match. A case was added to the migration test. |
| 15 | A status that succeeded after the merge hid a pending or failed one | medium | patch | Each report keeps its time, and a context is judged by its latest at the merge. |
| 16 | Each tick re-read every standing outside-merge item | medium | patch | A tick judges the next 20, around and around. |

## Verification

**Commands:**
- `uv run ruff check src tests && uv run ruff format --check src tests` -- expected: clean
- `uv run pyright && UV_PYTHON=3.15 uv run pyright --pythonversion 3.15` -- expected: 0 errors
- `uv run python tests/depcheck.py` -- expected: ok
- `uv run pytest -n auto --dist worksteal` -- expected: all pass
