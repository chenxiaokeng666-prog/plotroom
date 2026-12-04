---
title: 'Get the CI test job well under its time limit'
type: bugfix
ticket: '18'
created: '2026-12-03'
status: built
baseline_revision: 'a8713980431edeb71bde8b249233cbe119874031'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** CI's `check` job takes 11 to 15 minutes against its 15-minute limit, almost all of it the serial `uv run pytest` step, so a slow runner cancels a required check with no test failing (Refs #373).

**Approach:** Run the suite in parallel with `pytest-xdist` (dev-only) inside the existing `check` matrix jobs, list the slowest tests in each run, name a hung test or step, and document the setup for contributors.

## Boundaries & Constraints

**Always:** Keep the job names `check (python 3.14)` and `check (python 3.15)`. Keep the job limit at 15 minutes. A test that cannot share a process, port or temp directory is fixed or isolated. Plain `uv run pytest` stays serial and has no per-test timeout. The new dependency is in the `dev` group only.

**Never:** Raise the job limit. Change the ruleset or `scripts/merge_gate.py`. Retry or rerun tests (no rerun plugin). Split into more jobs while parallel runs meet the 10-minute bound. Add a runtime dependency.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Normal CI run | PR or push to main | Both `check` jobs pass in at most 10 minutes; the log lists the 25 slowest tests | No error expected |
| Hung test, sync or async | One test never returns | After 300 s its worker dumps stacks and exits; the run fails naming the test; other tests still run | `worker 'gwN' crashed while running '<nodeid>'` |
| Hang outside a test | Collection, worker shutdown, or teardown after a failure never returns | The `Tests` step times out before the job limit | The failure names the step |
| Local plain run | `uv run pytest` | Serial, as today | No error expected |

</frozen-after-approval>

## Code Map

- `.github/workflows/ci.yml` -- `check` job, `timeout-minutes: 15`; the `Tests` step is `uv run pytest`. Only this step changes.
- `pyproject.toml` -- `[dependency-groups] dev`; `[tool.pytest.ini_options] addopts = "-ra"` stays without `-n`. `uv.lock` changes with it (CI runs `uv sync --locked`).
- `tests/test_repo_config.py` -- already pins `ci.yml` against the ruleset (`ci_check_names`); add the pins for the new flags here.
- `tests/patience.py` -- `HANG_GUARD` is 60 s × `PLOTROOM_TEST_PATIENCE`; the per-test backstop must sit well above it. Do not change it.
- `tests/` -- daemons use port 0, `tmp_path` and private `/tmp` socket dirs; ports 41000-41003 are never bound; no module or session fixtures.
- `README.md` `## Documentation` table -- add the contributor doc; `tests/test_docs_setup.py` reads README and `docs/*.md`.

## Tasks & Acceptance

**Execution:**
- [x] `pyproject.toml`, `uv.lock` -- `uv add --dev pytest-xdist` -- the parallel runner
- [x] `.github/workflows/ci.yml` -- `Tests` step runs `uv run pytest -n auto --dist worksteal --durations=25 -o faulthandler_timeout=300 -o faulthandler_exit_on_timeout=true`, with a step `timeout-minutes: 12`
- [x] `tests/test_repo_config.py` -- pin: parallel flag, durations, per-test timeout above `HANG_GUARD`, step limit below the job limit, job limit not raised
- [x] `tests/` -- fix or isolate whatever fails in parallel or under the throttle
- [x] `CONTRIBUTING.md`, `README.md` -- how CI runs the tests, how to run the same locally, how to find slow and hung tests

**Acceptance Criteria:**
- Given hosted runners, when three CI runs complete, then every `check` job on both Pythons took at most 10 minutes
- Given a throwaway sync hang and async hang, when the CI command runs with a short timeout, then each failure names its test
- Given the CI command, when it runs locally at 4 workers, plain and under the process-group freeze throttle, then no test fails
- Given a parallel run with `HOME` set to an empty directory, when it ends, then no test depended on a shared file there

## Implementation Notes

