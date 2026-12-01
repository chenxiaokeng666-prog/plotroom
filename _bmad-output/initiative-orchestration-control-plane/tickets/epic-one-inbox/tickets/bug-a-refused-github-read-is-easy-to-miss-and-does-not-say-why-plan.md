---
title: 'A refused GitHub read is easy to miss and does not say why (#271)'
type: bugfix
ticket: '20'
created: '2026-11-30'
status: built
baseline_revision: 'fb440a6d8c38583a3b1827376a351e13b2d3003c'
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

**Problem:** When GitHub answers 401 or 403 (not a rate limit) to a read, such as check runs a fine-grained PAT cannot read on a private repository, the poller collapses it into `GitHubUnavailable`, logs one warning per head without the status, and marks the resource incomplete. `snapshot()` still says GitHub is available and every `merge_gate` answers a bare `checks_unreadable`. The GitHub App credential also requests no `statuses` permission although the gate reads commit statuses.

**Approach:** Carry the refusal (status and endpoint) from the read, record it on the incomplete resource, log it once per resource and status, show it in `snapshot().github`, and make the gate's reason say the credential cannot read the resource. Add the missing App permission.

## Boundaries & Constraints

**Always:** Reason codes stay as they are (`checks_unreadable`, `commit_statuses_unreadable`); only their message changes. A later successful read of the resource clears the recorded refusal. `snapshot()` stays within its token budget (bounded list). Log lines carry the endpoint path, HTTP status and resource name, never a token or response body.

**Never:** Treat a refusal as a rate limit or set `github.available` false for it. Add new tables or migrations. Change 404 handling. Touch merge-gate rules other than the two reason messages.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Checks refused | Fixture answers 403 (no rate-limit headers or message) for check runs | One warning naming resource `checks`, the endpoint path and status 403; the resource is incomplete with a recorded refusal; `snapshot().github.unreadable` has an entry with resource `checks`, status 403 and a reason; `merge_gate` reason message says the credential cannot read the check runs (HTTP 403), code `checks_unreadable` | Poll continues; other resources still refresh |
| Same refusal repeats | The same refused read on the next polls and on a new head | No further warning for that resource and status | None |
| Refusal changes | The read now answers 401 or 500 instead of 403 | Recorded refusal updates and one new warning | None |
| Access granted | The next read succeeds | `unreadable` entry disappears, resource complete | None |
| Statuses refused | 403 for commit statuses | Same shape with resource `commit_statuses`; gate message names commit statuses | None |
| Rate limit | 403 with `X-RateLimit-Remaining: 0` | Existing rate-limit path, no refusal recorded | Unchanged |
| App token | `_READ_PERMISSIONS` | Includes `statuses: read` | None |

</frozen-after-approval>

## Code Map

- `src/plotroom/adapters/github/__init__.py:34-46` -- `GitHubUnavailable`, `GitHubRateLimited`; add `GitHubRefused(GitHubUnavailable)` carrying `status` and `endpoint`.
- `src/plotroom/adapters/github/read.py:120-132` -- `_read` raises `GitHubUnavailable` for any non-200; raise `GitHubRefused` for 401 and 403 after the rate-limit check, endpoint = URL path.
- `src/plotroom/adapters/github/details.py:764-815` -- `_refresh` catches `_READ_ERRORS`; the statuses read has its own `except` and logs `COMMIT_STATUSES`. `_mark_incomplete` (730-762) writes `GitHubResource((), complete=False, attributes=...)`: add a `refused` attribute (`{"status", "endpoint"}`). Log under `plotroom.github` with `extra`; dedupe by (resource, status) in a poller-level dict and drop the entry on a successful read.
- `src/plotroom/adapters/github/details.py:160-175` -- `confirm_gate` swallows errors; leave behavior, but a refusal there needs no new logging.
- `src/plotroom/adapters/github/app_credential.py:26-33` -- `_READ_PERMISSIONS`; add `"statuses": "read"`.
- `src/plotroom/core/github.py:92-95` -- `GitHubSummary`; add `unreadable: tuple[dict[str, Any], ...] = ()`.
- `src/plotroom/adapters/store_sqlite/github_sql.py:194-197` -- `summary()`; read incomplete `github_resources` rows whose attributes hold `refused`, dedupe by (resource, status), cap at 8, newest first.
- `src/plotroom/core/snapshot.py:102-106` -- `board["github"]`; add `unreadable` when non-empty, each `{resource, status, reason}`.
- `src/plotroom/core/merge_gate.py:215-220,~240` -- `_rule_checks` reason messages; use the `refused` attribute of `checks` / `commit_statuses`.
- `tests/fakes.py:876` -- builds `GitHubSummary`; defaults keep it valid.
- Tests: `tests/test_github.py` (fixture server, `FixtureGitHub`), `tests/test_github_app.py`, `tests/test_github_commit_statuses.py`, `tests/test_merge_gate_rule*.py`. Do not change existing assertions on reason codes.

