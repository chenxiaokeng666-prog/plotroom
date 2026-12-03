# Auto-merge for `main`: required checks, the Merge gate and the ruleset

How a pull request reaches `main` here: three required checks, one ruleset kept in
[`.github/rulesets/main.json`](../.github/rulesets/main.json), and GitHub's auto-merge, which merges
the pull request as soon as the checks are green and its threads are resolved.

## The required checks

| Check | From | What it answers |
|---|---|---|
| `check (python 3.14)` | `ci.yml`, job `check` | lint, format, types, tests on Python 3.14 |
| `check (python 3.15)` | `ci.yml`, job `check` | the same on Python 3.15 |
| `Merge gate` | `ci.yml`, job `merge-gate` | a Kody review exists for the pull request, or it is a Release Please or Dependabot version bump (below) |

The ruleset pins each to the GitHub Actions app (`integration_id` 15368), so a same-named status
from another app does not count. `Kody Code Review` is **not** required; the gate replaces it.
The `image`, `image-arm64` and `helm` jobs run on every pull request but are not required.
`tests/test_repo_config.py` keeps the ruleset's check names in step with `ci.yml`.

Also in the ruleset: no deleting or force-pushing `main`, a pull request for every change with
0 required approvals (the author cannot approve their own pull request), all review threads
resolved, and merge commits only.

## Why the Merge gate exists

Kody reviews a pull request's first head and posts no `Kody Code Review` check on later pushes. A
required check of that name leaves every pull request with a later push BLOCKED, and auto-merge
cannot fire. The `Merge gate` job (the last job of a pull request's CI run, so Kody has usually
posted by the time it runs) turns that one review into a check every head gets.

### The rule

`scripts/merge_gate.py` (standard library only; `GITHUB_TOKEN` with `contents`, `pull-requests`,
and `checks` read) passes when rules 1 and 2, or rule 3 or rule 4 instead of both, hold:

1. Some commit of the pull request has a `Kody Code Review` check run that is `COMPLETED` with conclusion `success` or `neutral`. A later head with no Kody run, or a skipped
   one, is fine. A failed, cancelled or unfinished Kody run does not count. A same-named run from a different
   app is rejected when GitHub shows the app (id `5822892` is Kody's; override with `KODY_APP_ID`),
   but the Actions token cannot see other apps, so in CI the check run's name decides.
   Branch protection pinned the app; this gate does not, so a repository app that posts a check
   with Kody's name could satisfy it.
2. If the final diff touches code (any file outside the ticket tree, `_bmad-output/`; a rename
   counts by both names), the pull request's diff as of at least one Kody-reviewed commit (the
   base to that commit) touches code too. Kody reviews the whole pull request as of the commit it
   ran on, so a review carried by a ticket-only commit still covers code pushed before it, but a
   review made while the pull request held only ticket files does not cover code added later.

3. **Release Please PRs.** Kody may never review them (it skips PRs the Actions app opens), so a PR with
   no Kody review still passes when it is provably the version bump: the head branch is exactly
   `release-please--branches--main--components--plotroom` in this repository, the base is `main`,
   and the whole diff is `pyproject.toml`, `uv.lock`, `.release-please-manifest.json` and
   `CHANGELOG.md`, each modified in place. In the three version files the patch must be one
   `version` line replaced (in `uv.lock` and `pyproject.toml` the one under `name = "plotroom"`), so
   a dependency edit cannot ride along; the changelog may change freely, since the release PR can
   carry hand edits there. A fork, another branch name, another or renamed file, a missing patch or
   any other line falls back to needing Kody. There is no author check, so changing the token that
   opens the release PR does not break this rule. Nothing holds other merges while a release
   publishes: the release is built from the merge commit Release Please tags, not from main's tip.
