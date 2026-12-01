---
title: "Name the GitHub credential by a secret-manager reference"
type: feature
ticket: '23'
created: '2026-11-30'
status: built
baseline_revision: '933752d97e9ff6b22804891809de936843b9c74b'
route: full
route_source: auto
risk: medium
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent">

## Intent

**Problem:** Running `serve` under a password-manager wrapper needs an approval on every start, and the token has to live in the environment or a file.

**Approach:** `token_ref` in a project's `github` table names the token by a secret-manager reference; the daemon resolves it through a resolver port (1Password's `op read` first), keeps it in memory and resolves again only after GitHub rejects it.

## Boundaries & Constraints

**Always:** Resolve once per process and share it between pollers; never write, log or return the token; a failure names a cause and leaves GitHub unavailable.

**Never:** Add a runtime dependency, combine `token_ref` with `token_file` or `app`, or touch a real secret manager in tests.

</frozen-after-approval>

## Code Map

- `src/plotroom/ports/secrets.py` -- the `SecretResolver` port, `reference_scheme`; `src/plotroom/adapters/onepassword.py` -- `OnePasswordResolver`
- `src/plotroom/adapters/github/ref_credential.py` -- `ReferencedGitHubCredential` (one resolution, 401 re-resolve, failure cooldown)
- `src/plotroom/app/config.py` -- `token_ref` parsing and conflicts; `src/plotroom/app/serve.py` -- picks the credential; `Daemon(secret_resolvers=...)` for fixtures
- `docs/secret-manager-reference.md` -- setup and behavior
- `tests/test_github_token_ref.py`

## Tasks & Acceptance

**Execution:**
- [x] Resolver, credential, config, serve wiring, documentation
- [x] Tests with a fixture resolver and a stub `op` command

**Acceptance Criteria:**
- Given a project with a reference and a fixture resolver, when the daemon polls, then GitHub receives the resolved token, the resolver is called once, and the token is in no ledger file, log or event.
- Given a failed resolution, then GitHub is unavailable with a reason and nothing was sent to GitHub.
- Given a person with 1Password (hitl), when `serve` starts, then one approval prompt appears and the project polls.

## Implementation Notes

"Unready" is the project's existing GitHub-unavailable state: `snapshot` shows `github.available: false` with the reason, and the merge gate refuses. `/ready` is unchanged. The 1Password path is verified only with a stub `op`; a person confirms the real approval flow (post-merge list).

## Verification

**Commands:**
- `uv run pytest -q tests/test_github_token_ref.py tests/test_config.py tests/test_github.py` -- expected: pass

## Review Triage Log

One quick lens over the combined diff (five tickets), then triage by the coordinator's lane.

- medium, patched: a token GitHub kept rejecting was resolved on every 401, prompting again each poll. `reject` now starts the same 30-second cooldown and takes no lock; `test_a_token_github_keeps_rejecting_is_not_resolved_on_every_poll`.
- medium, patched: a cancelled resolution left the `op` child running. It is killed on any exit; `test_a_cancelled_resolution_leaves_no_child_process`.
- low, patched: a test used a 0.5 s deadline around a real interpreter start; the exit-code case now waits up to 30 s.
