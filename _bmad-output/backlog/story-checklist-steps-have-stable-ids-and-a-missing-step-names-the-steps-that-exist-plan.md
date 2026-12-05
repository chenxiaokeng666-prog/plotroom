---
title: 'Checklist steps have stable ids, and a missing step names the steps that exist'
type: feature
ticket: '37'
created: '2026-12-05'
status: built
baseline_revision: 'f0b69aa3c840ca8c2b17a0f10edbeaa48a7efd1c'
route: oneshot
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `checklist_done` finds a step only by its exact text, so a close by the old wording after the checklist is declared again fails with a bare "checklist step not found".

**Approach:** Every rendered step carries an `id`, its 1-based position in the declared checklist (no store change: steps are stored and read by position). `checklist_done` takes exactly one of `step` (exact text, as today) and `step_id`; a step named "2" still closes by its text. A miss lists the open steps with ids and text. Approval: the coordinator's brief (mgd43b: "File all seven", "i want it in a single PR").

</frozen-after-approval>

## Implementation Notes

Oneshot: about 60 lines of source in four files (`checklists.py`, `lanes.py`, `catalog.py`, `server.py`), tests and `docs/features.md`.

- The id is added at render time only (`Checklist.render_step`), because the store inserts `asdict(step)` columns.
- `checklist_done`'s result carries the id too.
- Before the change, on unchanged source: `test_a_step_closes_by_the_id_the_lane_lists`, `test_a_step_id_survives_new_wording` and `test_a_step_named_like_an_id_closes_by_its_text` failed, and so did the tests that pin the rendered steps. `test_a_close_names_one_step` guards the selector; before the change the schema refused those calls with other messages.

## Verification

**Commands:**
- `uv run pytest -q tests/test_checklist_lifecycle.py tests/test_checklists.py tests/test_epic6_e2e.py tests/test_transport_contract.py` -- expected: pass

## Review Triage Log

One quick lens. high 0, medium 1, low 2, false 0.

- low, patched: the docs and the tool description named a `lane` tool that does not exist; they now name `snapshot(lane=...)` and the lane `lane_ready` returns, and the description says to pass exactly one of `step` and `step_id`.
- medium, patched (docs): a declaration that inserts or reorders steps numbers them again, so an id read before it can close another step. A close is only possible after the merge, when the checklist can no longer be declared again; the docs say to read ids after the last `lane_ready`, and the result names the closed step.
- low, patched: `test_a_close_names_one_step` asserted only the code; it now checks the selector's message.
