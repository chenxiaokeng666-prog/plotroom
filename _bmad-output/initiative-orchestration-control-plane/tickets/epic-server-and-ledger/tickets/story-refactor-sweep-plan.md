---
title: 'Reconcile the Epic 1 refactor sweep'
type: chore
ticket: '12'
created: '2026-11-28'
status: built
baseline_revision: 'c5033a8d84662954237b68d0394eef45e235dee4'
route: oneshot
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

Reconcile deferred Epic 1 findings and verify each contract using the existing tests on the released baseline.

</frozen-after-approval>

## Implementation Notes

| Finding | Disposition |
| --- | --- |
| Port discovery during paused HTTP shutdown | [#190](https://github.com/mgd43b/plotroom/pull/190) adds the assertion to `test_cancelling_during_uvicorns_own_shutdown_waits_for_it_and_keeps_the_lock`. It verifies the file is removed while the original owner still holds the lock. |
| Existing token ID with a wrong digest | `test_rejected_bearers_skip_whole_snapshot_validation` rejects the wrong secret and still authenticates the original token. |
| Concurrent local token updates | #190 adds `test_concurrent_local_tokens_stay_scoped_to_their_instances`. Two threads issue tokens for different daemon instances, contend for the shared registry, and verify both entries. A separately opened file descriptor verifies kernel lock exclusion during each registry read and write. |
| Receipt replay after writer-rule withdrawal | #190 adds `test_withdrawn_writer_rule_refuses_receipt_replay`, which verifies refusal and no extra write. |
| HTTP snapshot called by a drain token | `test_every_registered_tool` checks refusal when using the drain bearer over both HTTP and stdio. |
| Closed stdout and silent open stdin | [#198](https://github.com/mgd43b/plotroom/pull/198) covers the pipe and terminal cases in `test_closing_stdout_ends_the_proxy_while_stdin_is_still_open` and `test_closing_stdout_ends_the_proxy_while_terminal_stdin_is_open`. |
| Startup reason rotates before readback | #198 adds `test_a_startup_failure_is_read_across_real_log_rotation`. |
| Writer queue cap | [#50](https://github.com/mgd43b/plotroom/pull/50) declined a cap pending a backpressure policy. The scope decision stands. |

## Plan Change Log

## Review Triage Log

The independent review found no remaining sweep regression. Opening review corrected the token witness to describe thread-based issuance and kernel lock verification.

## Verification

The named regressions passed 11 cases each in the locked CPython 3.14.10 and 3.15.2 environments. The released baseline passed [main CI](https://github.com/mgd43b/plotroom/actions/runs/46186264879). Verify exact merge CI before recording native completion.

- [Built in PR #249](https://github.com/mgd43b/plotroom/pull/249)
