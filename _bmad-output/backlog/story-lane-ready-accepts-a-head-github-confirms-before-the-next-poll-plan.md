---
title: "lane_ready accepts a head GitHub confirms before the next poll"
type: feature
ticket: '16'
created: '2026-12-03'
status: built
baseline_revision: 'feba4292e3c9c5511d438013b3273c00709bfe05'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `lane_ready` for a new PR or a new head is refused for up to a poll even when an on-demand read already shows that GitHub has the given head, so every declaration needs a retry timer.

**Approach:** When the projection holds another head for the PR, or has no row for it, and a fresh read of GitHub confirms the PR is open, on the lane's branch and at the given head, Plotroom projects that row and accepts the call in the same call.

## Boundaries & Constraints

**Always:** Refuse as today when GitHub's head differs, and when the read is unavailable or held by the rate-limit floor. The read counts toward the poll log's on-demand spend.

**Never:** Read GitHub inside the writer's transaction. Accept on anything but a fresh read.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| New head | row at A, GitHub at the given B | row at B, lane ready at B | none |
| New PR | no row, GitHub: open, lane's branch, given head | row added, lane ready | none |
| GitHub differs | read shows another head | refused; the mismatch message says so, the no-row message is unchanged | nothing written |
| No answer | read fails, held, throttled, PR not open | refused with the factual message | nothing written |
| Not the lane's PR | read shows another branch or a fork | refused | nothing written |
| Command still refused | two open PRs on the branch, active checklist, bad rows | refused | the row refresh rolls back too |
| Retry of an accepted call | same request id | the recorded result, no read | none |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/lanes.py` -- `HeadMismatch`, `_projection_mismatch` (the no-row case is a plain `LedgerError` today)
- `src/plotroom/core/ledger.py` -- `execute`, `_explain_head_mismatch`, `read_pull_head`
- `src/plotroom/core/github.py` -- `_project_pull`; `apply_pull_page` also moves walk markers, so one row needs its own entry point
- `src/plotroom/adapters/github/details.py` -- `read_pull_head`, per PR and head throttle, shared in-flight read
- `src/plotroom/adapters/github/__init__.py` -- `_pull`, the list row parser (`GET /pulls/{n}` has the same shape)
- `tests/test_lane_ready_projection.py`, `tests/test_github_rate_floor.py`

## Tasks & Acceptance

**Execution:**
- [x] `src/plotroom/adapters/github/__init__.py`, `details.py`, `app/serve.py` -- read the whole open pull on demand, same throttle, cooldown and caller label
- [x] `src/plotroom/core/github.py` -- project one pull read on demand, leaving list cursors alone
- [x] `src/plotroom/core/lanes.py` -- one refusal type for "the projection lacks this head", mismatch or no row
- [x] `src/plotroom/core/ledger.py` -- on that refusal, read, then run the command once more with the row projected in the same transaction
- [x] `tests/test_lane_ready_projection.py` -- the matrix rows
- [x] `docs/tools.md`, `docs/features.md`, `README.md` -- drop the retry advice for the confirmed case

**Acceptance Criteria:**
- Given a lane ready at A with a checklist and a new push B the poll has not seen, when `lane_ready` is called with B and a new checklist, then the call succeeds, the checklist is pending at B and no `checklist_dropped` item is open.

## Implementation Notes

Approval: the checkpoint's approval came from the coordinator's brief (it approved building #368), not from a separate prompt in this session.

- Built by a coding subagent after ticket 17. Before its source changes, 37 of the 46 tests in `tests/test_lane_ready_projection.py` failed: calls refused with the old mismatch message, no read for a missing row, or no whole-pull read.
- Renamed: `read_pull_head` to `read_open_pull` (spend label unchanged), `HeadMismatch` to `HeadNotProjected`. `docs/running.md` also described the old on-demand read and was updated.

## Plan Change Log

## Review Triage Log

One quick lens over the combined diff of tickets 17 and 16. For this ticket: medium 1, low 2, false 0.

- medium, patched: `lane_ready` with a new checklist on an unpolled push opened a `checklist_dropped` item and closed it in the same call, which a waiting orchestrator could wake on, and spent a head-merge read on the replaced checklist; the call now supersedes its own lane's pending checklist without an item or a read.
- low, patched: a second-run projection refusal described the rolled-back row; every projection refusal on the second run now raises the first refusal's message.
- low, patched: a read refusal did not recheck for a receipt a concurrent retry had committed; it does now.

Copilot review on the PR:

- patched: a poll that moved the row while GitHub was read could be overwritten by the answer when both carried the same `updated_at`; the row is applied only while its version is the one the refusal saw; `test_a_row_a_poll_moved_during_the_read_is_not_overwritten`.

## Design Notes

This reverses one boundary of the earlier refusal-message plan ("never accept the head on the strength of the read"), as ticket 16 asks. Its other rules stay: no read in the transaction, 5 seconds at most, a repeat inside the 10-second window gets no answer, concurrent callers share a read.

The projected row refreshes ready lanes with the same head-move evidence a poll gathers (ticket 17, built first), so a `lane_ready` without a checklist on a default-branch merge keeps the pending one.

The `read_pull_head` tests (throttle, shared read, cooldown, spend label) keep their behavior; adapt them if the read now returns the whole pull.

If the second run still cannot find the head, raise the first refusal's factual message: the row was rolled back. The row and the command commit in one transaction, so a refused command leaves the projection as it was. A row newer than the read is not overwritten (`_project_pull`), and the command then refuses. With no completed list poll yet, a missing row is refused as today.

## Verification

**Commands:**
- `uv run pytest -q tests/test_lane_ready_projection.py tests/test_github_rate_floor.py tests/test_checklists.py tests/test_lanes.py` -- expected: pass
- `uv run ruff check . && uv run ruff format --check . && uv run pyright` -- expected: clean
