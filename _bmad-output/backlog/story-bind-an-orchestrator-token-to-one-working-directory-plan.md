---
title: 'Bind an orchestrator token to one working directory'
type: feature
ticket: 'story-bind-an-orchestrator-token-to-one-working-directory'
created: '2026-12-03'
status: built
baseline_revision: '884367ca8ba757fd71f5521976a675c84c695ef7'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** Claude Code applies a repository's local MCP entry in every worktree, so the orchestrator's token is usable from every lane session on the machine. Only a written rule stops a lane from calling orchestrator tools.

**Approach:** A token may carry a working-directory binding. The stdio proxy reports its directory on every request; the server refuses a call from a bound token whose reported directory is outside the binding or absent. The binding is set, shown and removed through the offline token administration. Unbound tokens behave as today. A guard against mistakes, not a security boundary: the docs say so.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| Inside | bound `/a/b`, reports `/a/b` or `/a/b/c` | call succeeds | none |
| Outside | bound `/a/b`, reports `/x` | refused | error names the binding, never the token |
| Sibling sharing the prefix string | bound `/a/b`, reports `/a/bc` | refused | same |
| Symlink | reported path is a symlink into the binding (admitted) or the binding is a symlink (resolved); a symlink out of the binding (refused) | decided on the resolved paths | same |
| No directory | bound token, no report (direct HTTP caller) | refused | error names the binding |
| Unbound | token without a binding, any or no report | call succeeds as today | none |
| Old token file | records without the new field | load and authenticate unbound | none |

</frozen-after-approval>

## Code Map

- `src/plotroom/core/roles.py` -- `Identity` gains `binding`; `within_binding` compares resolved path components (adapters may not import `app`, so the check lives here).
- `src/plotroom/app/tokens.py` -- optional `cwd` field on an instance record; `issue(binding=)`, `bind`, `unbind`, `show`; `authenticate` returns the binding.
- `src/plotroom/app/cli.py` -- `token issue --bind-dir`, `token bind`, `token unbind`, `token show`.
- `src/plotroom/adapters/mcp/proxy.py` -- reports `os.getcwd()` in `x-plotroom-cwd` (percent-encoded) with a bearer; relays a 403 `{"error": ...}` body as the JSON-RPC error.
- `src/plotroom/adapters/mcp/server.py` -- `_AccessMiddleware` returns 403 with the error for a bound token whose directory fails.
- `docs/running.md` -- the binding and its limit; `uv run --project`, not `--directory`, which changes the proxy's directory.

## Implementation Notes

Session id as an alternative binding is deferred: nothing reports a session id to the proxy today. Implemented directly rather than through a subagent.

## Plan Change Log

## Review Triage Log

Quick review, one subagent. All findings were real and patched except where noted:
- medium, patched: the setup example in `docs/running.md` still used `uv --directory`, which makes the proxy report the checkout. It now uses `--project`.
- medium, patched: a working directory with non-UTF-8 bytes made `quote` raise, failing every credentialed request, bound or not. The proxy now percent-encodes the raw bytes (`os.fsencode`), and the server decodes with `surrogateescape`; unit test added.
- medium, patched: `within_binding` ran blocking filesystem calls on the event loop; it now runs in a thread.
- low, patched: the header name was defined in both the proxy and the server; the server imports the proxy's.
- low, patched: the docs now say binding assumes the server and proxy share a filesystem (a local daemon) and that the proxy sends its directory with every credentialed request; the closing pointer moved back out of the new subsection.
- low, patched: unit tests for the proxy side (encoding, default directory, no bearer, 403 relay, other answers, refused notification); a duplicate assertion removed.
- low, rejected: symlink cases through the proxy. A process's `getcwd` is always physical, so the proxy cannot report a symlink; the HTTP test sends symlinked paths in the header and the unit tests cover resolution.

## Verification

**Commands:**
- `uv run pytest tests/test_tokens.py tests/test_token_binding.py tests/test_proxy.py -q` -- expected: pass
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright` -- expected: clean

## PR Review Log

- patched: the proxy read its directory once at startup; it now reads it for each request (a moved checkout is not reported at its old path).
- patched: the proxy reports its directory only to a local daemon (private socket or loopback URL), not to a remote endpoint.
- patched: the 403 refusal is serialized with ASCII escapes, so a binding with non-UTF-8 bytes still gets a 403 and its explanation (a test pins it).
- documented: a binding admits nested worktrees, and Claude Code puts lane worktrees under `.claude/worktrees/` inside the checkout. The docs say to bind a directory that contains no lane worktree.
- declined: do not re-resolve the stored binding at check time. The ticket asks for symlinks resolved on both sides, which also covers a binding written by hand and a path that moved. Replacing a directory with a symlink needs the same OS user who can already read the token file, which the docs name as the limit.
