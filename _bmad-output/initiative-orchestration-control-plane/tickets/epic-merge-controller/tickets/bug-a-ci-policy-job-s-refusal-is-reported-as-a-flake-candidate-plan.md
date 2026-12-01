---
title: "A CI policy job's refusal is reported as a flake candidate (#276)"
type: bugfix
ticket: '22'
created: '2026-11-30'
status: built
baseline_revision: 'a46cd5927f45f9302bcc77d143b3c6db3085042e'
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

**Problem:** `record_pull_flakes` opens a `pr_unchanged_test` flake candidate for any failure annotation on a path the PR did not change. A repository's merge-policy job that refuses while main is red annotates a file in the workflow folder with the job name as the title, so it is reported as a flaky test.

**Approach:** A failure is never a test candidate when its check is configured in `ignore_checks`, or when the annotation path is inside the workflow folder (`.github/`), which holds no tests. Real test failures outside the PR's files still open candidates.

## Boundaries & Constraints

**Always:** `ignore_checks` names match the check name exactly as the gate matches them. Existing candidate patterns (`same_head_pass`, `main_unchanged_test_pass`, `pr_unchanged_test`) keep their evidence rules for everything else. A failure with several annotations keeps its other annotations as candidates.

**Never:** Add a configuration key. Change the gate's use of `ignore_checks`. Touch `same_head_pass` evidence rules.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Policy job, workflow path | Failed check "merge-policy" with one annotation at `.github/workflows/ci.yml`, title "merge-policy"; PR changed other files | No candidate, no flake item | None |
| Ignored check | The same check named in `ignore_checks`, annotation at any untouched path | No candidate | None |
| Real test failure | Failed check "tests" with an annotation at `tests/test_x.py` (a path the PR did not change) and a test id | Candidate `pr_unchanged_test` opens as today | None |
| Mixed annotations | One check with a workflow-path annotation and a test annotation | Only the test annotation is a candidate | None |
| Changed path | Annotation on a path the PR changed | No candidate (unchanged) | None |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/merge_flakes.py:289-292` -- `record_pull_flakes` loops failed checks on the PR head and calls `_candidates`. Add a keyword `ignored_checks: Iterable[str] = ()`; skip a failure whose `fields["name"]` is in it.
- `src/plotroom/core/merge_flakes.py:165-198` -- `_candidates`: in the annotation loop, skip a path under `.github/` (use a small helper beside `has_test_identity`, e.g. a path prefix check on the normalized `path`).
- `src/plotroom/adapters/github/details.py:512` -- the `partial(record_pull_flakes, ...)` call; pass `ignored_checks=self.ledger.merge_gate_policy.ignore_checks`.
- `src/plotroom/core/merge_gate.py:67,263` -- `ignore_checks`; read only.
- `tests/test_merge_flakes.py` -- existing harness for candidates; add the matrix rows there.

## Tasks & Acceptance

**Execution:**
- [ ] `core/merge_flakes.py` -- ignored-check skip and workflow-folder path skip -- stops the false candidate
- [ ] `adapters/github/details.py` -- pass the configured ignored checks -- wires the config
- [ ] `tests/test_merge_flakes.py` -- one test per matrix row, including the unchanged real-failure candidate -- proves both directions

**Acceptance Criteria:**
- Given a fixture policy job failing on an untouched workflow path, when the pull flakes are recorded, then no flake candidate opens, with or without the check in `ignore_checks`.
- Given a real test failure outside the PR's files, when recorded, then a `pr_unchanged_test` candidate still opens.

## Implementation Notes

## Plan Change Log

## Review Triage Log

Quick lens, pass 1: 4 findings.

| Verdict | Route | Finding and action |
|---|---|---|
| medium | patch | the workflow-folder skip also dropped annotations for `same_head_pass`, which the plan forbids touching; it now applies only on the unchanged-path branch (`pr_unchanged_test`, `main_unchanged_test_pass`) |
| low | patch | no tests pinned the other patterns; added for `same_head_pass` and `main_unchanged_test_pass` |
| low | none | `ignored_checks` reaches only the PR path; kept, as the plan's Code Map says, because a flaky ignored check recovering on one head is still a real flake candidate |
| none | none | the ignored-check match is exactly the gate's (exact, case-sensitive); path normalization is already guarded by `has_test_identity` |

## Verification

**Commands:**
- `uv run pytest tests/test_merge_flakes.py tests/test_github_junit.py` -- expected: all pass
- `uv run ruff check src tests && uv run pyright` -- expected: clean