4. **Dependabot version bumps.** Kody never reviews Dependabot's pull requests, so one with no Kody
   review still passes when it is provably nothing but a version change. Every check below reads
   identity, not a branch name (a person can push to a `dependabot/` branch):
   - The pull request's author is the Dependabot app (GraphQL names it `dependabot`, REST
     `dependabot[bot]`; both are accepted), the head is in this repository and the base is `main`.
   - Every commit is Dependabot's own. A commit's author is only what the pusher typed, so the
     gate also needs the commit to have exactly one author, `dependabot[bot]`, GitHub as the
     committer (`noreply@github.com`, no user of its own) and a valid signature made by GitHub
     (`web-flow`). An unsigned push, a co-author, a commit through the contents API (its committer
     is the person) or any commit by anyone else ends the exemption.
   - The whole diff is version changes in the two kinds of manifest the repository's Dependabot
     config updates and the gate can check strictly, each file modified in place with a patch:
     the `Dockerfile`, where each change replaces one `FROM image:tag` line with the same image,
     platform and stage and a different tag that starts with a digit (or `v` and a digit); and a
     workflow file under `.github/workflows/`, where each change replaces one `uses:
     owner/repo[/path]@ref` line with the same action, indent and list dash and a different ref,
     both a version tag or both a full commit SHA, with a trailing `# vX` comment on both lines or
     on neither. An extra line, another image or action, a `RUN` or `env` edit, a digest, a
     registry port, a local action or `docker://` reference, or a rename, addition or removal
     falls back to needing Kody. Each change must be a run of removed lines directly followed by
     the same number of added lines, the i-th added line replacing the i-th removed one, so a
     grouped bump of two neighboring `uses:` lines (the `actions/checkout` and `astral-sh/setup-uv`
     steps in `ci.yml`) passes, and a run with a different number of removals and additions, or
     with a line between them, needs Kody. The patch must also be whole: GitHub cuts off the patch of a
     big diff, so a file whose patch does not hold exactly the `additions` and `deletions` GitHub
     counts for it (or has no counts) makes the gate raise and refuse, and a patch with a "No
     newline at end of file" marker (a bump that also changes the final newline) needs Kody.
   - Left out on purpose: `uv.lock` and `pyproject.toml`. The uv ecosystem is disabled in
     `.github/dependabot.yml`, and a lock or specifier change cannot be proved version-only from a
     patch. Digest-pinned images and anything that is not a version are left out too.

   A commit by anyone else ends rule 4, including the Update branch button's merge of `main`: to
   bring a Dependabot pull request up to date, comment `@dependabot rebase` so Dependabot makes the
   new commit itself. `update-behind.yml` does exactly that for a Dependabot pull request that has
   auto-merge on (see "Up-to-date branches"), and never updates its branch. The judge is `main`'s
   copy of the script, so a Dependabot pull request that was blocked before this rule landed needs its
   `Merge gate` job re-run to be judged again.

It reads the pull request's live state with one GraphQL query (the author, the commits, their authorship and signatures, and their Kody runs), the
file lists and the compare endpoint, and **fails closed**: an API error, a list longer than one
page, a comparison that reached GitHub's 300-file limit with no code in it, or an unexpected answer
refuses the pull request, as does a run started for an older head than the pull request now has, or a head or base that moved while the evidence was read. It prints one `::error title=Merge gate::` line per refusal, or `ok`; a pull request passed by rule 4 prints `ok (accepted as a Dependabot version bump)`.

The judge is the default branch's copy of the script; the pull request's own tree is never run.
Only until the script first exists on `main` (the pull request that adds it) does the pull request's
own copy judge.

### Re-running

The job runs with CI, which is usually before Kody finishes, so it can fail on a fresh pull
request and must be re-run. `merge-gate-rerun.yml` runs `scripts/merge_gate_rerun.py` from the
default branch when Kody's check completes with success or neutral, a pull request is opened,
edited or marked ready, a review is submitted, edited or dismissed, or a CI run completes (a pull
request's failed run, or `main`'s). It re-runs only the `Merge gate` job of the pull request's
latest completed CI run, and only when the rule would now pass, so it cannot loop. A CI run that is
still going is left alone, since its gate job reads the live state when it gets there. The
workflow does not use `pull_request_target`.

A fresh pull request therefore shows `Merge gate` red until Kody's check lands, then green. The
clerk's gate (`safemerge.sh`) refuses while a check is failing, so it waits.

## Up-to-date branches (`strict`)

