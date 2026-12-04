---
title: "A pending checklist survives a default-branch merge, and a dropped one is an open item"
type: bugfix
ticket: '17'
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

**Problem:** `refresh_ready_lanes` drops a lane's pending post-merge checklist whenever the PR's head moves, including when an update-behind workflow only merges the default branch into an armed PR. Nothing reports the loss.

**Approach:** A new head that is only a merge of the default branch on top of the checklist's head carries the checklist forward. Every other head move still invalidates it and raises an attention item for the orchestrator naming the lane, the PR and the dropped steps.

## Boundaries & Constraints

**Always:** Carry forward only when the new head is a merge commit whose parents are the old head and a default-branch commit, and it adds no change beyond that merge. A commit that cannot be read counts as any other change: invalidate and raise the item.

**Never:** Drop a pending checklist on a head move without an item. Read GitHub inside the writer's transaction.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Update-behind merge | pending at A; head B = merge(A, main commit), nothing added | checklist pending at B, lane `ready` at B | no item |
| Merged before first sight | as above, and B is first observed already merged | checklist active at B | no item |
| Push, rebase, force-push | B is not a two-parent commit on top of A | invalidated, lane `active`, item | n/a |
| Merge that adds something | merge shape, but B's changes against main differ from A's | invalidated, item | n/a |
| Foreign merge | second parent not on the default branch | invalidated, item | n/a |
| Unreadable | read fails, times out, is held or rate limited, or cannot decide | invalidated, item | never fails the poll |
| Redeclared or archived | item open; new checklist declared, or lane archived | item cleared | n/a |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/lanes.py` -- `refresh_ready_lanes` (the only drop path for a head move); `archive_lane`
- `src/plotroom/core/checklists.py` -- `Checklist.matches`, `declare_checklist`, `invalidate_checklist`
- `src/plotroom/core/github.py` -- `apply_pull_poll`/`apply_pull_page` call `refresh_ready_lanes`
- `src/plotroom/core/ledger.py` -- `commit_github_pull_poll`/`_page`; GitHub read hooks beside `read_pull_head`
- `src/plotroom/core/catalog.py` -- item kind registration
- `src/plotroom/adapters/github/pull_comparison.py` -- compare reads and the 300-file cap
- `src/plotroom/adapters/github/details.py` -- on-demand reads, `cooling_down`, `_counted`; wired in `app/serve.py`
- Do not change `core/merge_gate.py`, `adapters/github/ci.py` or `details.py`'s `_refresh` (other lanes).

## Tasks & Acceptance

**Execution:**
- [x] `src/plotroom/core/checklists.py` -- `HeadMove`, carry forward, the `checklist_dropped` item and its clearing on a new declaration
- [x] `src/plotroom/core/lanes.py`, `core/github.py` -- pass the confirmed moves to the refresh; rebind the lane; clear the item on archive
- [x] `src/plotroom/core/ledger.py`, `core/catalog.py` -- find moved checklist heads before a pull commit, ask the read hook outside the transaction, register the item
- [x] `src/plotroom/adapters/github/head_merge.py` -- decide whether B only merges the default branch into A
- [x] `src/plotroom/adapters/github/details.py`, `app/serve.py` -- the bounded, counted read and its wiring
- [x] `tests/test_checklist_head_moves.py` -- the matrix rows, through the ledger and the adapter
- [x] `docs/tools.md`, `docs/features.md` -- which head changes keep a checklist

**Acceptance Criteria:**
- Given a pending checklist at A, when the polled head is a clean default-branch merge B, then `snapshot(lane=...)` shows the lane `ready` at B with the checklist `pending` at B.
- Given any other head move, then the orchestrator's board holds one `checklist_dropped` item with the lane, the PR and the dropped steps.

## Implementation Notes

Approval: the checkpoint's approval came from the coordinator's brief (it approved building #364), not from a separate prompt in this session.

- Built by a coding subagent from the two plans, ticket 17 first. Before the source changes, the new tests failed 33 of 34 (the one pass, a close at the same head, is unchanged behavior); many failed only because the read did not exist yet, the rest on a missing item or a lane back at `active`.
- The check was replayed against GitHub's real responses for one of this repository's own update-behind merges: it qualifies, in six reads, and the same responses with another old head do not.

## Plan Change Log

- Before review: the merge check's cap went from 5 to 10 seconds. It makes about six reads, and a cap hit drops a good checklist, which is the defect this ticket fixes. The 5-second cap on `lane_ready`'s pull read is unchanged.

## Review Triage Log

One quick lens over the combined diff of tickets 17 and 16. For this ticket: medium 2, low 3, false 0.

- medium, patched: a rate limit recorded by the head-merge read stored an error health marker, and the pull commit then stored a healthy one over it; the healthy marker is saved only while the error revision is unchanged.
- medium, patched: moved checklists were read one after another, so N could hold a pull commit N times the cap; the reads run concurrently.
- low, patched in the docs: a merge that only changes the file mode of a file the PR already changes is carried forward; the comparisons show no mode, and the docs say so.
- low, patched: the docs and the item said dropped steps can be declared again, but a merged PR refuses `lane_ready`; both now say what to do in each case.
- low, patched: the held-read test covered only the cooldown; it also covers a rate-limit floor hold.

Kody review on the PR (two fixed, four declined on their threads):

- patched: a change both sides made alike is absent from the merge's changes, which dropped a clean merge's checklist; `test_a_change_both_sides_made_alike_does_not_drop_the_checklist`.
- patched: the moved-head lookup read the checklist of every ready lane; it reads only those whose branch is among the observed pulls.

## Design Notes

"Adds nothing else" is decided from three comparisons against the merge's main-side parent M: `M...A` (the PR's changes), `A...M` (main's changes) and `M...B` (what B changes against M). B qualifies only when `M...B` lists the same files as `M...A`. A file main did not touch must have the same blob and status. A file both sides touched must have the same added and removed lines. Anything the comparisons cannot show (300 files or more, a both-sides file with no patch, a rename on main of a PR file) counts as another change. Limit: in a file both sides touched, lines are compared, not their positions.

Only one merge per observation: two default-branch merges between two polls (A, B, C) fail the parents check and raise the item.

The read is not essential: under a rate-limit hold only the gate-only pass spends (the rate-limit plan), so the checklist is dropped with the item. It is capped at 10 seconds and counted as `read_head_merge` in the spend log.

The item is state-backed, one per lane, and acknowledgeable. Its context carries the full step rows (step, owner, ref), so the orchestrator can declare them again.

Moves are looked up from the observed pulls (open or merged) against the pending checklists of ready lanes before the pull commit, and only when a read hook is set. The commit's GitHub-error revision must be taken before the read, so a rate limit the read records is not cleared by that commit. A hook that raises counts as unreadable.

The commit shape comes from `GET /git/commits/{sha}`: an update-behind merge has the old head as first parent and the main commit as second. The default branch name comes from the repository metadata.

## Verification

**Commands:**
- `uv run pytest -q tests/test_checklist_head_moves.py tests/test_checklists.py tests/test_checklist_lifecycle.py tests/test_lanes.py` -- expected: pass
- `uv run ruff check . && uv run ruff format --check . && uv run pyright` -- expected: clean
