# Features and configuration

How to configure GitHub reads, the merge gate, lane briefs, post-merge checklists, operator goals and search. Back to the [README](../README.md).

## Local GitHub reads

The daemon polls one GitHub repository per configured project. Use the existing
`PLOTROOM_<PROJECT>_GITHUB_TOKEN` environment variable (the project ID in capitals, with
hyphens as underscores, so `myapp` reads `PLOTROOM_MYAPP_GITHUB_TOKEN`) or configure `token_file`
in the GitHub table. The token needs read access to Actions, Checks, Commit statuses, Contents,
Deployments, Issues, and Pull requests. A private repository needs a classic personal access
token (the `repo` scope) or a GitHub App, because a fine-grained token cannot read a private repository's check
runs and `merge_gate` then refuses with `checks_unreadable`. A token without commit status read
access leaves the gate refusing with `commit_statuses_unreadable`.
`image_jobs` matches workflow job names exactly.

```toml
[projects.example.github]
repository = "owner/repository"
poll_seconds = 60
image_jobs = ["build image"]
```

The first poll of a busy repository reads every pull request page, 100 per request, and commits
each page as it arrives. It lasts as long as that many GitHub requests. While it runs,
`snapshot().github.backfill` shows `pages_done`, `pages_total` (null when GitHub sends no last page)
and `pulls_seen`; it disappears when the walk ends. The first walk of an empty ledger raises its
next items together at the end, so a client waiting with `wait` wakes a bounded number of times
(about once for each role that received items), not once per item.
`snapshot().github.as_of_is` says that `as_of` is the time of the last pull request list poll;
a later full reconciliation advances it when it passes the point an incremental poll would have
read, before the walk finishes.

The first poll after every daemon start is the same full pass, because an incremental poll never
reads a pull request nobody touched, and after downtime those rows are older than the merge gate
accepts. Once it finishes, the open pull requests' rows are fresh; the checks and review threads
of up to 17 of them are then refreshed on each details pass, oldest first. Later polls read only
recent changes, with a full pass again every 60th poll.

Merge records (the merge commit and who merged) for pull requests merged before the daemon saw
them arrive in the background, after each poll: up to 10 reads per poll, within an eighth of the
gate's freshness window (twice `poll_seconds`). Pull requests missing a merge commit go first,
then ones not yet tried, newest first, then retries. At the default 60-second poll that is at
most 600 reads an hour, and a history of 760 merged pull requests finishes in about 76 polls
when every read succeeds. A pull request that cannot be read after 5 attempts is skipped until it changes.

