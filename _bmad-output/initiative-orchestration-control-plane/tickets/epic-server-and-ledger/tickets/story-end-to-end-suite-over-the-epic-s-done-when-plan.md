---
title: 'Complete the Epic 1 acceptance suite'
type: feature
ticket: '16'
created: '2026-11-28'
status: built
baseline_revision: 'c5033a8d84662954237b68d0394eef45e235dee4'
route: full
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent">

## Intent

Exercise each Epic 1 Done-when line in CI against the real daemon and disposable Compose where applicable. Reuse prior public release evidence.

## Boundaries & Constraints

Use the existing tests and Compose fixture. Scope any synthetic input to disposable local state. Keep live deployment, external fixtures, and new publication out of this batch.

</frozen-after-approval>

## Code Map

- `tests/test_serve_http.py` starts the production CLI on a fresh per-test data directory.
- `tests/test_actions.py`, `tests/test_transport_contract.py`, and `tests/test_watch.py` exercise the existing local failure, role, and wait contracts.
- `deploy/bridge_smoke.py` owns the existing isolated Compose restart and delivery fixture. Reuse its CLI helper, image identity check, credentials, port, and cleanup.
- `.github/workflows/ci.yml` already runs the two Python jobs and the Compose image job.

## Tasks & Acceptance

- [x] Add a local real-CLI restart comparison over a nonempty board.
- [x] Add missing Compose witnesses and keep the existing worker and bridge delivery assertions.
- [x] Verify the seven checks below. All four [exact-main jobs](https://github.com/mgd43b/plotroom/actions/runs/46192468674) passed on 1802b4ec, including the [Compose image witness](https://github.com/mgd43b/plotroom/actions/runs/46192468674/job/141126165074).

| Done-when | Witness |
| --- | --- |
| Data-directory lock | A second local CLI and a second Compose service on the same respective data directories exit with the lock refusal while the owner remains up. |
| Failed action and acknowledgment | The local daemon and Compose runtime each surface a failed action as a next item, then close it through `ack`. |
| HTTP and stdio roles | The transport contract and the Compose fixture each prove orchestrator lane start and worker refusal over both transports. |
| Restart and watch | Both environments return an equal nonempty `snapshot()` and `next()` after restart. The watch process is waiting before the new item arrives and returns before the timer recheck. |
| Image, project file and readiness | The pinned local image serves the single configured project from the named volume. Readiness and the persisted decision survive the real Compose restart. |
| CI | Locked 3.14 and 3.15 jobs run lint, format, types, dependency checks and pytest including transport. The image job runs the disposable Compose checks. |
| First publication | [v0.1.0](https://github.com/mgd43b/plotroom/releases/tag/v0.1.0) pins the baseline revision above. [Green CI](https://github.com/mgd43b/plotroom/actions/runs/46186264879) preceded [wheel and image publication](https://github.com/mgd43b/plotroom/actions/runs/46187484289). The public wheel started via clean `uvx` and anonymous GHCR readback verified `sha256:04b98397d15586fa37e7f77d5b15f35ad937282ec4cdb9fa090c4e3aa86540f3`. |

## Implementation Notes

- The Compose fixture uses a normal named-worker message to fire a mark action. The target lane has no PR, so applying the ready mark fails under the normal runtime. The failure stays open across restart and the original operator acknowledges it.
- The CLI subprocess uses the regular `watch` command against the Compose HTTP listener, with a fixture-only callback that emits its own wait progress. The test gates ingress on that callback and bounds the response before the first timed recheck.

## Plan Change Log

## Review Triage Log

- Patched a witness gap. The old progress marker proved a separate MCP client was waiting, and CLI cursor replay could pass. The progress marker now comes from the CLI's own request.
- Patched restart timing. A periodic tick can change full-response cursors independently of restart. Both disposable restart fixtures schedule ticks outside their verification window.

## Verification

- The focused daemon, action, watch, intake, transport, and Epic 2 harness suites passed 122 tests per locked interpreter. The restart test also passed on both interpreters after the tick interval change.
- After rebasing onto the release-evidence merge, the combined #26 and #27 selection passed 129 tests per locked interpreter at `5d85909f5366600170b0e97e6be2dd0b44d625e7`. Fresh disposable Compose passed at the same revision.
- The CI Compose command passed on a locally built image and a disposable project. It witnessed lock refusal, both role checks, the same nonempty board across restart, a failed item closed by `ack`, project readiness and its single database, a live CLI watch wake, and the existing bridge and intake checks.
- Ruff, Pyright, the dependency check, and actionlint passed. The exact merge passed 129 focused tests per locked Python, disposable Compose, and all four main CI jobs. The suite reuses the verified public v0.1.0 release evidence.
- [Built in PR #249](https://github.com/mgd43b/plotroom/pull/249)
