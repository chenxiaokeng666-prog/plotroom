---
title: 'A merge verdict gives the age of each input'
type: feature
ticket: '15'
created: '2026-12-03'
status: built
baseline_revision: '5ee4f35c9ab3cb3605672c7642bc17ec51afc8d5'
route: full
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** A verdict's `as_of` is the oldest observation among its inputs, usually the pull request row, which may be up to `pull_max_age` old. A reader takes it for the age of all the evidence.

**Approach:** The verdict also names the input `as_of` comes from and gives each input's own observation time. `as_of` keeps its value.

## Boundaries & Constraints

**Always:** `as_of`, `verdict`, `reasons`, `exit_class` and `head_sha` stay exactly as before. The set of inputs `as_of` is taken over does not change, including the Kodus review only when it is configured. A tie names the first input in the documented order.

**Never:** No change to any rule, evidence window or `determine_main_verdict`. No ages relative to the clock: observation times keep a verdict a pure function of its inputs.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Pull row oldest | pull observed before the rest, fresh within `pull_max_age` | `as_of_input` = `pull_request`, every input listed with its time | none |
| Main oldest | the default branch record observed before the rest | `as_of_input` = `main` | none |
| Early refusal | a deploy freeze, rules never run | same inputs listed | none |
| Missing or unparsable time | an input absent, or `as_of` not an aware timestamp | left out of `inputs`, as it is left out of `as_of` | none |
| No inputs | nothing observed | `as_of` and `as_of_input` null, `inputs` empty | none |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/merge_gate.py` -- `GATE_AS_OF_IS`, `GateVerdict`, `evaluate_gate` (watermark over eleven observations). Not `determine_main_verdict` (another lane).
- `src/plotroom/core/merge_controller.py` -- `MERGE_EVENTS[MERGE_VERDICT]` field specs (unknown fields are refused), `log_verdict`; its dedup signature must not change.
- `src/plotroom/adapters/mcp/server.py` -- `merge_gate` returns `asdict(verdict)`; no change.
- `docs/tools.md` -- "Merge safely".

## Tasks & Acceptance

**Execution:**
- [x] `src/plotroom/core/merge_gate.py` -- add `GateInput(name, as_of)`, `GateVerdict.as_of_input` and `inputs` (oldest first); build both and `as_of` from one named list; reword `GATE_AS_OF_IS` -- the old wording invites the misreading
- [x] `src/plotroom/core/merge_controller.py` -- record `as_of_input` and `inputs` on the verdict event beside `as_of` -- the recorded verdict carries the same wording
- [x] `tests/test_merge_gate_inputs.py` -- cover the matrix and the recorded event
- [x] `docs/tools.md` -- explain `as_of`, `as_of_input`, `inputs` and each input name

**Acceptance Criteria:**
- Given a client that reads only `as_of`, when it reads any verdict, then the value equals what it was before this change.
- Given `docs/tools.md`, when a reader looks up a verdict's fields, then each field and input name is explained.

## Implementation Notes

Approval: the checkpoint's approval came from the coordinator's brief (it approved building #367), not from a separate prompt in this session. Implemented directly by the session, not a coding subagent: the investigation was already loaded.

`tests/test_merge_controller_e2e.py` compared whole verdicts. The recorded event keeps the inputs as first recorded, and a pinned recheck that reads GitHub itself has no list poll, so those two comparisons now state exactly those differences.

## Plan Change Log

## Review Triage Log

Pass 1, quick lens, both plans in one review. This ticket's rows: high 0, medium 0, low 4, false 0, maybe-false 0.

| Finding | Verdict | Route | Evidence |
|---|---|---|---|
| `docs/tools.md` lists the inputs in another order than the one that settles a tie | low | patch | The bullets grouped `labels` with `pull_text` and `main` with `main_ci`. Listed one by one in the code's order. |
| `docs/features.md` still says `as_of` is the oldest observation the verdict used | low | patch | Reworded to match `GATE_AS_OF_IS`. |
| The docs overstate what a pinned recheck returns | low | patch | `Ledger.merge_gate` returns a verdict on the stored inputs when the store changed during the read. Said so. |
| `reasons`, `exit_class` and `head_sha` are not explained | low | reject | The intent is the fields this ticket adds and `as_of`; the others are outside it. |

## Verification

**Commands:**
- `uv run pytest tests/test_merge_gate_inputs.py` -- expected: pass
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright && uv run python tests/depcheck.py && uv run pytest` -- expected: clean