When GitHub refuses a read for the credential (HTTP 401 or 403 that is not a rate limit, such as
check runs a fine-grained token cannot read), the daemon logs the resource, endpoint and status
once, `snapshot().github.unreadable` lists the resource with its status (refusals only, for about
fifteen minutes after the last refused read), and `merge_gate` says the credential cannot read it.
A read that fails some other way is covered under
[a read that keeps failing](running.md#when-a-github-read-keeps-failing).
A compare that cannot be read for the overlap check records why (the default branch's side reached
GitHub's 300-file compare limit, the PR changes more than the 3,000 files its pull request file list
shows, the PR was not ahead, or head or main moved during the read); the cause appears in the log and
in `merge_gate`'s `overlap_unreadable` reason, not in `snapshot()`. A PR that itself changes 300 or
more files is compared through that file list (two requests per 100 files, since each page after
the first is checked against the one before it), and counts only when it
matches the compare: the same head, the same number of commits, and every path the compare listed. How failed checks
become flake candidates, and what `ignore_checks` does to them, is under
[flake candidates](#flake-candidates-and-ci-policy-jobs).

### GitHub App credentials

For a project using an installed GitHub App, add its public client ID and
installation ID and point to its mounted private-key file. For example:

```toml
[projects.example.github]
repository = "owner/repository"

[projects.example.github.app]
client_id = "Iv1.example"
installation_id = 123456
private_key_file = "secrets/github-app.pem"
```

The path is relative to the config file. App mode uses the mounted key and
keeps installation tokens in memory until refresh. App authentication uses
the GitHub HTTPS API. Projects without this
table use the PAT configuration above. The App needs the repository selected
in its installation and read access to Actions, Checks, Commit statuses, Contents,
Deployments, Issues, and Pull requests. An installation created before Commit statuses read was
requested must be granted it by the App owner before token requests succeed. Plotroom requests those permissions for the configured
repository only. Keep private-key bytes out of TOML and the project data directory.

To mirror work items, select one source in the project table. A local BMad tree
uses `ticket_tree`. A tree pinned to the repository's default branch uses
`github_ticket_tree`, with a repository-relative path. Both take a trusted
`bmad_installation` outside the mirrored tree.

For GitHub Issues, set `bmad_installation` in the project table and add:

```toml
[projects.example.github_issues]
store_config = "path/to/project/_bmad/custom/ticketing-store-config.toml"
# milestone = 1
```

The Issues source layers that file over the trusted installation's BMad GitHub
starter. Without a milestone filter it includes open milestones and standalone
tickets. The daemon preserves the last mirror when a source refresh fails.

### Wake polling from GitHub webhooks

Polling is how Plotroom learns GitHub facts, with or without webhooks. A project that has a
webhook signing secret also accepts GitHub's signed deliveries at `POST /webhooks/github`, and a
delivery wakes that project's poller between intervals. The delivery only says what to read: the
poller reads it from the GitHub API, through the same reads and the same writer as a scheduled
cycle, so a projection never holds anything a delivery's body claimed. Without a secret the path
answers 404 and polling runs as before.

Give each project one signing secret source:

- the `PLOTROOM_<PROJECT>_GITHUB_WEBHOOK_SECRET` environment variable, named as the token is, so
  `myapp` reads `PLOTROOM_MYAPP_GITHUB_WEBHOOK_SECRET`;
- `webhook_secret_file`, a mounted file, relative to the config file; or
- `webhook_secret_ref`, a [secret-manager reference](secret-manager-reference.md).

```toml
[projects.myapp.github]
repository = "owner/repository"
poll_seconds = 300
webhook_secret_file = "secrets/github-webhook-secret"
# or: webhook_secret_ref = "op://Vault/Plotroom webhook/credential"
```

The daemon refuses to start when a project has two sources, or when two project IDs give the same
environment variable name and it is set. The secret is read in the background, never while a
delivery waits. Until it resolves (an unreadable file or reference, or an empty value), that
project's deliveries get 401 and the read is retried, after 30 seconds and then up to every 5
minutes; interval polling goes on. Once resolved, the secret is kept for the life of the process,
so restart the daemon after you rotate it. Several projects may share one secret, as one GitHub App
webhook would, or each have its own. A delivery goes only to the projects whose secret verified
its signature and whose `repository` matches its `repository.full_name`, ignoring case.

**Set up a repository webhook** in the repository's Settings, under Webhooks. Set the payload URL
to your public address followed by `/webhooks/github`, the content type to `application/json`, and
the secret to the project's secret. Keep SSL verification on. Choose "Let me select individual
events" and pick the events below. A form-encoded delivery is not JSON and gets 400.

**For a GitHub App**, turn on its webhook in the App's settings, with the same URL and secret, and
subscribe to the events under "Permissions & events". The read permissions listed under
[GitHub App credentials](#github-app-credentials) are the ones these events need. Several projects
on one App installation can share its webhook and secret.

| Event | What the poller reads |
| --- | --- |
| `pull_request` | That pull request by number, then its checks and detail reads (the list cursor stays) |
| `pull_request_review`, `pull_request_review_comment`, `pull_request_review_thread` | That pull request's review threads |
| `check_run`, `check_suite`, `status` | The head's checks, with its commit statuses where the gate reads them |
| `workflow_run` | The default branch's runs and CI when the run is on it, and the head's checks |
| `push` | The default branch's head, runs, CI and checks; a tag or other branch is ignored |
| `issues`, `issue_comment` | The issue step: issues, comments, ask histories and the issue tree |
| `label` | The whole repository's cycle |
| `deployment`, `deployment_status` | That deployment, read from GitHub, and its statuses |

A comment on a pull request's conversation, and a delivery whose target cannot be told (a missing
number or SHA, or a head no pull request or the default branch has), run the whole repository's
cycle. The `ping` GitHub sends when a webhook is created gets 200. Other verified events get 202
and start nothing.

The answers are empty. 202 means verified, and is the same whether the delivery was scheduled,
absorbed by work already waiting, a duplicate, or for a repository no project here watches. 401
means the signature header is missing, malformed or repeated (the body is not read), or matches no
secret. 413 means the body is over 2 MiB. 400 means a supported event's body is not a JSON object.
404 means no project has a secret, and 405 a method other than POST.

Woken polls are bounded per project. Deliveries for the same target within one second of the first
make one poll. A project starts at most 6 woken polls and spends at most 30 GitHub requests on them
in any minute, keeps at most 64 targets waiting, and remembers up to 4,096 delivery IDs for 24
hours, so a redelivery does not poll again. Every woken request stays above the
[rate floor](running.md#keep-githubs-rate-limit-for-your-other-tools) and honors a cooldown; the
reserve that keeps a merge verdict fresh is the scheduled poll's alone. The scheduled poll keeps its
own deadline: a woken poll stops at its next request once the interval is up, and what it was
reading is left for that poll. Woken polls start after the process's first full pass. Hints are
kept in memory only, so after a restart, or when a hint is dropped, the next interval covers it.

Each delivery logs one line with the event (or `other` for one Plotroom does not handle), the
delivery ID when it is a UUID, the outcome, and running counts of deliveries received, signatures
verified, requests rejected, woken polls started, and hints absorbed by work already waiting. The
body, signature and secret are never logged. `snapshot().github.last_webhook_poll_at` is when this
process last started a woken poll; it is absent until the first. `/readyz` does not change. How to
expose the path is under [receive GitHub webhooks](running.md#receive-github-webhooks).

## Local merge readiness

The orchestrator and clerk can call `merge_gate(pr)` for an advisory verdict
with the checked PR head, the evidence watermark, and the first reason for a
refusal. The watermark, `as_of`, is the oldest of the verdict's inputs and not the age of all of
them: `as_of_input` names that input and `inputs` gives each one's own time
([how old a verdict's evidence is](tools.md)). Configure the gate in the project's GitHub table.

```toml
[projects.example.github]
repository = "owner/repository"
min_checks = 2
ignore_checks = ["Optional review"]
ci_workflow = "ci.yml"
fix_label = "main-fix"
skip_label = "skip-merge"
merge_method = "merge"
controller_merges = false
authorized_label_logins = ["maintainer"]
# required_checks = ["test", "Merge gate"]
# wait_for_main_tip = true
# main_tip_grace_seconds = 90
```

Evidence that no poll has read yet for the PR's current head, or for the default branch's current
tip, is a wait, not a failure, and has a code of its own:

- `checks_not_read`: the head's checks have not been read yet, as right after a push, until the
  details pass reaches the PR.
- `overlap_not_compared`: the PR has not been compared with the default branch's tip yet: the stored
  comparison is for an earlier head or tip, the PR changed after it was read, it is older than the
  evidence window, or the two reads of the default branch name different tips.

Neither opens a `merge_refusal` item, and an open item keeps its reason through them.
`checks_unreadable` and `overlap_unreadable` mean a read failed, was refused, or cannot reach a
verdict, and each names why: a refusal names the credential and the HTTP status, and a read that has
failed on two or more polls names when it began failing.

`min_checks` has no default. An ignored check still holds the gate while
pending. Rule 1 reads both Check Runs and legacy Commit Status contexts for the
exact PR head. Private repository status reads require Commit Status read
access. GitHub allows public status reads without that permission. The gate
holds when the status list is unavailable, incomplete, or stale.
`ci_workflow` selects a workflow filename or numeric ID. The optional
fix label waives a red main verdict when a configured GitHub user applied it.
An authorized user can apply `allow-overlap` after Plotroom has observed the
current PR head. The waiver applies to that head occurrence. Controller branch
updates are available through an injected test fixture.

Main is judged from the completed runs of `ci_workflow` on the default branch, newest first. A
successful run makes it green. A run that failed to start, or that has a failed job which is not
a proven flake, makes it red. A skipped run says nothing. A canceled run counts only while its
commit is the branch's tip; a canceled run of an older commit is ignored, since concurrency
cancels those routinely.

- A canceled run of the tip with a failed job that is not a proven flake makes main red, as a
  failed run does, even when other jobs were cut off unfinished. Its failed jobs' logs are kept.
- A canceled run of the tip with no such job proves nothing. Unless another run of the tip
  succeeded, or failed with only proven flakes, main is not green on the strength of an older
  commit: `merge_gate` refuses with `main_no_verdict` ("the tip has no completed CI verdict"),
  which the fix label does not waive, and a `main_unverified` item asks for the run to be rerun.
  An open `main_red` item stays open.
- If an older commit's verdict is red, main stays red, so the fix label still works. The reason
  also names the unverified tip, and both items are open.

A tip with no completed run yet leaves the older verdict in place, so the failed jobs of a
canceled run stop counting once a newer commit is the tip.

By default an older commit's success reads green while the tip's run is queued or running.
With `wait_for_main_tip = true`, `merge_gate` refuses with `main_tip_unfinished` and names the
unfinished first attempt or rerun of `ci_workflow`. Plotroom uses the tip's commit to look up
its runs, adding one request per poll.

In a trial on a private consumer repository, main CI was dispatched after each merge. Across
77 main commits, the time from merge to run creation had a median of 36 seconds, a p90 of
63 seconds, and a maximum of 262 seconds. For 3 of 77 commits, dispatch took more than
90 seconds. From the time Plotroom first observes a new tip, it allows
`main_tip_grace_seconds` for dispatch (a positive integer that defaults to 90). During
that grace period, an otherwise mergeable PR gets
`main_tip_unfinished` if the configured workflow has no run for the tip. If a read after the
grace period still finds no run, the gate falls back to the completed-run verdict.

Main CI evidence uses the gate's polling-based evidence window described below. With
`poll_seconds = 300`, the window starts at 600 seconds and the default dispatch grace
remains 90 seconds. An unpinned call refuses an expired main CI read, and the controller
clears `merge_ready` when it evaluates that evidence. A call pinned to the PR head or
main SHA can recover from this age refusal by confirming the evidence live with GitHub.

The gate applies this wait after the other rules and opens no `merge_refusal` item for it.
The `main_red` and `main_unverified` items continue to judge completed runs. The fix label
still waives a red verdict and the wait for a run that is already in progress.

An authorized human can apply `keywords-ok` to waive closing keywords in the
PR body or commit messages. Draft PRs and PRs with the configured skip label
stay out of the live queue. Each lane can set a case-sensitive `branch_pattern`
with `lane_start`. The exact lane branch is the default. `lane_ready` on a pull request whose branch
matches the pattern binds the lane to that branch and releases the pattern. Before reporting
ready, the orchestrator can change the branch with `lane_branch`
([running](running.md#share-one-worker-token-between-lane-sessions)).

The live controller logs verdict changes and creates a `merge_ready` item
for the clerk, or for the orchestrator when the project has no clerk token.
The item includes SHA pins for a fresh `merge_gate` call and the full command
using the configured merge method. GitHub enforces the PR head pin on the
printed command. Controller-run merges default to off and require an injected
loopback test fixture, where both refs are checked at dispatch. With a live
repository, use the verdict and pinned command for a human or clerk to act on.

Each polling pass refreshes details for up to 17 complete open PRs and up to
two terminal PRs awaiting enrichment, and reads the checks of up to 16 merged PRs held
for an open JUnit read and of up to four heads that no PR reads again but that still have
open JUnit reads (see below). The gate refuses while the known open
population exceeds 17, and all four groups continue rotating by their last
attempt. The poller counts a cycle's own work against the polling interval: after the
pull request list poll and the details pass it waits what is left of the interval, and never
less than a quarter of it. Each required observation is refreshed once per cycle, so its age
just before the refresh is the cycle's period, the longer of `poll_seconds` and the cycle plus
that quarter.

**Large repositories.** The gate accepts evidence for twice `poll_seconds` (120 seconds at the
default 60). On a repository whose cycle takes longer than that, such as one with dozens of checks
per pull request, no `poll_seconds` setting is needed: the poller records its measured period,
and the gate accepts evidence for twice the longest of the last five periods (a cycle of 280
seconds gives about ten minutes). The window never shrinks below twice `poll_seconds`, and it
stops growing at 15 minutes (the cap limits only this automatic widening: a longer window that
`poll_seconds` itself gives, twice 600 seconds for example, is kept). Evidence older than the window still refuses, so a stopped poller
makes `merge_gate` answer `pr_stale` or `checks_stale` within that window. A period that does not
fit even the 15-minute window leaves `merge_gate` refusing until cycles are shorter. Until the
first cycle after a start has finished there is no measured period, so the gate goes by how long
that cycle has run, which is at least as long as its period, and holds the same 15-minute cap: a
poller that stops mid-cycle still turns stale. A cycle much longer than its predecessors (the
full pull request walk every 60th poll) and a rate-limit cooldown can still age evidence past
the window once; a cooldown is never counted as a cycle's period. A forward clock step or a paused process counts as a slow cycle, so the window can sit at its cap for the next five cycles. A pull request row that no recent change touched is refreshed
only by the full walk, so its window is the longer of 62 periods and the time the poller has seen
between full walks, so a return to fast cycles does not strand it.

A cycle longer than the configured window is logged as a warning at most once every 10 minutes,
with how many cycles overran and the longest. The warning says whether the window stretched to
fit or the cycle is too slow even for the 15-minute cap.

When configured, optional Kodus review reads also have their own time budget.
GitHub rate limits stop the pass and suppress reads during cooldown, and a configurable floor
(see [Keep GitHub's rate limit for your other tools](running.md#keep-githubs-rate-limit-for-your-other-tools))
holds polling before the limit runs out. Completed
attempts retain their place in the rotation. A repeatedly interrupted pass can
delay either group's remaining work, including terminal enrichment.

Projects can require completed Kodus review before a MERGE verdict. Configure
the numeric GitHub App ID, App slug, and exact check name in the trusted
project configuration.

```toml
[projects.example.github.kodus_review]
app_id = 123456
app_slug = "kodus-example"
check_name = "Kody Code Review"
```

Plotroom requires the App's completed review result for the exact PR head,
with evidence linking the check to that PR. For a successful check with an
empty PR association list, a submitted review by the App's GitHub bot can
provide corroboration when it names the exact commit and falls within the
check's run. A success with neither a direct association nor a qualifying
submitted review leaves the gate closed, including when there are no findings.
A cadence skip requires a direct GitHub association to the PR.

Project administrators can attest the opening head if they independently
witnessed it when the PR opened. Record the repository, PR number, immutable
numeric GitHub PR ID, creation time, and full opening SHA.

```toml
[[projects.example.github.kodus_review.opening_heads]]
repository = "owner/repository"
pull_number = 42
pull_id = 123456789
created_at = "2026-11-25T20:00:00Z"
head_sha = "1234567890abcdef1234567890abcdef12345678"
```

Cadence also requires a completed review of that opening head and a designated
skip from the trusted App on the current head. The opening review must finish
by the time the skip starts. Resolved threads need a reply
from the PR author or an owner, member, or collaborator who is a human and
different from the thread author. Plotroom reads the complete thread list and
up to 100 comments per thread. Incomplete evidence keeps the gate closed.
Without an attestation, a completed review on the current head is required.
Automatic capture of the opening head is separate from this policy.

The orchestrator can set the deploy window with `freeze(reason, request_id)` and
clear it with `unfreeze(request_id)`. The window is stored in the project ledger
and holds all PRs until it is cleared. `snapshot()` shows the active window.

For flake detection across main commits, a successful check can attach a
notice annotation with the test ID as its title, the source file as its path,
and the exact message `plotroom:test-outcome=passed`. This gives Plotroom
evidence that the previously failing test ran and passed.

A trusted GitHub Actions workflow in the configured repository can also publish
one immutable artifact per job attempt with just `junit.xml` at the ZIP root.
Name it `plotroom-junit-<run-id>-<attempt>-<job-name-hash>`, using
`github.run_id`, `github.run_attempt` and the lowercase SHA-256 of the UTF-8
job display name as GitHub lists it. Give matrix jobs distinct display names.
Reserve each name for its own job and upload without overwriting artifacts.
Plotroom verifies GitHub's run and job linkage and the archive digest. The
workflow is responsible for ensuring that the named artifact came from that job.

Use a UTF-8 report with repository-relative `file`, `classname` and `name`
on every testcase. For pytest, use `--junitxml=junit.xml -o junit_family=xunit1`
to include the file. Plotroom uses `classname::name` as the test ID. Use the
same path and ID in annotations to match evidence from the two sources.
The report limits are 1 MiB compressed, 4 MiB uncompressed and 5,000 testcases.
At most 300 testcases may have failures or errors, matching the limit for
structured check annotations.
Plotroom reads a check's own job and only that job's attempt, however often the run was re-run.

*How lookups are budgeted.* Each read in a lookup has its own time bound (an attempt's job list
gets two, since a late attempt of a much re-run workflow lists its jobs in about six seconds), and
the lookups of one poll share an 8-second budget and 8 lookups that read GitHub. A lookup spends one
of the 8 at its first request; one answered from what the poll or an earlier poll already read
spends none. A completed run's artifacts are listed once a poll (up to 300), and a completed run
whose artifacts include no `plotroom-junit-<run-id>-` report answers for every check of the run at
once: each ends at `no_report`, with no read of its job. The same holds for a check that completed
before its run's latest attempt began (the run's `run_started_at`), even while that attempt is still
queued or running: a job cannot complete before its own attempt starts, so the check ran in an
earlier attempt, which has ended, and its artifacts are all listed. Once a poll knows such a run
holds no report, every check of the run whose read is still open ends at `no_report` too, with no
request of its own: one that waited for the budget, or sits out the retry cooldown of an earlier
failed or missed lookup. In a run that holds a report,
a check's own job is read (about 0.6 seconds), and a failed job's attempt is listed, which also
gives the poll the job's place among the attempt's other failures (one flake candidate per
execution, roll-ups). A passed job's attempt is listed only when an artifact has its job's name,
since the list only proves the name unique. A failed check in a run with no report gets no job
evidence, so a failed job that Actions carried into a later attempt opens a candidate for each
attempt, and a roll-up of it is not told from its dependencies, as when its job cannot be read.

*What is kept across polls.* The detail poller keeps, until the daemon stops, each finished
attempt's job list (up to 64) and each completed job's own read (up to 4,096): no later read can
change them, so neither is read again. Once a check's job is verified in a finished attempt, the
check keeps it in its row as well. A lookup the budget cuts off after any of these reads picks up
from them on a later poll and waits as `retry_deferred`; one that had the whole poll and kept
nothing new is a failure, so a read that never fits does not wait in silence. Other checks listed
in the same finished attempt take their jobs from that list without a request, unless their own
read was refused. When the budget cuts off or leaves lookups for a later poll, the poll logs the two
counts in one line, never a line a check.
An artifact that has expired, is over these limits or is not a valid report is not read again.
Neither is a check that is not an Actions job, or whose job name is not unique in its attempt.
Such a check keeps its annotations. Its JUnit state is recorded as `unreadable` with the cause,
and the cause is logged once. A completed attempt with no reserved artifact for the job has
final JUnit state `no_report` and keeps its annotations. If the attempt is still active, a missing
artifact stays pending for a bounded retry, until the attempt is 6 hours old: a check that
completed in a run's latest attempt, when that attempt has not completed 6 hours after it began,
is no longer waited for. A report already uploaded for it is still read; only a missing one ends
the wait, with the final state `unreadable` and a cause that names the run, its status and when
the attempt began. The limit is on the attempt's age, not on a job's execution time (GitHub stops
a job on a hosted runner after 6 hours), so an attempt on hosted runners can pass it too, through
chained jobs, queueing or a wait for approval, as can a long job on a self-hosted runner. When the
run's artifacts hold no report at all, one lookup decides for every such check of the run, and the
cause is logged once a poll.
A check or run with a missing or malformed time is never taken as ended or stalled. A merged PR
leaves the JUnit re-read queue once its head has no pending reads. A head that no PR reads any
longer gets a few reads of its own, after which none of its reads is left open (see
[flake candidates](#flake-candidates-and-ci-policy-jobs)).
See GitHub's [workflow jobs](https://docs.github.com/en/rest/actions/workflow-jobs)
and [workflow artifacts](https://docs.github.com/en/rest/actions/artifacts) APIs.

This repository's own CI also accepts one Kody review for a whole PR through a `Merge gate`
job; see [auto-merge and the Merge gate](auto-merge.md).

### Flake candidates and CI policy jobs

A failed check becomes a flake candidate, an item for the clerk, in three ways:

- **Fail, then pass on the same head** (`same_head_pass`). The check failed, and a later attempt
  on the same head passed. A check named in `ignore_checks` opens no such candidate, so a policy
  job that a workflow re-runs on the same head after main turns green stays out of the queue.
  When no annotation of the failure names a test, one candidate stands for the whole check: also
  when its only annotation is the runner's `Process completed with exit code 1.`, and when a JUnit
  read of the failure or of the pass is deferred or unavailable. Test names that such a read finds
  later are not added to it. A candidate opened while a read is open proves nothing about main.
  When Actions carries a failed job into another attempt of the same run, matching job name,
  start, completion, and runner identify one execution even if GitHub assigns new check IDs.
  A roll-up job opens no candidate when it reports only the runner's exit status and every
  possible failed predecessor in the same attempt has a candidate. Plotroom recognizes a
  roll-up by its steps: its failed step is `Check job results`, `Check matrix results` or
  `Check CI results`, or it ran exactly one step of its own, whatever its name, and that step
  failed. The steps GitHub adds do not count: `Set up job`, `Complete job`, container setup and
  stop, and an action's `Pre ...` and `Post ...` steps. When the steps do not settle it, because
  none is known or the job ran several steps of its own, a job named `CI checks`, `roll-up` or
  `rollup` (the last part of the check name) is a roll-up, and any other job is not. So a job
  that checks out code and runs tests or a build keeps its own candidate unless it has one of
  those names. A failed step that GitHub adds, such as `Set up job`, is never hidden by the
  job's name. A job of one step that starts after another failed job finished is taken for a
  roll-up of it. There is no setting for other roll-up names: name a roll-up job `CI checks`,
  or give it one step. Failed jobs that a 0.4.4 poll already stored keep that version's reading.
  Plotroom uses job metadata from its existing reads. When the metadata is missing or the
  aggregate cannot be identified, ordinary candidate rules apply.
- **A PR's own head** (`pr_unchanged_test`). A failed check whose annotations name a test in a
  file the PR does not change. An annotation whose path is under `.github/` is never a candidate,
  with no setting. Naming the check in `ignore_checks` keeps all of that check's candidates on the
  PR's own head out, which matters for a policy job whose annotations point at paths outside
  `.github/`.
- **Across main commits** (`main_unchanged_test_pass`). A test that failed on one main commit,
  passed on a later one and that the earlier change did not touch. An annotation under `.github/`
  is never a candidate here either; `ignore_checks` is not consulted.

An annotation on the bare path `.github` is a workflow command that names no file. It never names
a test, so it makes no test candidate in any of the three ways. A titled one, such as a gate's
`::error title=Merge gate::` refusal, is the job's stated reason: with no test named beside it, the
check opens no candidate at all. One with no title reads as the runner's own message (its exit
code, a lost runner, a timeout), so the check-level candidate still opens; name a gate job that
refuses without a title in `ignore_checks`. On each tick, open candidates that these rules or the
current `ignore_checks` would not open are closed.

A merged PR is read until the JUnit reads of its head have ended, for at most 30 passes. While it
waits it is held apart from the two slots a poll gives to newly merged and closed PRs: a held pass
selects at most 16 held PRs, least recently read first, and reads only their heads' check runs,
with 8 JUnit lookups and 8 seconds of its own. A head is read only while a lookup is left, so a PR
not reached spends no pass and comes first next poll. A head the poll already read for an open PR
is not read again, and a PR whose full read this poll first held it is not read twice. An open PR's
read that left a check waiting for a lookup spends no pass either. So the held pass reads at most 16
check lists a poll (one request per 100 checks), the annotations of any check whose annotation count
changed, and its 8 lookups, each the bounded set of reads described above. It also starts no further
head once it has made 100 requests, so a poll's held work is under 100 requests plus one head's. The
costliest head is one whose stored check row a failed read left incomplete, which re-reads the
annotations of every annotated failed or passed check, one request each: 183 on a head like the one
that showed this, with 183 failed checks. A held read does not wait out a lookup's retry cooldown,
since the visits are rationed already. The poll logs one line while PRs are held: how many it
selected, read and left for a later poll. Once a held PR's reads have ended it gets one full read
in a terminal slot, after newer merges and closes, which marks it done. When it leaves the poll with reads still open, each such
check gets the final state `unreadable` with the cause "not read: the merged PR left the poll after
30 passes with this read open", which proves nothing, and the daemon logs once that the PR left with
checks unread; it too gets one full read before it is marked done. A head that an open PR still has
is left as it is: that PR's poll goes on reading it. A failed lookup keeps the annotations
already read, and the daemon logs why once per standing cause. When a
rerun on the default branch passes, the attempt before it is read, so a failure that no poll saw
still reaches these rules.

A head that no PR reads again can still have open JUnit reads: a head its PR has moved off, one
seen only on the default branch and since left behind, or the head of a closed or merged PR
already marked done. Such a head is one whose checks, or the failures kept from earlier reads of
them, have a read open (deferred, waiting for a retry, pending or unavailable), at which every
tracked PR is closed or merged and marked done (an open PR, a held one, and one released or still
waiting for its full read all count as reading it), which the poll did not read for the default
branch or for a PR, and which holds no run still in progress in its reads of the default branch,
or of `ci_workflow`. A completed run that is still listed but outside the read window does not
keep its head. After the held pass,
a sweep reads the checks of up to four such heads, those an earlier read left waiting without
spending an attempt first, then those never visited, then those visited longest ago, with 8 JUnit
lookups and 8 seconds of its own, so what a report says still reaches the rules above, a flake
candidate included. A passed check whose read is open is looked up too. The sweep does not wait
out a lookup's retry cooldown. When
a read leaves no check waiting for a lookup, the head is closed: whatever is still open, a pending
or unavailable read among it, gets the state `unreadable` with the cause "not read again: no pull
request reads this head any longer", which proves nothing. A head has three attempts. A read of
its check list that fails spends one, as does the sweep's first read of a poll when it leaves a
check waiting; a later read in the same poll had only part of the budget, so it spends nothing
and its head comes first next time. The third attempt closes the head the same way. A rate limit
spends nothing, and attempts survive a restart. A head that a PR reads again before it closes is
left to that PR. A closed read is not final: if a PR returns to the head, its report is looked up
again.

The sweep runs only on a full poll (not while the rate-limit floor reduces polling) whose reads
of the default branch, and of `ci_workflow` when configured, succeeded. It reads at most four
check lists a poll (one request per 100 checks), the annotations of any check whose annotation
count changed or that already holds its report (those are read again on every later visit), and
its 8 lookups. It starts no further head once its lookups or their time are
spent or it has made 100 requests, so a poll's sweep is under 100 requests plus one head's. As in
the held pass, the costliest head is one whose stored check row a failed read left incomplete,
which re-reads the annotations of every annotated failed or passed check. When the runs of each
poll's four heads fit its budget, 26 unread heads end in seven polls. While any head is selected
the poll logs one line: how many it selected, read, closed (with the checks left unread) and left
for a later poll.

A candidate that comes from an annotation records `test_identity` when it opens, which says how sure
Plotroom is that the annotation names a test; a later confirmation does not change a recorded
candidate. `main_red` uses the same classifier:

- `test`: the title is a test id (it holds `::`, ` > ` or ` › `), or a JUnit report or a passing-test
  notice names the same path and title.
- `unconfirmed`: a title nothing confirms, such as a bare test name or a linter's rule. The candidate
  still opens, because losing a real flaky test costs more than reporting a lint rule that failed
  and then passed. `main_red` lists such an annotation as a note, not as a failing test, and keeps the
  failing step's log excerpt.
- `not_a_test`: the workflow's own annotation (under `.github`), or one with no title or no usable path.

To keep a policy job's failures on a PR, and its same-head retries, out of the candidates, name the
job as GitHub lists it:

```toml
[projects.example.github]
repository = "owner/repository"
ignore_checks = ["Policy check"]
```

An ignored check still holds the merge gate while pending, and `ignore_checks` also keeps a
failing check from refusing the gate. When a policy job still appears as a candidate, check that
the name matches the job as GitHub lists it exactly, and read its `pattern`: only
`main_unchanged_test_pass` does not consult `ignore_checks`.

### Merges made outside the gate

A merge is `gated` when a `merge_ready` item is open for its head as the merge is observed. Every
other merge is `outside_gate`. With `controller_merges = true` each one opens an
`outside_gate_merge` item at once.

With `controller_merges = false` people and GitHub's auto-merge do the merging, and auto-merge
usually lands before the next poll, so an item opens only for a merge that passed over something.
Once the PR's checks and review threads have been read after the merge, it is judged and a
`core.merge_reviewed` event records the outcome:

- `checks_failed`: a check's latest run completed by the merge had failed.
- `checks_unfinished`: a check had not finished by the merge, or a rerun of it was under way, or
  fewer than `min_checks` had reported.
- `threads_unresolved`: a review thread is unresolved. GitHub keeps no record of thread state at
  the merge, so this is what the read after the merge found.
- `unreadable`: the evidence could not be read within an hour of the merge being observed.
- `passed`: none of these. No item opens.

`required_checks` names the check runs or commit status contexts that count, as GitHub lists them;
a named check that never reported counts as unfinished, and `ignore_checks` does not remove it.
Without it, every check that existed at the merge counts except those in `ignore_checks`; a job
that started only after the merge does not. If your branch protection requires only some checks,
name them, or an optional check still running at an auto-merge opens an item.

A commit status is judged by its latest report at the merge, so a success reported afterward
hides nothing. The statuses of a merge waiting to be judged are read with its checks, with or
without `min_checks`, including on the read a merge webhook triggers; until they are, the merge
waits. Toward `min_checks`, a check run and a commit status whose names differ only in case count
as one check, as the gate counts them. A check run that failed by the merge counts as failed even when GitHub later
updated the same run to success.

Items left open by an earlier version close when the cached evidence shows a `passed` merge; each
tick judges the next 20 open items. The orchestrator can acknowledge all the open items of one kind with
`ack_kind(kind, request_id)`.

## Lane briefs

The orchestrator can call `brief(work_item, worker)` for a configured worker.
The tool returns a draft with the full text of the referenced ticket or issue,
the worker's current claims, and the claims of other lanes to avoid. Use the
source's work-item reference. BMad sources use the story file when present and
render the ticket's description, verification, references, and notes when the
ticket lives in `tickets.toml`. Before a worker starts a lane, its paths section
is empty. The orchestrator can edit the returned text before sending it.

The optional project table configures the outline and standing rules. Plotroom
defaults to a Markdown brief with headings and a short plan and RESULT outline.

```toml
[projects.example.brief]
plan = "Scope, implementation steps, and verification."
result = "Status, changes, verification evidence, and any remaining blockers."
standing_rules = ["Use fixture data for acceptance tests."]
```

A custom `template` must use `{source_text}`, `{paths}`, `{dont_touch}`,
`{plan}`, `{result}`, and `{standing_rules}`. It can also use `{worker}` and
`{work_item}`. Write literal braces in the template as `{{` and `}}`.

## Post-merge checklists

A checklist needs [GitHub reads](#local-github-reads): Plotroom must see the lane's open PR at its
current head SHA before `lane_ready` can attach one. When the projection holds another head for the
PR, or has no row for it yet, `lane_ready` reads the PR from GitHub in the same call. If that fresh
read shows the PR open, from the repository itself, on the lane's branch (or one its
`branch_pattern` matches) and at the head you gave,
Plotroom records the row and accepts the call, so a new push or a new PR needs no wait. If a poll
changed the row while GitHub was read, the poll's row stands. A row the
read adds is kept only if the call is accepted. Before the first pull request list poll has
completed, a PR with no row is refused without a read.

Every other call that does not match is refused with `conflict`. For the right PR at another head,
the refusal gives the head the projection holds and when the projection was last current, and it
adds GitHub's head when a fresh read shows a different one from yours. If GitHub cannot be read (the
read fails, is held under the rate-limit floor, or repeats one made for the same head in the last
10 seconds), the refusal says nothing about why. For another PR, a closed PR or one the projection
has not seen, it says what the projection holds instead.

Pass `checklist` to `lane_ready` as an ordered array of records with `step`,
`owner`, and `ref`. The named lane snapshot shows the declared version and
the PR and head it belongs to. The checklist becomes active when that exact
PR and head merge.

A pending checklist follows its head through one kind of change only: a new head that is a merge
commit of the old head (first parent) and a commit on the default branch (second parent), adding
nothing beyond that merge, as an update-behind workflow makes. The checklist and the lane move to
the new head, also when the PR is first seen already merged there. Plotroom decides this from
GitHub's comparisons: the new head must change the same files against the merged commit as the PR
did (leaving out a change both sides made alike), with the same content in files the default branch
left alone. In a file both sides changed, the added and removed lines are compared, but not their
positions. File modes are not compared either, so a merge that only changes the mode of a file the
PR already changes keeps the checklist.

Every other head change drops a pending checklist: a push, rebase or force-push, a merge that adds
something, a merge of a commit that is not on the default branch, and two or more default-branch
merges between two polls. So does anything Plotroom cannot decide: a read that fails, times out
after 10 seconds or is held back by the rate limit, a comparison of 300 files or more, a file both
sides changed that has no patch or in which both made one same edit among others, or a PR file the default branch renamed. The lane returns to
`active` and the orchestrator gets a `checklist_dropped` item with the lane, the PR, both heads and
the dropped steps. While the PR is open, declare them again with `lane_ready`; once it has merged,
follow them up from the item. The item clears when the lane declares a new checklist or is archived,
and it can be acknowledged. A `lane_ready` that carries a new checklist replaces the pending one
without an item. A PR closed at the same head invalidates the
checklist without an item.

The owning worker or orchestrator can call `checklist_done` with the lane and
one step: `step_id`, the id `snapshot(lane=...)` and the lane that `lane_ready` returns list for
it, or `step`, its exact text. A step's id is its position in the declared checklist, starting at
1, so it does not depend on the wording: a checklist declared again with new wording keeps the ids
of steps in the same place. A declaration that inserts, removes or reorders steps numbers them
again, so read the ids after the last `lane_ready`; the result of `checklist_done` names the step
it closed. Pass one of the two, never both:

```json
{"lane": "lane-12", "step_id": 2, "ref": "https://example.org/run/7"}
```

A close that names no step is refused, and the error lists the open steps with their ids and text.

Steps can close once the PR has merged. A close that arrives after the merge but before the poll
has seen it does not wait for the poll: Plotroom reads the PR from GitHub, and when GitHub
reports it merged at the checklist's head, it projects the merge as the poll would, activates the
checklist and closes the step in the same call. The result then carries
`"merge": "confirmed_live"`. When GitHub reports the PR open or closed without a merge, the close
is refused and says so. When GitHub cannot answer (an error, the rate-limit floor, or a repeat
within 10 seconds of a read of the same PR and head), the close is refused, says the merge could
not be confirmed, and changes nothing; retry after a poll. A PR merged at another head is not
confirmed live: the next poll decides, as it would have, carrying the checklist to an
update-behind merge's head and activating it, or dropping it for any other head. A step or `ref`
the checklist does not have is refused before GitHub is read. The read counts toward the poll
log's on-demand spend as `read_pull_head`.

An optional `ref` records completion evidence. If omitted, the
tool uses the declared ref. Open active steps block `lane_archive`. The last
completion opens one archive proposal and emits a `core.checklist_empty` event.
An orchestrator's `checklist_empty` predicate also matches a current active
checklist whose last step has already closed. An explicitly empty checklist
opens an archive proposal as soon as its PR merges. So does the merge of a lane's PR when the
lane has no checklist, no dropped checklist to follow up and no other open PR; `lane_ready` for
new work clears the proposal.

On the first tick at least 24 hours after a merge, Plotroom posts one `checklist_reminder`
per lane and declared owner with the eligible open steps. It uses GitHub's
merge time when available at activation, otherwise the recorded activation time. A declared owner
that matches a configured worker receives the item in that worker's inbox. The orchestrator receives
items for other owners. An open reminder's steps reflect the latest tick. These silent updates
keep the 24-hour publication schedule, which continues after the merge notice is acknowledged.
Acknowledging a reminder snoozes it until the first tick at least 24 hours after it was last
published, including across restarts. Once an owner's steps close, the next tick retires the
reminder.

The orchestrator can use `checklist_move` with the source `lane`, `destination`, and either
`step_id` or exact `step` text to move an open step from a merged checklist to another live lane.
The move preserves the text, owner, and ref. It records the destination step's ID in the source
step's completion ref and in the `core.checklist_move` event. A request replay returns the same ID.
Moving the last native step
emits `core.checklist_empty` and releases the source lane's work items as a normal completion
would.

A named `snapshot(lane=...)` lists the moved steps under `follow_up_steps`. They live on the
destination lane independently of its PR and next `lane_ready`. The destination worker or
orchestrator can pass the step's `id` as `follow_up_id` to `checklist_done`, with an optional
completion `ref`. Use `follow_up_id` as the sole selector. Open follow-up steps block the
destination lane's archive and become eligible for reminders 24 hours after the move. An archive
proposal stays snoozed until the last follow-up closes. Reporting new work ready clears an older
proposal.

After the merge the lane is `active` again with no open PR. A ready lane keeps its `waiting_on`
note while the PR is open. When Plotroom records its merge, it clears the note and records
`core.lane_waiting_cleared` with the lane, PR number, and former note. If a head change returned
the lane to active, the merge clears a note set while that PR was ready. A note set on an active
lane stays in place. While it holds the checklist, the board gives the merged PR as `merged_pr`.

## Operator goals

Which open issues still need an owner? Save that rule once, then ask Plotroom
which issues remain and what is missing for each one.

Goal evaluation needs an available GitHub issue projection. Configure
[GitHub reads](#local-github-reads) for the project before evaluating a goal.

1. Set `human_login` in the project table to use the human's GitHub login.
2. With an orchestrator token, call `goal_set` with a `name`, the goal `text`, and a
   `request_id`, such as `goal_set(name="milestone-1-owners", text="every issue where ...",
   request_id="goal-1")`. The goal below is the `text`.
3. Call `goal` with that name to check progress. Omit the name to check all
   stored goals.

```text
every issue where state = open and milestone = 1 satisfies assigned_to human or blocked_by(assigned_to human)
```

Each report lists the remaining issues and points to the clauses that failed
or still need evidence. `as_of` tells you when Plotroom observed the issues.
The example counts only direct, open blockers. If assignment is already
confirmed, the issue passes even when blocker evidence is unavailable.

Predicates are `state = open`, `state = closed`, `milestone = <positive number>`, `label "name"`,
`assigned_to human`, `assigned_to "login"`, `blocked_by(<predicate>)`, `lane "lane-id"`,
and `decision "decision-id"`. Combine predicates with `not`, `and`, `or`, and parentheses.
`lane` tests active lane ownership by GitHub issue reference: a finished lane (merged, with a
checklist, even an empty one, that has no open step) has released its items and owns none, and
`decision` tests whether
the decision governs the issue. Use `#42` or `owner/repository#42` to link a lane to a GitHub
issue explicitly. A local ticket reference without a known GitHub issue can leave a lane
predicate unavailable.

## Local search

Search uses the project's full-text index by default. A project can also configure an
embedding endpoint for semantic search. To confirm that one input is too large, the endpoint must
return HTTP 413 for a single input, with no `Retry-After` header and `error.code` set to
`input_too_large` in a JSON response of at most 4 KiB. Plotroom records the rejection for
that revision, model, and dimension and continues indexing later records. A literal match
against a rejected record returns lexical results with `fallback_reason: embedding_rejected`.
Unconfirmed rejections and temporary provider failures retry from the last committed checkpoint.

If SQLite reports write contention or a full database during full-text backfill or
embedding indexing, Plotroom retries the same checkpointed batch after 100 milliseconds,
500 milliseconds, and one second. The daemon log reports the project, source, attempt,
and failure code when a write will retry, recovers, or stops. If the retries are exhausted
or the write fails permanently, the affected background input stops. Its next start resumes
from the last committed checkpoint.

## More on the workflow

- [Lane briefs and post-merge checklist design](../_bmad-output/initiative-orchestration-control-plane/tickets/epic-briefs-and-checklists/epic-briefs-and-checklists.md)
- [Merge gate rules and evidence](../_bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md)
- [How this repository coordinates its own development](../coordination/README.md)
