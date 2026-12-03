---
title: 'Ask Dependabot to rebase a behind PR instead of updating its branch'
type: bugfix
ticket: 'bug-update-behind-voids-the-dependabot-exemption'
created: '2026-12-03'
status: built
baseline_revision: 'ee91e1b49fd712b9b0ff8b11d06dbd69ceb478ea'
route: oneshot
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

**Problem:** `scripts/update_behind.sh` merges `main` into every behind PR that has auto-merge on. For a Dependabot PR that merge commit is not Dependabot's, so the Merge gate's Dependabot exemption (rule 4) refuses it from then on, and Dependabot stops rebasing it. #320 needed two manual `@dependabot rebase` comments and a direct merge.

**Approach:** For a PR authored by the Dependabot app (by identity, never by branch name), comment `@dependabot rebase` instead of calling update-branch, never push to it, and post nothing while a request newer than the head commit is pending. Every other PR behaves as before.

</frozen-after-approval>

## Implementation Notes

Oneshot: about 40 lines of shell, about 200 of tests, docs. Built directly, not by a subagent. The ticket file lives on the tree PR (#345), so it is not part of this change.

- `scripts/update_behind.sh`: `gh pr list` now also reads `author`; the jq filter emits a third column, `true` only when `author.is_bot` and the login is `dependabot`, `app/dependabot` (what `gh` prints for the app) or `dependabot[bot]` (REST). `request_rebase` reads the head commit's committer date (REST) and the issue comments, then either logs "a Dependabot rebase is already requested", posts the comment, or warns. A pending request is a comment that starts with `@dependabot rebase`, from an owner, member or collaborator (Dependabot ignores anyone else, and anyone may comment on a public repository), with a stamp after the head date. An unreadable head, a head date that is not a UTC timestamp (`gh` prints `null`), or an unreadable comment list means no post and a warning, so a read failure cannot make the script spam a PR. ISO 8601 stamps compare as strings under `LC_COLLATE=C`; a comment from the same second as the head is not newer. Both jq filters were also run with the real `gh` (gojq) against real data.
- Token: GitHub's REST documentation for "Create an issue comment" says a fine-grained token needs Issues: write or Pull requests: write. The existing Contents and Pull requests read and write is enough; nothing to change. Documented in `docs/auto-merge.md` and the script header.
- Tests (`tests/test_repo_config.py`): the stand-in `gh` answers from JSON files, keeps only the fields named by `--json`, and runs the script's own `--jq` filters through `jq` (the tests skip without it), so the identity and comment filters are exercised, not stubbed. Nineteen of the twenty-five fail on the old script, and the same nineteen fail if `author` is dropped from `--json` (checked by swapping each in).
- Docs also note that the clerk's sweep (`gh pr update-branch` on stale CI) still voids rule 4 for a Dependabot PR; fixing the clerk skill (copied from `mgd43b/prompts`) is out of scope.
- Not proven here: the live run. The first Dependabot PR that falls behind after this merges is the proof (see the READY message).

## Review Triage Log

Quick review, one subagent. Verdicts:
- medium, patched: the fake `gh` ignored `--json`, so a script that never asked for `author` would pass. The fake now trims fields; verified by removing `author`.
- medium, patched: any commenter's `@dependabot rebase` counted as pending. Now owner, member or collaborator only.
- low, patched: a head date of `null` could pass the empty check. Now validated as a UTC timestamp.
- low, patched: exact-body match was stricter than "a comment"; now a prefix match, with a test for a non-command that merely contains the phrase.
- low, patched: formatter failure (already fixed), missing same-second, stale-only, non-matching, no-post-for-unreadable-head, PR 8 request and hardcoded-PR-5 test gaps; no `jq` skip.
- low, patched: stale wording in `docs/auto-merge.md` (clerk sweep, "the way the gate recognizes it"), `scripts/merge_gate.py` docstring and a `tests/test_merge_gate.py` comment.
- low, rejected: `title=` on the new per-PR warnings (the existing per-PR warnings have none) and uneven wrapping.
- low, rejected: gojq versus Oniguruma regex differences in tests; the same filters were run against real data with the real `gh`.

Kody review on the PR:
- high, patched: `\b` after `rebase` accepted `@dependabot rebase-not` as pending. The pattern now needs whitespace or the end of the body; a test covers it.
- rejected: check each commenter's repository write permission. `author_association` is a stand-in; the cost of a wrong guess is a stuck PR that shows in the queue, this repository has no read-only collaborators, and the lookup adds an API call and a token dependency. The docs say the association is a stand-in.

## Verification

**Commands:**
- `uv run pytest tests/test_repo_config.py -q` -- expected: 25 passed
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright && shellcheck scripts/update_behind.sh` -- expected: clean
