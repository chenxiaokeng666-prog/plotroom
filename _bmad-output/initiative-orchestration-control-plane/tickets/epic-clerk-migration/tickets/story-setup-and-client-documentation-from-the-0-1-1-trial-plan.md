---
title: "Setup and client documentation from the 0.1.1 and 0.1.2 trials"
type: feature
ticket: 'story-setup-and-client-documentation-from-the-0-1-1-trial'
created: '2026-12-01'
status: built
baseline_revision: '65932a68fcc1883d312546a2eb099054e211503c'
route: full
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

**Problem:** The 0.1.1 trial had to discover setup details that the README and docs did not give, and `plotroom connect --help` hid `--existing-local`.

**Approach:** Check each item of the ticket against the README and `docs/` as rewritten in #292 and #298, fill only the gaps, and list `--existing-local` in `--help`. The docs also describe batch 3's behavior.

## Boundaries & Constraints

**Always:** Every example parses with the real CLI parser or a TOML parser in a test. American English; no private repository or infrastructure names.

**Never:** Document behavior the code does not have, or give a wall-clock time that was not measured.

</frozen-after-approval>

## Code Map

- `src/plotroom/app/cli.py` -- `connect --existing-local` help
- `README.md`, `docs/features.md`, `docs/tools.md`
- `tests/test_docs_setup.py`

## Tasks & Acceptance

**Coverage of the ticket's items, checked against the docs before this change:**

| Item | Before | Now |
|---|---|---|
| Token that reads a private repository; App permissions | App list complete; the PAT advice was incomplete and named no private-repository rule or env var example | Classic token (`repo`) or App for a private repository, since a fine-grained token cannot read its check runs (the 0.1.1 trial's finding and epic 2's decision), the env var name, and the `checks_unreadable` and `commit_statuses_unreadable` consequences (gap filled) |
| `connect --existing-local` in `--help` and the snippets | Snippets already used it; `--help` suppressed it | Help text added; test (gap filled) |
| `lane_ready` needs the PR open at that head | A precondition sentence only | README and `features.md` say so and describe the new refusal (#308) (gap filled) |
| Fixed local tokens file and what `token issue` writes | Already in README step 4 | Added that the path is fixed and `--no-local` skips it |
| `watcher_not_running` and `plotroom watch` | Absent | README bullet with the `watchers` setting and a loop (gap filled) |
| Every role sees every tool, calls are checked | Already in `docs/tools.md` and the README intro | Added to the setup details |
| `goal_set`'s `text` argument | "goal text", argument not named | Example call names `name`, `text`, `request_id` (gap filled) |
| Copy-paste Codex config with per-tool approval | One tool shown | Complete worker configuration; test checks tool names exist (gap filled) |
| Default port and how to change it | Already in README | None |
| Python 3.14 and `uvx --managed-python` | Already in README | None |
| One lane per worker and archiving | Absent | README and `docs/tools.md` (gap filled) |
| How long the first poll takes | Walk progress only | Pages, one request per 100, and the restart pass; backfill rate (#307) (gap filled) |
| Flake candidates and CI policy jobs (Decision, 2026-12-01) | One sentence | A section with the three patterns, which consult `ignore_checks`, and a TOML example (gap filled) |

## Implementation Notes

- The first-poll time is given as a request count, not seconds: no live run was allowed.
- The ticket is `hitl`: the Verify line's last clause (a person following only the docs sets up a Claude Code and a Codex worker) is the human's check, asked on #283.

## Verification

**Commands:**
- `uv run pytest -q tests/test_docs_setup.py` -- expected: pass

## Review Triage Log

One quick lens over the combined diff (five tickets), then triage by the lane.

- medium, patched: the token permission list was removed from `docs/features.md`; it is back, with the private-repository rule beside it.
- low, patched: not every example was parsed; every TOML block in the README and `docs/` now parses, the `plotroom watch` loop uses real flags, and the `goal_set` example's argument names are checked against the tool.
