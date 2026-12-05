---
title: 'A one-shot command reads the merge gate for a pull request'
type: feature
ticket: '41'
created: '2026-12-05'
status: built
baseline_revision: '05090fd2d7581c9c10eba6d5f077e91a95c18e25'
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

**Problem:** A merge script cannot read the merge gate: `merge_gate` is an MCP tool and the command line has no one-shot read.

**Approach:** `plotroom gate PR --head SHA [--main SHA]` calls the `merge_gate` tool once through the stdio proxy, with `expected_head_sha` (and `expected_main_sha`), prints the tool's payload unchanged as JSON and exits 0 for MERGE, 3 for REFUSE and 1 when the call fails (2 stays argparse's). It never starts a daemon: without `--url` it uses only a running local daemon and a locally stored token. Roles are the daemon's: a worker token is refused as the tool refuses it. Approval: the coordinator's brief (mgd43b: "File all seven", "i want it in a single PR").

</frozen-after-approval>

## Implementation Notes

Oneshot: about 80 lines in `src/plotroom/app/cli.py`, beside `_watch`.

## Verification

**Commands:**
- `uv run pytest -q tests/test_cli_gate.py` -- expected: pass

- Before the change, on unchanged source: every test in `tests/test_cli_gate.py` failed (no `gate` command).
- A MERGE through the command needs full gate evidence; it is covered by `gate_exit` and by the request the command sends (`gate_request`), and `merge_gate`'s own tests cover the verdict.

## Review Triage Log

One quick lens. high 0, medium 3, low 4, false 0.

- medium, patched: configuration errors surface in the `connect` child and exit 1, not 2; the help and docs now say 1 covers a missing config or token and 2 is a usage error. `--url` and `--token-id` now exclude each other (2).
- medium, patched: the test could not show the head is sent; `gate_request` builds the arguments and `test_the_request_is_pinned_to_the_head_and_the_main_sha` checks the head and `--main`.
- medium, patched: an answer with no verdict exited 3; it exits 1 now.
- low, patched: the exit-code test asserted a constant; it now pins 3 and 1.
- low, patched: the docs said the failure JSON is the error; it is the `{"ok": false, "error": ...}` envelope, and the docs say so.
- low, patched: the example used a here-string under a `sh` fence; it is fenced `bash`.
- low, patched: the new section split the evidence-age paragraph; it now follows it.
