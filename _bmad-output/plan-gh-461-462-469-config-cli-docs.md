---
title: 'Install on a compatible SQLite, import decorated clerk headings, and report unknown home paths as config errors'
type: bugfix
ticket: ''
created: '2026-12-10'
status: built
baseline_revision: '9a988954fc8b8005cebbb89db412ea600bc4728c'
route: oneshot
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md', '_bmad-output/backlog/bug-the-quick-start-can-install-on-an-older-managed-python-below-the-sqlite-floor.md', '_bmad-output/backlog/bug-clerk-import-drops-open-prs-under-a-heading-with-closing-hashes.md', '_bmad-output/backlog/bug-an-unknown-home-directory-in-daemon-configuration-causes-a-traceback.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Backlog 66, 67 and 74 (#461, #462, #469), from the 2026-12-10 bug hunt against main `9a98895`. The quick
start can install onto an older managed Python whose SQLite is below the floor, and the diagnostic then gives advice the
user already followed; clerk import drops every open PR under `## Open PRs ##`; and an unknown `~user` in a path setting
raises a traceback instead of a configuration error.

**Approach:** The quick start upgrades the managed Python first, and the diagnostic names the upgrade for the running
Python version. Section headings drop an ATX closing sequence before matching. Every path setting expands `~` through
one helper that turns an unknown home into a `ConfigError` naming the setting. Shipped with the other remaining
groups in one PR, as the owner asked on 2026-12-10 ("we can do a single PR for all of these"); the go-ahead to build was
"have a session fix those".

</frozen-after-approval>

## Implementation Notes

- Oneshot: three small, separate defects. `uv tool install --reinstall` only promises to reinstall packages, so the diagnostic says to reinstall Plotroom on the upgraded Python without naming that flag.

## Review Triage Log

Pass 1 (quick lens): 6 findings. high 0, medium 3, low 3, false 0.

| # | Finding | Verdict | Route | Evidence / action |
|---|---|---|---|---|
| 1 | A NUL in a `~user` name still raises a traceback | medium | patch | `expand_path` refuses NUL and catches `ValueError`; test. |
| 2 | Embedder `key_file` keeps its own expansion | low | patch | Uses `expand_path`. |
| 3 | `plotroom connect` and `daemon_env` expand `PLOTROOM_CONFIG` unguarded | medium | patch | Both use `expand_path`; `daemon_env` test. |
| 4 | Clerk test passes on refusal | low | patch | Requires the rows to import. |
| 5 | Stripping closing hashes in `_sections` changes trigger import | medium | patch | `_sections` restored; only `parse_ledger` strips them. |
| 6 | "Reinstall Plotroom on it" names no command | low | patch | Names `uv tool install --reinstall --python X.Y --managed-python plotroom`. |

## Verification

**Commands:**
- `uv run pytest tests/test_config_cli_edges.py tests/test_clerk_import*.py tests/test_config*.py tests/test_sqlite_floor.py` -- expected: all pass
