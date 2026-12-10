---
title: The CLI has no version flag
type: bugfix
ticket: 49
created: '2026-12-10'
status: built
baseline_revision: 6272431d8a482bcaed683bc480f529fae91b9e2c
route: oneshot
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

**Problem** Operators need to inspect package metadata to identify their installed version.

**Approach** Add a root parser version action in `src/plotroom/app/cli.py` backed by installed distribution metadata. Test the installed console script in a temporary directory with a missing config. It must print the package version on stdout and exit 0 without a subcommand or daemon.

</frozen-after-approval>

## Implementation Notes

A root parser action fits the existing CLI dispatch and keeps the version lookup tied to the installed distribution.

The installed-script test reproduced the missing-subcommand error before the version action was added.

## Plan Change Log

## Review Triage Log

- Quick review reported no findings.
- Patched after PR review. The source checkout entry point can run without distribution metadata. Preserve parser behavior in that case and report `plotroom unknown` for the version flag. Both missing-metadata cases reproduced the error before the patch.

## Verification

- `uv run pytest tests/test_cli_version.py` verifies the installed entry point, exit status, and parser behavior without installed metadata.
