---
title: Require a running local daemon for pilot watch
type: bugfix
ticket: 8
created: '2026-11-29'
status: built
baseline_revision: '781d11c2c9e67e3228f030028f6e171b2853c468'
route: oneshot
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
context:
  - '{project-root}/AGENTS.md'
---

<frozen-after-approval reason="human-owned intent">

## Intent

The documented pilot watch command can start a daemon after an intentional stop. Add a local-only opt-in that uses the existing verified local connector and refuses when the daemon is unavailable. Keep default and remote watch behavior, token selection and cursor semantics.

Use the opt-in in the pilot runbook and goal. Prove failure without a listener or database on a stopped fixture and correct wake from a supplied cursor on an already-running local fixture.

</frozen-after-approval>

## Implementation Notes

- Use the public spelling `watch --existing-local` to match the connector it invokes. Explicit URL and this option are mutually exclusive. Config and local token selection retain the connector’s existing rules.
- The test tries the same request before and after the disposable daemon starts, then retrieves a board change written after the supplied cursor and before watch connected. Existing watch and pilot tests cover ordinary behavior.
- The combined changes include the canonical #256 handoff on its verified base. Verify the ordinary watch connector invocation and the explicit HTTP watch path, including its bearer and cursor. The existing daemon-start suite covers the real on-demand bootstrap.

## Review Triage Log

- Initial independent inspection found no actionable issues with existing-local discovery, connection retries, credential selection, and cursor handling.

- Low, patched. Follow-up identified a detached-daemon leak if the added startup test timed out before lock acquisition. The watch regression now checks the connector invocation without launching a background process. The existing daemon-start suite covers auto-start. The warm watch test checks the exact event cursor.

- Final combined independent review confirmed no production overlap with #257 and cleared the existing-daemon, authentication, cursor, and guidance changes.

## Verification

- `uv run --locked python -m pytest -q tests/test_watch.py tests/test_clerk_import.py tests/test_clerk_pilot.py tests/test_daemon_start.py`
- Ruff, Pyright, core dependency check and independent worker review.
- The broader watch and daemon-start run passed 131 tests. The final combined fixture run passed 116 tests on each locked Python version.

Built: [PR #258](https://github.com/mgd43b/plotroom/pull/258).
