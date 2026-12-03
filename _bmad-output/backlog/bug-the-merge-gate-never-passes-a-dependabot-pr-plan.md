---
title: 'Let a Dependabot version bump pass the Merge gate'
type: bugfix
ticket: 'bug-the-merge-gate-never-passes-a-dependabot-pr'
created: '2026-12-02'
status: built
baseline_revision: 'fd11b1953e3d7d175f39500a02313592f2463108'
route: full
route_source: auto
risk: medium
review: quick
review_source: auto
lenses_ran: []
review_loop_iteration: 0
context: ['AGENTS.md']
---

<frozen-after-approval reason="human-owned intent — do not modify unless human renegotiates">

## Intent

**Problem:** `scripts/merge_gate.py` passes a PR only with a Kody review or when it is Release Please's version bump. Kody never reviews Dependabot PRs, so none can merge (#320 has been blocked since 2026-12-02 with every other check green).

**Approach:** Add a second exemption from the Kody rule, as narrow and checkable as the Release Please one: Dependabot-authored (by app identity, not branch name), same-repository head, base `main`, every commit authored by Dependabot, and a final diff of only version changes in the manifests the repository's Dependabot config can update and the gate can check strictly.

## Boundaries & Constraints

**Always:** fail closed (a failed or truncated read raises `GateError`; any doubt refuses and falls back to needing Kody); standard library only; the pure rule takes plain data; American English; public repository, so no private names or hosts.

**Never:** trust a `dependabot/` branch name; exempt `uv.lock` or `pyproject.toml` (the uv ecosystem is disabled here, and a lock or specifier change is hard to prove version-only from a patch, so leave them out and say so); edit the ticket file; touch `src/plotroom/core/job_failure.py`, `main_red.py`, `snapshot.py` or `adapters/github/job_logs.py`; change the Release Please or Kody rules.

## I/O & Edge-Case Matrix

| Scenario | Input / State | Expected Output / Behavior | Error Handling |
|----------|--------------|---------------------------|----------------|
| #320 shape | author Bot `dependabot`, head in repo, base `main`, one signed commit by `dependabot[bot]`, `Dockerfile` `FROM python:3.14-slim-trixie` to `3.15-slim-trixie` | passes, output notes it was accepted as a Dependabot version bump | none |
| Actions bump | same, `.github/workflows/*.yml` one `uses:` ref changed (tag or 40-hex SHA with `# vX` comment) | passes | none |
| Not the app | human author on a `dependabot/` branch | refuses (Kody message) | none |
| Fork or wrong base | `isCrossRepository` true, or base not `main` | refuses | none |
| Foreign commit | any commit not authored by Dependabot, with a co-author, unsigned, or committed by a person | refuses | none |
| Non-version change | extra line, other image or action, different `FROM` shape, `RUN`/`env` edit, a `uses:` of a local action | refuses | none |
| Other file | `pyproject.toml`, `uv.lock`, `src/**`, renamed/added/removed file, missing patch, no files | refuses | none |
| Unreadable | file list errors, is not a list, longer than the cap, PR moved during the read | raises `GateError` | fail closed |
| Kody reviewed | a Dependabot PR that has a qualifying Kody run | normal Kody path, unchanged | none |

</frozen-after-approval>

## Code Map

- `scripts/merge_gate.py` -- the gate. `QUERY` (GraphQL) lacks the PR author and commit authorship; `read_commits` returns `(base, head, commits, reviewed, seen, facts)` and `facts` holds head/base ref and `cross_repository`; `release_please_only` + `version_only` + `changed_lines` are the model to copy (file-list paging, `FILES_MAX`, `MAX_PAGES`, `check_snapshot`); `evaluate` calls `release_please_only` only when nothing is reviewed; `main` prints `ok` or the refusal lines.
- `tests/test_merge_gate.py` -- helpers `payload`, `commit`, `suite`, `Fake`, `judge`, `release_fake`, `stub_client`; refusals assert one reason containing `wait for Kody`. `payload` omits the new GraphQL fields: old fixtures must keep passing (missing author or commit data means not exempt, never an exception).
- `docs/auto-merge.md` -- "The rule" section, items 1-3; add item 4 and the output sentence.
- `.github/dependabot.yml` -- ecosystems: `uv` (limit 0, disabled), `github-actions`, `docker`. `.github/workflows/update-behind.yml` / `scripts/update_behind.sh` merge `main` into PRs that have auto-merge on: that adds a commit by someone else and ends the exemption, so docs say to use `@dependabot rebase`.
- Real data, PR #320 (verified live 2026-12-03): GraphQL `author { __typename login }` is `Bot`, `dependabot` (REST says `dependabot[bot]`; accept both); commit `authors.nodes[0].user.login` is `dependabot[bot]` (`totalCount` 1), `committer` is `{email: noreply@github.com, user: null}`, `signature` is `{isValid: true, wasSignedByGitHub: true, signer: {login: web-flow}}`; REST file `Dockerfile`, `status: modified`, patch `@@ -1,4 +1,4 @@\n-FROM python:3.14-slim-trixie\n+FROM python:3.15-slim-trixie\n ENV ...`.

## Tasks & Acceptance