The ruleset sets `strict_required_status_checks_policy: true`: a pull request must be up to date
with `main` before it merges. Reason: this repository has several sessions merging at once and
the rule is that `main` stays green, so each merge's CI must have run on code that contains the
`main` it merges into. Without it auto-merge could land a pull request whose CI ran against a stale
`main`. The cost is that a pull request that falls behind must be updated and re-tested.

`update-behind.yml` pays that cost: after every push to `main`, and when auto-merge is turned on,
`scripts/update_behind.sh` merges `main` into each open pull request that has auto-merge on and is
behind (never a force-push), through GitHub's update-branch call. A later head has no new Kody
review, which is exactly the case the Merge gate accepts. It needs the repository secret
`UPDATE_BEHIND_TOKEN` (a fine-grained personal access token for this repository with Contents and
Pull requests read and write, or a GitHub App token): a push made with `GITHUB_TOKEN` starts no
workflow. Until the secret exists the job updates nothing and passes with a warning that names it,
and the clerk's sweep keeps updating stale branches with `gh pr update-branch` (which, for a
Dependabot pull request, ends rule 4 the way the Update branch button does: comment
`@dependabot rebase` there too). The script that runs is always `main`'s.

A pull request authored by the Dependabot app is the exception: a merge of `main` is a commit that
is not Dependabot's, which ends rule 4 of the Merge gate for good (and Dependabot stops rebasing a
pull request once someone else has pushed to it). So for such a pull request the script comments
`@dependabot rebase` and never pushes to it; Dependabot rebases it onto `main` itself, and the new
head passes rule 4 again. The app is recognized by identity (an `is_bot` author whose login is
`dependabot`, `app/dependabot` or `dependabot[bot]`: the same app the gate checks), never by a
`dependabot/` branch name: a person's pull request on such a branch is updated like any other. A
`@dependabot rebase` comment from an owner, member or collaborator (a stand-in for write access: GitHub's association does not say which collaborators can write, and this repository has none who cannot)
that is newer than the head commit is a pending request, so a run of pushes to `main` posts it
once; the log then says a rebase is already requested. If Dependabot cannot rebase
(it declines after someone else pushed, or the pull request has a conflict it cannot resolve) the
request stays pending and the pull request needs a person. A pull request the script cannot read or
comment on gets a `::warning::` and the run goes on.

The comment is an issue comment, which a fine-grained personal access token may post with Pull
requests: write or Issues: write (GitHub's REST documentation for "Create an issue comment" lists
either). The Contents and Pull requests permissions above are therefore enough: the token needs no
new permission for this. To drop the rule instead, set `strict_required_status_checks_policy` to
`false` in the file and delete the workflow.

## Applying or updating the ruleset (the owner's step)

The file is a record of the intended ruleset; nothing applies it automatically. It leaves
`bypass_actors` empty because this repository is public: add your own entry (for example
`{"actor_id": <your user id>, "actor_type": "User", "bypass_mode": "always"}`) to a local copy before
applying, or accept that nobody can bypass. Applying the file **replaces** the live ruleset's
bypass list.

A ruleset named `main: CI checks and resolved threads` already exists, set to disabled, with the same
rules except `strict` off. In order:

1. Confirm on a live pull request that the gate works: push after Kody's review and check that
   `Merge gate` is green on the new head.
2. Update the existing ruleset from the file (the file's `enforcement` is `active`, so this also
   turns it on):

   ```bash
   gh api -X PUT repos/mgd43b/plotroom/rulesets/28446643 --input .github/rulesets/main.json
   ```

   For a first-time apply use `-X POST repos/mgd43b/plotroom/rulesets` instead, and list the rulesets
   with `gh api repos/mgd43b/plotroom/rulesets`.
3. Remove the classic branch protection, which still requires `Kody Code Review`, only after the
   ruleset is active so `main` is never unprotected:

   ```bash
   gh api -X DELETE repos/mgd43b/plotroom/branches/main/protection
   ```

4. Add the `UPDATE_BEHIND_TOKEN` secret (above).

"Allow auto-merge" must be on in the repository settings (it is). Each lane then turns on auto-merge
on its pull request as its last step, and GitHub merges it once the three checks are green and
every thread is resolved.
