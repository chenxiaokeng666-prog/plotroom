# What Plotroom does

The main tools, grouped by the job they do. Back to the [README](../README.md).

**Coordinate the work.** The orchestrator gives each worker a lane (a branch and its work items)
with `lane_start`. A worker may hold several lanes when no branch could match two of them, and
`lane_archive` ends one. A lane holds its work items until it is archived, or until it is finished:
its PR has merged and its checklist (even an empty one) has no open steps. A finished lane's items
can go to a new lane, while the finished lane stays on the board, with its archive proposal, until
it is archived; until then the `idle_worker` item still counts them as assigned. A lane whose PR
merged without a checklist keeps its items until it is archived. `lane_start` asking for an item a
lane still holds is refused, and the refusal names each such item and the lane holding it; `#42` and
`owner/repository#42` name the same issue of the project. When its worker is shared or holds several lanes, a session acts only on
the lane its git branch binds it to
([one worker token for many lane sessions](running.md#share-one-worker-token-between-lane-sessions)).
Workers `claim` the paths they plan to change, with a reason. Overlapping
claims, and PRs that touch another lane's claims, become items for the orchestrator before the
work collides. A PR item whose file list was read before the PR last changed (a retarget can
change the diff and keep the head) stays open with an `unconfirmed` note until the list for the
PR's latest revision is read. `next` pages through one ranked attention queue for your role: overlaps, lanes
waiting on the orchestrator, PRs ready to merge, stale questions and missing action routes. With
`kind`, such as `next(kind="flake_candidate")`, it pages through the open items of that kind only;
a kind it does not know is refused with the list of item kinds. The item kinds are `archive_lane`,
`ask_buried`, `ask_optionless`, `ask_orphaned`, `ask_stale`, `branch_update_conflict`,
`branch_update_reconciliation`, `budget`, `checklist_dropped`, `checklist_reminder`, `claim_overlap`,
`clerk_import_bind_trigger`, `clerk_import_review_pull`, `clerk_import_skipped_pull`,
`duplicate_lane_pr`, `failed_action`, `flake_candidate`, `idle_worker`, `inbound_message`,
`lane_merge_unrouted`, `lane_merged`, `lane_waiting`, `main_red`, `main_unverified`,
`merge_ready`, `merge_refusal`, `outside_gate_merge`, `pr_claim_overlap`, `route_missing`,
`ticket_tree_move`, `trigger_notification` and `watcher_not_running`.
`wait` blocks until something you can see changes. `snapshot` summarizes the board or reads one lane in full,
so a fresh chat picks up where the last one stopped.
*Also: `lane_update`, `release`, `claims`, `overlaps`, `ack`, `ack_kind` (orchestrator only,
acknowledges every open item of one kind and returns the count and the IDs in `items`),
`lane_branch` (orchestrator only, sets a branch that matches the lane's `branch_pattern`),
`lane_archive`.*

**Merge safely.** `merge_gate(pr)` returns `MERGE` or `REFUSE` for the exact PR head, with its
reasons and how old its evidence is. It checks the PR's checks, review threads, main's CI, base
freshness, overlaps and closing keywords, and can require a completed Kodus review. The verdict
is advisory: a person or a clerk session does the merge. A refusal someone can act on goes to
the owning worker, or to the orchestrator for a PR no lane owns. During a deploy window,
`freeze` makes `merge_gate` refuse every PR until `unfreeze`. Like every verdict, that is
advice: it does not stop anyone from merging outside the gate. A fixture branch update that a
freeze stops before it is sent goes out after `unfreeze`.

*How old a verdict's evidence is:* `as_of` is the oldest observation among the verdict's inputs.
It is not the age of all of them, and an input is counted whether or not a rule got to it: a
verdict refused by an early rule still counts the later rules' inputs. `as_of_input` names the
input `as_of` comes from, `inputs` lists each input's `name` and its own observation time
(`as_of`), oldest first, and `as_of_is` says the same in words. The names are, in the order that
settles a tie:

- `pull_request`: the pull request's own row. It is rewritten only when the pull request changes
  or a full walk of the list reaches it (one polling cycle in 60), so it is often the oldest by
  far while everything else is fresh.
- `pull_list_poll`: the last poll of the pull request list, which confirms that row is current.
- `checks`: the head's check runs.
- `commit_statuses`: the head's commit statuses.
- `review_threads`: the PR's review threads.
- `main_ci`: the CI runs of the default branch.
- `labels`: the PR's labels.
- `main`: the default branch itself.
- `comparison`: the comparison of the PR with the default branch.
- `pull_text`: the PR's body and commit messages, every commit included. Past the 250 commits
  GitHub lists for a PR, they are read from a comparison of the PR's base with its head.
- `kodus_review`: the Kodus review evidence, only where a Kodus review is required.

An input that has not been observed is left out. A `merge_gate` call without `expected_head_sha` or
`expected_main_sha` answers from stored evidence without rechecking GitHub. A call with either SHA
tries to recheck GitHub when the stored evidence gives `MERGE` or the only refusal is an expired
main CI read. A rate-limit cooldown can prevent the recheck. A verdict judged on a live read has
inputs with the read's time and no `pull_list_poll`. A verdict that refuses on what the store holds
because something changed during the read lists the stored inputs. The recorded verdict event
keeps these fields as they were when the verdict was first reached.

*From a script:* `plotroom gate PR --head SHA` reads the same verdict once, pinned to that head
(as `expected_head_sha`; `--main SHA` adds `expected_main_sha`), prints it as JSON and exits. It
acts on nothing and never starts a daemon: it uses the running local daemon and a locally stored
clerk or orchestrator token (`--token-id`, or `PLOTROOM_TOKEN_ID`), or `--url` with
`PLOTROOM_TOKEN`. Its exit status:

| Status | Meaning |
| --- | --- |
| 0 | the verdict is `MERGE` |
| 3 | the verdict is `REFUSE`; the JSON gives the reasons and their `exit_class` |
| 1 | the call failed: no daemon, no usable config or local token, a refused token (a worker's, say), an invalid PR, or an answer with no verdict. When the daemon answered, stdout holds its `{"ok": false, "error": {...}}` |
| 2 | a usage error, such as a missing `--head` |

On 0 and 3, stdout holds the verdict itself, as the `merge_gate` tool returns it.

A merge script that decides on its own can print whether the gate agrees:

```bash
pr=42
head=$(gh pr view "$pr" --json headRefOid --jq .headRefOid)
verdict=$(plotroom gate "$pr" --head "$head" --token-id "$CLERK_TOKEN_ID")
case $? in
  0) echo "gate agrees: MERGE" ;;
  3) echo "gate says REFUSE: $(jq -r '[.reasons[].code] | join(", ")' <<<"$verdict")" ;;
  *) echo "gate unavailable" ;;
esac
```

*New in 0.1.2:* `prs` lists the project's PRs with their merge state, who
merged them and whether auto-merge was armed. When main goes red, a `main_red` item names the
failing jobs. A job with a kept log gives a three-line excerpt unless its annotations all name
tests. The excerpt starts at the first error line before Actions' cleanup. For a pytest step
that is the first `E` line of its failures or errors, or else the first failed test its summary
lists; for node:test (spec or TAP reporter) the first failed test in its "failing tests" section,
or its first `not ok` block's error; for Playwright (list, line or dot reporter) the first numbered
failure block (`1) [project] › file:line:col › title`), or, when the log starts part way through
the blocks, the first spec the list reporter marked `✘`. For any other step it is the first
error-looking line that does not report a passing test, or the step's last lines when it names no
error. A passing test's line (pytest `PASSED`, go `--- PASS`, node:test `✔` or `ok N`, Playwright
`✓` or `[n/m]`) is never an error line, whatever its test name says. GitHub's own annotation
for a failed step, which says only "Process completed with exit code 1.", is not used as a
test or an excerpt, and neither is any other annotation of the workflow itself.

*Which annotations are tests:* a failure annotation lists a test only when its title is a test id
(it holds `::`, ` > ` or ` › `, as pytest and JUnit ids and vitest and jest full names do), or the
job's log shows a failing test in the same file with that name. A title nothing confirms, such as a
linter's `ruff (F401)` or a bare test name, is given as `annotations`, with its title, and never as
a test. The log excerpt and the tests parsed from the log are then shown too; only a job whose
annotations are all tests leaves them out. The shape rule is a heuristic: a lint rule whose name
holds one of those separators (`clippy::needless_return`) reads as a test. The flake rules classify
with the same function, and also accept a JUnit report or a passing-test notice that names the same
path and title ([flake candidates](features.md#flake-candidates-and-ci-policy-jobs)).
When every listed job's log shows when it failed, the item names a `root_cause`: the job that
failed first, with its failing step and test ids. The job and root cause take `failing_step` from
the first named step with conclusion `failure` in the GitHub Actions jobs response. If the response
has no named failed step, the field uses the job log's group header when available. The log still
supplies the failure location, excerpt, and any tests parsed from its output. If long step names
would push the item over the page's token budget, the page tries shortening them to 60 characters
with an ellipsis so it can keep the job details. Use `next(item=...)` with the item's ID to read
the full names.
`ci_log(job)` pages through the job's kept log. Pass `at="failure"` to start at the first error
line or `at="step"` to start at the group header the log associates with that failure. Every page
also gives `step_offset` and `failure_offset` to page from there.

*Canceled runs of main:* a canceled run of main's tip with a failed job that is not a proven flake
opens a `main_red` item, as a failed run does; canceled runs of older commits do not. When the
tip's run was canceled with no such job and nothing else judged the tip, a `main_unverified` item
names the run to rerun, and main is not reported green from an older commit
([how main is judged](features.md#local-merge-readiness)).

*How much of a job log is kept:* at most 256 KiB, read from one download. A log that fits is kept
whole. A longer one keeps its last lines and, when the failing step's first failure-looking line
(a test runner's own mark of a failed test, else the first line with an error word that does not
report a passing test) is further back than that, also the step's opening line and about 64 KiB of
the log from that line, with the tail shortened to fit. The failing step is the last one to
report an error before Actions' post-job cleanup or, when none did, the last post step after it to
report one. Where lines were left out between kept parts, the log says so with a line such as
`##[plotroom]lines 9-118 of the job log are not kept`, which gives the full log's own line numbers
(counting lines that end in a newline). A log kept from its tail alone has no such line, whether
the failure is in the tail or no failing step was found: only `truncated` and `bytes` show that
its head is gone. The failing
step's own `##[error]` line is kept with it so the log can still place the failure. `total_lines`,
`step_offset`, `failure_offset` and every other offset count the lines that were kept, so a
page that starts at `failure_offset` shows the first failure and the
lines after it; `truncated` is true and `bytes` is the full log's size whenever anything was
left out.

*How long a job log is kept:* for as long as its job can still be looked at, and 24 hours more. A
log stays while its job is on the current head of an open pull request, whoever owns it, or
belongs to a `main_red` item that has not cleared, acknowledged or not. Once neither holds (the
head moved, the PR closed or merged, or the item cleared), the log is deleted after a grace period
of 24 hours; if it becomes reachable again first, the 24 hours start over the next time. Until it
is deleted, `ci_log` still returns it to the callers its access rules allow: the clerk and
orchestrator, and no longer a worker whose PR has moved on. The sweep that deletes logs runs once
in every polling cycle, one cut short by a rate-limit cooldown or a failed read included. It costs
no GitHub request and looks at 50 logs at a time. A round goes through the logs there were when it
began, so with many kept logs one is deleted some cycles after its 24 hours are over. The 24 hours
are counted from the first sweep that finds the log unreachable, including for logs kept before
this rule, or from GitHub's latest change to a pull request still at the log's head, so that one
reopened and closed again between two looks starts them over. A head pushed away and back again
between two looks can pass unseen. The store reuses the space a deleted log frees, so it and
its backups stop growing with old logs; the files do not shrink.

*What a worker may read of CI:* a worker token fixes its own PR's CI without a clerk token's write
tools. `pr_ci(pr)` gives a PR's check runs at its current head: each check's name, status and
conclusion, how fresh that evidence is (`as_of`) and whether it is complete. A failed Actions job
also gives its `job` id and `log_kept`, and `ci_log(job)` pages through that log as it does for
red main. Checks the merge gate ignores (`ignore_checks`) are marked `ignored` and get no log, and
commit statuses are not listed. A worker owns a PR when its lane does, by the rule the merge gate
uses (the lane's branch or branch pattern, else the PR number the lane named), or when the PR is
on a branch no lane has and one of its changed paths matches a glob the worker's lane claims. A
PR another lane owns, a PR from a fork, a branch two lanes match, and a PR whose file list is not
recorded for its current head and revision are not owned by claim. A session bound to a lane by its
git branch owns a PR only when that lane does; one scoped to no lane reads none. Only the first ten failed jobs of an open PR
are listed and kept, and a job of one of main's own CI runs is never a worker's. Plotroom keeps a failed job's log for an
open PR only when some worker owns it, within the same limits as red main's (at most 256 KiB from one download, the tail
plus a window from the first failure, the same not-kept markers), so a PR no worker owns costs no
GitHub request. When the current head's checks link a job to an open PR the session owns,
`ci_log` explains if the check is ignored, the job finished without failing, or the job
was excluded from log retention. If the job's completion or log is still pending in
Plotroom, the response says to try again after the next GitHub read. Jobs that
Plotroom cannot link to an owned PR receive the same ownership refusal as jobs on another
lane's PR or on red main, regardless of whether the job ID exists.
Workers cannot read `prs` or `merge_gate`. The clerk and orchestrator read `pr_ci` for any PR and
`ci_log` for any kept log.

**Keep promises.** `lane_ready` attaches a post-merge checklist to a PR and its head. It accepts a
head the poll has not seen yet when a fresh read of GitHub confirms it. While the checklist is
pending, a new head that only merges the default branch into the old one (an update-behind merge)
keeps it; any other head change drops it and gives the orchestrator a `checklist_dropped` item with
the steps ([post-merge checklists](features.md#post-merge-checklists)). After the checklist's
head merges, the lane stays open until each step is recorded with `checklist_done`, which
confirms a merge the poll has not seen yet with a fresh read of GitHub. A `trigger`
fires once or every time a condition comes true, such as a PR merging, main going green with its
images built, or a checklist emptying. It can message a worker, notify the orchestrator, mark a
lane or propose archiving it.
*New in 0.1.2:* when a lane's PR merges, its worker is told once, in its
own channel ([lane merge notices](lane-merge-notices.md)).

Plotroom publishes `checklist_reminder` items every 24 hours by lane and owner. An open item's
step list reflects the latest tick. These list updates are silent.
Configured workers receive their own items, and the orchestrator receives items for unmapped
owners. `ack` snoozes a reminder until at least 24 hours after publication. The orchestrator can
call `checklist_move(lane, destination, request_id, step_id=...)` with a native step ID or use
`step` for exact text. The destination lane's named snapshot lists the resulting
`follow_up_steps`. Use `checklist_done(lane, request_id, follow_up_id=...)` to complete one.
Open follow-up steps block archiving and are eligible for reminders 24 hours after the move.

**Keep your word, exactly.** `decide` records a decision word for word, with where you said it
and the tickets it governs, and `decisions` lists them. `ask` tracks a question tied to a GitHub
issue comment and flags it when it goes stale. `goal_set` saves a rule such as "every open issue
in milestone 1 has an owner", and `goal` checks it against GitHub's issues and lists what is
missing.

**And the rest.**
- `brief` drafts a worker's handoff from the ticket's full text and the paths other lanes have
  claimed.
- `search` covers messages, turn reports, flake candidates as they opened, issue comments, PR
  bodies, and, for the orchestrator and observer, decisions and asks. It uses full-text search by default, and
  search by meaning when you configure an embedding endpoint. Use `next` with `kind` to find open
  items. For acknowledgment history, call
  `search(item_kind="flake_candidate", since="2026-12-01T00:00:00Z", before="2026-12-02T00:00:00Z")`
  with optional time bounds. The range includes `since` and excludes `before`. Each hit shows the
  item's latest acknowledgment in that range, even if it was snoozed or later reopened. Items
  retired by the daemon only appear if someone acknowledged them in the range. To page through
  the results, pass the returned `next_offset` as `offset` with the same search arguments. Use that
  same history search to recover IDs from acknowledgments made before `ack_kind` returned IDs. Text search
  `kinds` are `switchboard.message`, `claude.session_message`, `claude.turn_report`,
  `core.flake_candidate` (the event recorded when a flake candidate opens; the open item's kind is
  `flake_candidate`), `github.issue_comment`, `github.pr_body`, and, for the orchestrator and
  observer, `decision` and `ask`. A kind that is none of these is refused with the kinds the caller's role
  may search; another role asking for `decision` or `ask` gets no hits.
- `budget_open` records a run's spend cap. With a usage meter (OpenRouter is the first), Plotroom
  raises items at 50%, 80% and 100%, and queues a stop request for the lane at 100%.
- *New in 0.1.2:* the GitHub token can be a 1Password reference
  ([`token_ref`](secret-manager-reference.md)), so it sits in neither the environment nor a
  file.

Every token is bound to one project and one role: `orchestrator`, `observer`, `clerk`,
`worker:<name>`, `drain` or `bridge`. Every role sees every tool. Each call is checked against
the caller's role, and anything not allowed is refused with `forbidden`. The observer can call
`snapshot`, `next`, `wait`, `search`, `claims`, `overlaps`, `prs`, `pr_ci`, `ci_log`,
`merge_gate` without SHA pins, `budget_status`, `decisions`, `asks`, `goal`, and `triggers`.