**Execution:**
- [ ] `scripts/merge_gate.py` -- extend `QUERY`: `author { __typename login }` on the PR; per commit `authors(first: 5) { totalCount nodes { name email user { login } } }`, `committer { email user { login } }`, `signature { isValid wasSignedByGitHub signer { login } }`. Collect author and per-commit facts into `facts` (keep `read_commits`' 6-tuple) -- the data the pure rule needs.
- [ ] `scripts/merge_gate.py` -- add `dependabot_authored(facts)`: base `main`, `cross_repository is False`, author `__typename == "Bot"` and login in `{"dependabot", "dependabot[bot]"}`, at least one commit, and every commit: exactly one author (`totalCount == 1`) whose `user.login == "dependabot[bot]"`, committer email `noreply@github.com` with `user` null, signature valid, signed by GitHub, signer `web-flow`. Any missing or odd field is False.
- [ ] `scripts/merge_gate.py` -- add strict patch checks: `paired_changes(patch)` (even, alternating `-`/`+`, each `+` directly after its `-`, at least one pair); `docker_version_only(patch)` (each pair is a `FROM [--platform=x ]image:tag[ AS stage]` line with identical platform, image and stage and a different tag starting `v?\d`; no digest, no registry port); `action_version_only(patch)` (each pair a `uses: owner/repo[/path]@ref` step line with identical indent, `- ` prefix, action and path, a different ref that is a tag `v?\d+(.\d+)*` or a 40-hex SHA of the same kind, and an optional `# vX` comment present on both or neither).
- [ ] `scripts/merge_gate.py` -- add `dependabot_version_bump(rest, owner, name, number, facts)`: False unless `dependabot_authored`; reads the PR files like `release_please_only` (paging, `FILES_MAX`, raises on an unreadable or non-list answer or too many pages); every file `status == "modified"`, no `previous_filename`, a string patch, path `Dockerfile` (docker check) or `.github/workflows/<name>.yml|.yaml` (actions check); no duplicate path; at least one file; anything else False.
- [ ] `scripts/merge_gate.py` -- `evaluate`: when nothing is reviewed and the Release Please rule is False, try `dependabot_version_bump`; on True run `check_snapshot` and pass. Add an optional `accepted: list[str] | None = None` parameter that receives `"accepted as a Dependabot version bump"`; `main` prints `ok (accepted as a Dependabot version bump)` then. Plain `ok` stays for every other pass. Update the module docstring with the rule and its limits.
- [ ] `tests/test_merge_gate.py` -- tests driving `evaluate`/`judge` with plain data per the matrix: #320's real shape passes and sets the note (this one fails on the old code); actions bump with a tag and with a SHA and comment; refusals for non-app author on a `dependabot/` branch, fork head, base not `main`, an extra commit by another author, a co-author, an unsigned commit, a human committer, a non-version change in `Dockerfile` (extra line, other image, changed stage, tag to `latest`, a `RUN` edit) and in a workflow (other action, extra line, `run:` edit); other files (`pyproject.toml`, `uv.lock`, `src/x.py`) ; rename/add/missing patch/empty list; unreadable list, non-list answer and a PR that moved raise; a Kody-reviewed Dependabot PR takes the normal path; `main` prints the note. Add `dependabot_fake(...)` beside `release_fake`.
- [ ] `docs/auto-merge.md` -- add rule 4 (what is accepted, the identity checks, the two manifest kinds, what is left out and why: `uv.lock`, `pyproject.toml`, digest-pinned images, anything not a version; that a commit by anyone else, including the `update-behind` merge or the Update branch button, ends it, so use `@dependabot rebase`; that the gate judges with main's copy, so a PR blocked before this lands needs its gate re-run); update the "Merge gate" table row and the output sentence.

**Acceptance Criteria:**
- Given #320's real shape and no Kody run, when the gate judges it, then it passes and its output says it was accepted as a Dependabot version bump.
- Given a `dependabot/` branch not opened by the app, a fork head, a foreign commit, or a non-version or non-manifest change, when judged with no Kody run, then it refuses with the usual Kody message, and an unreadable list raises.
- Given the suite, when it runs, then the #320 test fails on the old script and every refusal case is covered.
- Given the docs and docstring, when read, then both describe the exemption and its limits.

## Implementation Notes

Built by a subagent from this plan; the diff was read and judged against the plan by the session. One change after review: `paired_changes` takes a run of n removals followed by n additions (paired in order), not only alternating lines, because the `actions-compatible` group bumps neighboring `uses:` lines (`actions/checkout` and `astral-sh/setup-uv` sit side by side in `ci.yml`) and the strict alternation would have refused them. Unpaired or mismatched runs still refuse. Verified: gate tests three runs of 179 passed, the full suite 2397 passed, ruff and pyright clean, and `scripts/merge_gate.py --pr 320` with a user token prints `ok (accepted as a Dependabot version bump)`. Not proven: that the Actions `GITHUB_TOKEN` can read the PR author, committer and signature fields; the re-run of #320's gate after merge is the live proof.

## Plan Change Log

## Review Triage Log

## Design Notes

Why signature and committer, not just the author: a commit's author is whatever the pusher says. A person can set author `dependabot[bot]` by plain push (unsigned) or through the contents API (committer is then the person, not null). Dependabot's own commits are created by GitHub: committer `GitHub <noreply@github.com>`, signed by `web-flow`. Requiring all of it is what "authored by Dependabot" can honestly mean. Required fields are read from GraphQL with the Actions token; verified against #320 with a user token, so the post-merge re-run of #320's gate is the live proof.

Pass output stays `ok` for every path but this one; the note is `ok (accepted as a Dependabot version bump)`.

## Verification

**Commands:**
- `uv run pytest tests/test_merge_gate.py -q` -- expected: all pass, three runs in a row
- `uv run ruff check src tests && uv run ruff format --check src tests && uv run pyright` -- expected: clean
- `uv run python scripts/merge_gate.py --pr 320` (needs `GITHUB_TOKEN`, `GITHUB_REPOSITORY=mgd43b/plotroom`) -- expected: prints `ok (accepted as a Dependabot version bump)` against #320 as it is today