## Tasks & Acceptance

**Execution:**
- [x] `adapters/github/__init__.py`, `read.py` -- add `GitHubRefused`, raise it for 401/403 -- carries status and endpoint to the poller
- [x] `adapters/github/details.py` -- record `refused` on the incomplete resource, log once per (resource, status), clear on success, update when the refusal changes -- makes the cause durable and visible
- [x] `adapters/github/app_credential.py` -- request `statuses: read` -- gate reads statuses
- [x] `core/github.py`, `store_sqlite/github_sql.py`, `core/snapshot.py` -- summarize refused resources in `snapshot().github.unreadable` -- names resource and reason
- [x] `core/merge_gate.py` -- reason messages say the credential cannot read the check runs or commit statuses (HTTP n) when a refusal is recorded -- tells the operator what to fix
- [x] tests -- one per matrix row; a gate test for both resources; an App-permissions assertion; a snapshot-budget test with many refused resources

**Acceptance Criteria:**
- Given a fixture GitHub answering 403 for check runs, when the poller refreshes, then exactly one warning is logged per resource and status with endpoint, status and resource, and `snapshot().github` lists the unreadable resource with its status and reason.
- Given that state, when `merge_gate` runs for an open PR, then its reason has code `checks_unreadable` and a message saying the credential cannot read the check runs.
- Given the credential is fixed, when the next poll succeeds, then the entry and the warning state are gone.
- Given the App credential, when it mints a token, then the request asks for every permission the gate reads, including `statuses`.

## Implementation Notes

A 500 after a recorded 403 clears the refusal and logs the generic warning, because a server error is not a credential refusal; 401 updates the record. Standing refusals rewrite their row each poll so the snapshot keeps showing them (15-minute window).

## Plan Change Log

## Review Triage Log

Quick lens, pass 1: 6 findings, all verified real (4 medium, 2 low), all routed to patch.

| Verdict | Route | Finding and action |
|---|---|---|
| medium | patch | `unreadable` entries ran before the lane loop and could starve lanes and raise; moved after lanes and items, with a lane-wins budget test |
| medium | patch | rate-limit paths left a stale `refused` attribute; `_mark_incomplete` now always clears it and the log state, with a test |
| medium | patch | an unchanged refusal froze the row's `as_of`, and the cross-scope newer-row rule hid a standing refusal; repeats now rewrite the row, the query lists refused rows, the ledger keeps those seen within 15 minutes, with poller tests for two scopes |
| medium | patch | log dedupe was cleared by any scope's success; now pruned only at the end of a pass with no refusal for that resource, with a test |
| low | patch | on-demand statuses read dropped the refusal; it now carries the `refused` attribute |
| low | patch | the plan's Verification command omitted the new test file; added |

## Design Notes

The refusal rides on the existing incomplete resource row (`attributes`), so it survives restarts without a migration and clears on the next successful `apply_resource`. Gate reads it from the resources it already receives.

## Verification

**Commands:**
- `uv run pytest tests/test_github.py tests/test_github_refusal.py tests/test_github_app.py tests/test_github_commit_statuses.py tests/test_github_details.py tests/test_merge_gate_rule1.py tests/test_merge_gate_rule2.py` -- expected: all pass (no xdist here, so one process)
- `uv run ruff check src tests && uv run pyright` -- expected: clean