- 2026-12-03: the coordinator approved the plan with conditions: any hang-exit dependency stays dev-only and must not fight `HANG_GUARD` or its scaling; plain local runs stay serial; three CI runs and one local run under the freeze throttle with parallel workers; a test that only passes because of single-process ordering is fixed or listed as found, not fixed.
- Shared machine: run at most one local suite at a time, with at most 8 workers; never touch a running plotroom daemon or `~/.config/plotroom`. The full-suite and throttle runs under Verification belong to the orchestrating session; the implementer runs targeted tests only, and does not commit or push.
- Public repository: no private host or project names. American English.
- Local evidence on `be14d09`, CI's options, 4 workers, empty `HOME`: Python 3.15.2 with the collected order reversed, 2,703 passed in 156 s; Python 3.14 under the #329 freeze throttle (`throttle.py 20 60`, about a quarter speed), 2,703 passed in 425 s, slowest test 75 s. Nothing was written under `HOME`. No test failed in any parallel run, so no test needed a fix or isolation.
- After the review patches and a merge of `main` (release 0.3.2): ruff, pyright and depcheck clean; the CI command at 4 workers, 2,703 passed in 140 s. The three CI runs are reported on the pull request.
- PR review, two findings, both patched: `CONTRIBUTING.md` now says the hung test is named only if its limit expires, and the run ends, before the step limit; the hang probe drops an inherited `PYTEST_DISABLE_PLUGIN_AUTOLOAD`, which made the child reject `-n` (reproduced: exit 4, `unrecognized arguments: -n --dist`).
- Hosted CI on the pull request, 4/4 workers (job time, `Tests` step in parentheses):
  - `b1c4849`: 3.14 316 s (290 s), 3.15 261 s (236 s); 2,703 passed on 3.14.
  - `e125bb7`: 3.14 283 s (260 s), 3.15 342 s (312 s); both jobs passed.
  Before the change the jobs took 11 to 14.5 minutes. The bound is 600 s. The third run, on the commit that adds this record, is reported on the pull request.

## Plan Change Log

## Review Triage Log

Pass 1 (quick), 2026-12-03. Verdicts: 0 high, 0 medium, 4 low, 0 false, 0 maybe-false; one finding rejected as a plan edit.

| Finding | Verdict | Route | Evidence |
|---|---|---|---|
| `UV_PYTHON=3.15 uv run pyright` still checks as 3.14 | low | patch | `[tool.pyright] pythonVersion = "3.14"`; CI passes `--pythonversion`. Doc corrected. |
| The `-v` advice cannot locate a collection or shutdown hang | low | patch | No test is unfinished in either case. Advice narrowed. |
| The per-test-limit pin ignores workflow-level `env` | low | patch | The merge read only job and step `env`. Workflow `env` added. |
| A test starting over 420 s into the step hits the step limit before its own | low | reject | Real, but the failure still names the step, which the ticket allows; the test step takes minutes, and moving either limit trades one cliff for another. |
| Run evidence for the acceptance criteria is not recorded yet | low | reject | The fix is to edit this plan; the runs belong to the orchestrating session and are recorded under Implementation Notes. |

## Design Notes

**Measurements** (before the change, at `a871398`):

- CI, two `main` runs: the `Tests` step took 761 to 818 s per job; all other steps about 25 s.
- Local serial, 16-core macOS: 2,699 passed in 533 s; calls 469 s, setup 29 s, teardown 29 s.
- Time is spread out: longest test 14 s, top 25 173 s, top 100 340 s; largest file `test_daemon_start.py` 94 s.
- Trial, 4 workers (`pytest-xdist` 3.8.0, `worksteal`, empty `HOME`): 2,699 passed in 142 s (3.8x), 333 s of CPU, nothing written under `HOME`, slowest tests unchanged.

**Choice.** Parallel runs keep the required check names; a split would need an aggregate job for the same speed, and speeding up single tests cannot reach the bound.

**Hang naming.** pytest 9's own `faulthandler_exit_on_timeout` needs no second plugin; a trial with a sync and an async hang under xdist named both. It is on the CI command line, not in `pyproject.toml`, so a large local `PLOTROOM_TEST_PATIENCE` is not cut off.

## Verification

**Commands:**
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright` -- expected: clean
- `uv run python tests/depcheck.py` -- expected: pass
- `uv run pytest -n 4 --dist worksteal --durations=25 -o faulthandler_timeout=300 -o faulthandler_exit_on_timeout=true` -- expected: all pass
- the same under `throttle.py RUN_MS STOP_MS --` (from the #335 body) -- expected: all pass
