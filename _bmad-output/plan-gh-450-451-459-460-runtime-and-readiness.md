---
title: 'Keep scheduled work running and readiness honest, in the daemon and the chart'
type: bugfix
ticket: ''
created: '2026-12-10'
status: built
baseline_revision: '9a988954fc8b8005cebbb89db412ea600bc4728c'
route: full
route_source: auto
risk: high
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md', '_bmad-output/backlog/bug-one-failed-tick-stops-scheduled-project-work-until-restart.md', '_bmad-output/backlog/bug-one-unavailable-project-takes-the-helm-service-out-of-rotation.md', '_bmad-output/backlog/bug-a-current-schema-ledger-with-a-corrupt-table-reports-ready.md', '_bmad-output/backlog/bug-helm-accepts-project-lists-the-server-refuses.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Backlog 55, 56, 64 and 65 (#450, #451, #459, #460), from the 2026-12-10 bug hunt against main `9a98895`.
One failed tick ends a project's tick loop for the daemon's life while it still reads ready; the chart probes the
aggregate `/readyz`, so one bad project takes its only replica out of the Service; a current-schema file with a
corrupt table reads ready; and the chart accepts project lists the server refuses to start with.

**Approach:** Supervise every runtime background loop (ticks, actions, inputs): log the loop and error class, restart
after 5 s doubling to a minute. Point the chart's readiness probe at `/healthz`. Run a full `quick_check` once per start
in the background after a project serves, and withdraw the project only on a definite verdict of damage. Add `projects`
to the values schema. One `fix:` PR, as the lane brief asks; the owner's go-ahead on 2026-12-10 was "have a session fix
those".

## Boundaries & Constraints

**Always:** logs never quote exception text; shutdown cancels every loop within its current deadline and interrupts the
integrity check before the store closes; a healthy project is never withdrawn by a check that did not finish; the
release check still verifies a chart packaged before this change; `/readyz` and `/readyz/<project>` keep their responses.

**Never:** turn readiness red on a transient loop failure; scan the whole file before a current-schema project becomes
ready; change the migration path's checks or backups; change Compose's health check.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Tick fails once | `database is locked` on a tick write | missed tick runs on restart; `next_tick` advances | error class and loop name logged |
| Loop keeps failing | every run raises | delays 5, 10, 20, 40, 60, 60 s | none |
| Input raises | an input coroutine raises once | input started again | as above |
| One project unavailable | chart probe on the app with `beta` missing | probe path 200; `/readyz/beta` 503 | |
| Corrupt table at head | damaged root page of `decisions` | project withdrawn after the check: readiness 503, tools `unavailable`; runtime stopped | other projects stay ready |
| Check cannot finish | busy or unreadable file | project stays ready | warning logged |
| Daemon stops mid-check | stop during the scan | progress handler interrupts; read connection closed before the store | none |
| Bad project list | duplicate, empty, uppercase | `helm lint`/`template` refuse naming `projects` | |

</frozen-after-approval>

## Code Map

- `src/plotroom/app/runtime.py` -- `ProjectRuntime.start`, `_ticks`, `_actions`, new `_supervised` and `retry_seconds`; `tick_if_due` leaves `next_tick` unchanged on failure, which is what makes the restart run the missed tick.
- `src/plotroom/adapters/store_sqlite/migrate.py` -- `prepare_upgrade` keeps its head-only `quick_check('alembic_version')` (74d784a); new `full_integrity_check(path, stop)` on a read-only connection with a progress handler.
- `src/plotroom/app/serve.py` -- `_Project` gains `damaged`, `integrity`, `integrity_stop`; `_ServingLedgers` live view passed to `build_app` (readiness and middleware read it); `_check_integrity`; `_close_project_resources` stops the check first. `Daemon.ledgers` stays a plain dict (shutdown wakes every ledger).
- `deploy/helm/templates/server.yaml`, `deploy/helm/values.schema.json` -- probe path; `projects` array schema matching `_SLUG` in `src/plotroom/app/config.py`.
- `deploy/chart_release.py` -- `verify_package` runs on bundles from reviewed older SHAs (`bundle_proof`), so it accepts both probe paths.
- `docs/running.md` -- readiness paragraph, backup/corruption paragraph, Helm section.

## Tasks & Acceptance

**Execution:**
- [x] `src/plotroom/app/runtime.py` -- supervise ticks, actions and inputs -- 55
- [x] `src/plotroom/adapters/store_sqlite/migrate.py`, `src/plotroom/app/serve.py` -- background full check and live serving view -- 64
- [x] `deploy/helm/templates/server.yaml`, `deploy/chart_release.py` -- `/healthz` probe; validator accepts both -- 56
- [x] `deploy/helm/values.schema.json` -- `projects` schema -- 65
- [x] `docs/running.md` -- describe loop restart, background check and probe -- 55, 56, 64
- [x] `tests/test_actions.py`, `tests/test_project_integrity.py`, `tests/test_helm_chart_guards.py` -- matrix rows above

**Acceptance Criteria:**
- Given the four tickets' criteria, when the suite runs, then each has a test that failed on `9a98895` and passes now.

## Implementation Notes

- Inputs already retry internally (Switchboard has its own loop); a restart is the same call the runtime makes at start, so supervising them is safe.
- The integrity verdict counts only `quick_check` rows other than `ok`, or `SQLITE_CORRUPT`/`SQLITE_NOTADB`; anything else is logged and ignored.

## Plan Change Log

## Review Triage Log

Pass 1 (quick lens): 14 findings. high 0, medium 6, low 6, false 1, maybe-false 0; 1 deferred.

| # | Finding | Verdict | Route | Evidence / action |
|---|---|---|---|---|
| 1 | Validator comment names a missing test file | low | patch | Comment moved to `READINESS_PATHS`, naming `tests/test_helm_chart_guards.py`. |
| 2 | #451 criterion 2 untested (`verify_package` is mocked) | medium | patch | Probe check extracted to `probes_readiness`; parametrized test covers `/healthz`, `/readyz`, another path, none. |
| 3 | `full_integrity_check` paths untested | medium | patch | Direct tests: sound, damaged, stopped (50,000 rows), cannot open (raises). |
| 4 | Stop test does not check order | low | patch | Test records `stopped` before `store closed`. |
| 5 | Logged retry delay can differ from the sleep | low | patch | Reset runs before the log line. |
| 6 | Every input logs as `input` | medium | patch | Loop name is `input <qualname>`, unwrapping `partial`. |
| 7 | Tick log and second tick unchecked; `_actions` wiring untested | medium | patch | Tick test asserts the log record and a second tick; new action-loop test drives `start()`. |
| 8 | Tick test fails on the baseline only through the new keyword | false | reject | On `9a98895` without the keyword the tick task ends with `OperationalError('database is locked')` (run during confirmation). |
| 9 | Backoff test patches `asyncio.sleep` process-wide | medium | patch | Runtime holds `_sleep`; the test replaces that attribute only. |
| 10 | Parked waits on a withdrawn project are not woken | medium | patch | `_check_integrity` calls `ledger.stop_waiting()` before stopping the runtime. |
| 11 | Webhooks still accepted for a withdrawn project | low | defer | Wakes queue for a stopped poller and are dropped at shutdown; no data read. |
| 12 | Scans start during opening and share the default pool | medium | patch | One task checks projects one at a time after every project has opened. |
| 13 | `projects` not required in the schema | low | patch | `required: ["projects"]`; `null` case added to the chart test. |
| 14 | #459 criterion 2 (ready during the scan) untested | low | patch | Stop test asserts `/readyz/demo` is 200 while the check is blocked. |

## Verification

**Commands:**
- `uv run pytest -n auto --dist worksteal -rf` (3.14 and `UV_PYTHON=3.15`) -- expected: all pass
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright && uv run python tests/depcheck.py` -- expected: clean
- `helm lint --strict deploy/helm` -- expected: 0 failures
