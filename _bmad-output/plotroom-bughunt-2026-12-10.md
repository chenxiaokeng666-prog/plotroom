# Plotroom bug hunt

December 10, 2026 · Checkout `9a988954fc8b8005cebbb89db412ea600bc4728c`

26 verified findings, including 2 high, 16 medium, and 8 low severity.

## Verified bugs

### One transient SQLite lock stops scheduled project work until restart

**High.** A single failed tick can permanently stop work-item refresh, usage-meter observations, watcher reconciliation, and reminder sweeps. The scheduled-task loop exits on the exception, the error is collected at shutdown, and the running daemon still declares the project ready. [Tick responsibilities](../src/plotroom/app/runtime.py#L142) · [Task lifecycle](../src/plotroom/app/runtime.py#L512) · [Tick loop](../src/plotroom/app/runtime.py#L525)

**Verification.** Started a disposable daemon with one-second ticks and held a second connection's `BEGIN IMMEDIATE` until a scheduled tick failed with SQLite `database is locked`. Released the lock. An ordinary ledger append then succeeded, but the ticker remained terminated, its deadline stopped advancing, and `/readyz/demo` still returned 200.

### One unavailable project can take the entire Helm Service out of rotation

**High.** The chart runs one replica and probes the aggregate `/readyz`, which fails if any project is unavailable. Kubernetes then stops routing ordinary Service traffic to that replica, including requests for projects that remain healthy inside the daemon. [Project isolation requirement](initiative-orchestration-control-plane/tickets/epic-server-and-ledger/tickets/story-safe-migrations-across-project-files.md#L20) · [Helm probe and Service](../deploy/helm/templates/server.yaml#L62) · [Aggregate readiness](../src/plotroom/adapters/mcp/server.py#L1139) · [Kubernetes readiness behavior](https://kubernetes.io/docs/concepts/workloads/pods/probes/#readiness-probe)

**Verification.** Rendered the chart for projects `alpha` and `beta` and ran its daemon configuration locally with an unreadable fixture ledger for `beta`. The local `/readyz` returned 503, while `/readyz/alpha` and `/healthz` returned 200. The rendered Service has one backend and uses standard Kubernetes readiness behavior. Service routing was established from the chart and Kubernetes documentation, without a cluster rollout.

### CI log pagination gets stuck on an emoji or escaped control character

**Medium.** An operator paging a retained log can get an empty page whose continuation points to the same offset indefinitely. A segment sized using a three-byte euro sign can exceed the response budget when serialized with four-byte emoji or escaped control characters. The renderer discards that segment and returns its original offset. [Pagination contract](../docs/tools.md#L132) · [Segment sizing](../src/plotroom/core/snapshot.py#L299) · [Continuation handling](../src/plotroom/core/snapshot.py#L353)

**Verification.** Pass a retained log consisting of 1,000 copies of one character to `render_job_log(log, 0, 256)`. ASCII returned three segments with `next_offset=3`, and euro signs returned one segment with `next_offset=1`. Both `😀` and U+0002 returned `lines=[]`, `offset=0`, and `next_offset=0`. Reusing that offset repeats the page.

### The merge gate cannot verify a PR with more than 250 commits

**Medium.** The gate needs the full commit list to check closing keywords. The adapter requires the number of rows to equal the PR's commit count, but it only reads the GitHub endpoint capped at 250 commits. That leaves an otherwise eligible longer PR stuck at `pull_text_unreadable`. [GitHub endpoint limit](https://docs.github.com/en/rest/pulls/pulls#list-commits-on-a-pull-request) · [Commit list check](../src/plotroom/adapters/github/pr_details.py#L86) · [Gate refusal](../src/plotroom/core/merge_gate.py#L889)

**Verification.** A mocked endpoint returned pages of 100, 100, and 50 commits. With a PR detail count of 250 and a matching final head, the fetch succeeded. With a count of 251, it raised `ValueError: incomplete PR commit list` after the same three pages. The gate fixture returned `pull_text_unreadable` when that read was missing.

### The outside-merge audit can miss a check failure that existed at merge time

**Medium.** GitHub can report a failed Check Run and later update the same ID. Plotroom retains the earlier failure, but the historical audit walks only the current Check Run rows. An outside merge can pass audit without an item even though a check was red when it merged. [Outside-merge contract](../docs/features.md#L596) · [Retained failures](../src/plotroom/adapters/github/ci.py#L568) · [Historical check selection](../src/plotroom/core/outside_merge.py#L135)

**Verification.** Replayed Check Run ID 3 with a failure completed 60 seconds before merge and a success that started 10 seconds after merge. With the failed observation in `prior_failures`, the audit returned `passed` under a policy without required names or a minimum. It returned `checks_unfinished` when that check was required. Giving the audit the earlier failure as its current row returned the expected `checks_failed`.

### The outside-merge audit can count one check twice toward the configured minimum

**Medium.** A Check Run called `Test` and a legacy commit status called `test` collapse to one check in the live gate. The historical audit counts both, so it can pass an outside merge that fell below `min_checks`. [Historical counting](../src/plotroom/core/outside_merge.py#L174) · [Live case-insensitive deduplication](../src/plotroom/core/merge_gate.py#L398)

**Verification.** Supplied one passing Check Run and one passing legacy status with those names to both evaluations, with `min_checks=2`. The live gate reported `checks_below_minimum` and counted one check. The outside-merge audit returned `passed`.

### The GitHub Issues mirror offers a blocked BMad ticket as ready

**Medium.** The mirror advertises blocked backlog work as eligible for assignment. BMad's publisher preserves `blocked_at` in the issue body, but the Issues adapter reads only the refinement flag from that metadata. The same blocked work disappears from BMad's own ready list. [Readiness contract](initiative-orchestration-control-plane/tickets/epic-one-inbox/tickets/story-work-items-from-github-issues.md#L19) · [Issues readiness parser](../src/plotroom/adapters/work_items_github_issues.py#L146) · [BMad readiness check](../_bmad/method/scripts/tickets.py#L591)

**Verification.** Used equivalent synthetic ticket and issue data with a backlog state, no dependencies, and `blocked_at: 2026-12-10`. Bundled `tickets.py next --synced` returned an empty ready list and showed ticket 1 as blocked. `GitHubIssuesWorkItems.ready_items()` returned ticket 1 as ready.

### A branch-pattern lane can be told its own PR overlaps its claim

**Medium.** The merge gate and session binding recognize a PR branch that matches a lane's `branch_pattern`. PR intake and claim-overlap reconciliation use an exact-branch lookup. Before the lane binds to the PR's exact branch, the ledger can omit the lane from the PR-opened event and tell the orchestrator the lane's own PR conflicts with its claim. [Pattern ownership](../src/plotroom/core/merge_lane.py#L17) · [Exact-only lookup](../src/plotroom/adapters/store_sqlite/lanes_sql.py#L77) · [PR event attribution](../src/plotroom/core/github.py#L444) · [Overlap classification](../src/plotroom/core/pull_overlaps.py#L60)

**Verification.** In a temporary SQLite ledger, started a lane at `topic/initial` with pattern `topic/*` and claimed `src/**`. Polled PR 1 on `topic/new` and PR 2 on `other/branch`, both touching `src/api.py`. The canonical branch matcher returned true for PR 1. Its `github.pr_opened` event had `lane_id=None` and the board opened overlap items for both PRs. Only PR 2 should conflict.

### A retargeted PR can keep a claim-overlap warning from its old diff

**Medium.** Retargeting a PR can replace its diff while leaving its head SHA intact. Overlap reconciliation accepts cached file lists with the matching head even when the pull revision's timestamp has changed. The old warning can persist while the new file list is unavailable. The adjacent confirmed-file lookup checks both revision and timestamp. [Revision-aware file lookup](../src/plotroom/core/pull_overlaps.py#L36) · [Head-only overlap lookup](../src/plotroom/core/pull_overlaps.py#L60) · [Same-head projection update](../src/plotroom/core/github.py#L434)

**Verification.** Seeded an unrelated PR touching a claimed path and confirmed its overlap in SQLite. Committed a new pull-list observation with the same head and a later `updated_at`, the same change to the projected pull that a retarget produces. The cached diff retained the old timestamp and the board continued showing the conflict.

### A current-schema SQLite ledger can report ready with an unreadable table

**Medium.** Startup checks the migration table and what the opening snapshot reads. A corrupt page in another table can escape those checks. The daemon gives an orchestrator a ready project, then fails when it reads the affected data. [Readiness contract](../docs/running.md#L450) · [Current-schema integrity check](../src/plotroom/adapters/store_sqlite/migrate.py#L181) · [Startup read](../src/plotroom/app/serve.py#L580)

**Verification.** After migrating and closing a disposable ledger, damaged the first byte of the root page for the unused `decisions` table. A full `PRAGMA quick_check(1)` reported a b-tree error, while the migration-table check returned `ok`. The local daemon returned HTTP 200 with `status=ready` at `/readyz/demo`. Its decisions read raised `database disk image is malformed`.

### Helm passes invalid project lists that prevent server startup

**Medium.** The chart's schema omits `projects`, and the template renders each entry as a daemon configuration table. Invalid overrides can pass strict Helm validation and produce a configuration the server always refuses. [Values schema](../deploy/helm/values.schema.json#L3) · [Config template](../deploy/helm/templates/config.yaml#L45)

**Verification.** Ran `helm lint --strict` and `helm template` with each of `projects=["fixture","fixture"]`, `projects=[]`, and `projects=["Fixture"]`. Both Helm commands exited 0 for all three. The locally built 0.7.0 wheel exited 2 on the three rendered configs, citing duplicate tables, missing projects, and the lowercase project name requirement, respectively.

### The quick-start Python selector can leave the daemon unready

**Medium.** A user with an older uv-managed Python 3.14 can follow the main install instructions and still get an SQLite version below Plotroom's runtime floor. The runtime diagnostic tells that user to use a uv-managed Python, which they already have. [Install instructions](../README.md#L65) · [Upgrade command in the alternate path](../README.md#L149) · [Runtime diagnostic](../src/plotroom/app/sqlite_floor.py#L30)

**Verification.** In an isolated uv installation directory containing only managed CPython 3.14.4, installed the local wheel with the quick start's `--python 3.14 --managed-python` selector. It kept SQLite 3.50.4 and returned HTTP 503 at `/readyz/fixture` while the daemon's health endpoint returned 200. The same wheel and config on managed CPython 3.14.10 with SQLite 3.53.1 returned readiness 200.

### Clerk import silently drops open PRs under a valid Markdown heading

**Medium.** The parser detects the optional closing hashes in `## Open PRs ##` for ambiguity checking. Its import loop recognizes only the heading without closing hashes. If a recognized skip list follows, the command submits the skips and omits all open PR rows. [Import contract](initiative-orchestration-control-plane/tickets/epic-clerk-migration/tickets/story-plotroom-import-loads-the-clerk-s-ledger.md#L19) · [Heading handling](../src/plotroom/app/clerk_import.py#L241) · [Submitted import](../src/plotroom/app/clerk_import.py#L326)

**Verification.** In a copy of the checked-in clerk ledger fixture, changed only `## Open PRs` to `## Open PRs ##`. The original parsed PRs 41, 42, and 43 and skips 44 and 45. The changed fixture parsed an empty PR list and the same two skips without reporting an error.

### The outside-merge audit can pass a PR with a failed legacy commit status

**Medium.** With a CI workflow configured, `controller_merges=false`, and neither `min_checks` nor `required_checks` set, the scheduled poll never selects commit status heads for the outside-merge audit. The audit can treat the missing projection as an absence of commit statuses and record a pass. [Outside-merge contract](../docs/features.md#L604) · [Status head selection](../src/plotroom/adapters/github/details.py#L1168) · [Historical status evaluation](../src/plotroom/core/outside_merge.py#L143)

**Verification.** Ran the scheduled pull and detail polls against a mocked API. Its Check Runs were complete and successful before merge, and its legacy commit status was a pre-merge failure. The status projection was missing and the daemon recorded the outside-merge review as `passed`.

### Trimming a long CI log can discard the actual failure in a post-action step

**Medium.** Failure extraction can identify a post-action failure if the normal steps passed. The streaming log keeper stops looking for failures at the first `Post job cleanup.` marker, so a verbose cleanup can push its own first error out of the retained window. [Log retention contract](../docs/tools.md#L142) · [Cleanup failure extraction](../src/plotroom/core/job_failure.py#L313) · [Streaming cutoff](../src/plotroom/core/log_keeper.py#L195)

**Verification.** Fed a 412,876-byte Actions-style log through the streaming keeper at the actual 256 KiB cap. The full log named `Post Run finalizer` and `fatal finalizer error`. The 262,087-byte retained copy contained routine progress and yielded no failing step. A short control log kept both the step and its error.

### Two lanes can claim the same issue using different supported references

**Medium.** Plotroom recognizes both `#42` and `owner/repository#42` as links to the same GitHub issue. Lane assignment compares the raw reference strings, so the orchestrator can give unfinished work to a second lane without realizing another lane already holds it. [Work-item assignment contract](../docs/tools.md#L5) · [Supported issue references](../docs/features.md#L779) · [Holder lookup](../src/plotroom/adapters/store_sqlite/work_items_sql.py#L11) · [Assignment check](../src/plotroom/core/lanes.py#L282)

**Verification.** In a SQLite fixture for `sample/project`, started an unfinished lane holding `#42`. Starting a second lane with `#42` was refused as expected. Starting a distinct lane with `sample/project#42` succeeded, even though both references resolve to issue 42 in the same project.

### A goal still counts a finished lane as the issue's active owner

**Medium.** A merged lane with a complete checklist releases its work items before archival. Goal evaluation still links issues to every nonarchived lane that once held the reference, so a goal can report completion using an obsolete owner. [Work release contract](../docs/tools.md#L5) · [Goal ownership contract](../docs/features.md#L779) · [Goal projection](../src/plotroom/core/goal_projection.py#L104)

**Verification.** Started a lane holding `#42`, attached an explicit empty checklist, and projected its PR merge. Successfully reassigned `#42` to a new lane. Separate goals testing each lane's ownership of issue 42 both returned `done: true`. Only the new lane holds the item.

### A deploy freeze can strand a fixture branch update after unfreeze

**Medium, fixture automatic-update mode.** When a deploy freeze lands between authorization and submission, Plotroom correctly records that it sent nothing. After unfreeze, the same eligible action cannot obtain a new authorization for the unchanged PR and main SHAs. It stays queued without submitting an update. [Authorization key](../src/plotroom/core/branch_updates.py#L105) · [Retry preparation](../src/plotroom/app/runtime.py#L265) · [Freeze before submission](../src/plotroom/app/runtime.py#L324)

**Verification.** Extended the existing SQLite freeze-interleaving fixture. Triggered freeze after authorization and observed a decline with `sent: false` and zero provider calls. Unfroze with both SHAs unchanged. The gate again returned `stale_ci`, but two subsequent action rounds reported no work, the action remained pending, and the fixture provider still had zero calls.

### Checklist reminders keep the previous recipient after a configuration change

**Low.** A reminder already routed to the orchestrator stays there if the named owner becomes a configured worker. Reconciliation checks the publication interval before reevaluating the recipient. The worker can miss the reminder until the next daily publication. [Reminder routing contract](../docs/features.md#L724) · [Publication and recipient selection](../src/plotroom/core/checklist_reminders.py#L35)

**Verification.** Opened a 24-hour checklist reminder for an owner that was absent from worker config. The orchestrator received `item_14`. Restarted over the same SQLite ledger with the owner configured, then ran a tick. The worker inbox was empty and `item_14` still belonged to the orchestrator. A tick after the next publication interval produced `item_20` for the worker.

### An unknown home directory in daemon configuration causes a traceback

**Low.** The daemon's config loader handles ordinary invalid settings with a structured diagnostic and exit 2. A mistyped `~username` in `data_dir` or `backup_dir` raises an uncaught `RuntimeError` during path expansion. [Path expansion](../src/plotroom/app/config.py#L226) · [Data directory helper](../src/plotroom/app/config.py#L311) · [CLI error handling](../src/plotroom/app/cli.py#L255)

**Verification.** Ran the installed `plotroom serve` with a local fixture config. Setting either field to a path beginning with an unknown home name such as `~plotroom-nonexistent-user/` produced a Python traceback and exit 1.

### A merge webhook leaves the outside-merge audit waiting for the scheduled poll

**Low.** The normal poll refreshes commit statuses for merged PRs pending an audit. A targeted PR poll triggered by a webhook reads commit statuses only for open PRs. The audit can wait for the next normal cycle even after the merge webhook refreshes the correct PR and Check Runs. [Webhook refresh contract](../docs/features.md#L148) · [Normal status selection](../src/plotroom/adapters/github/details.py#L1168) · [Targeted selection](../src/plotroom/adapters/github/details.py#L2107)

**Verification.** Ran the daemon against a mocked GitHub API, then invoked the targeted PR read on a just-merged PR awaiting review. The mock saw a Check Runs request and no commit status request. The review remained pending and produced zero `core.merge_reviewed` events. The next scheduled cycle cleared the pending review and emitted one event.

### A Node test failure annotation loses its structured test identity

**Low.** Plotroom corroborates a bare GitHub annotation title with a logged failing test only if the log supplies a pytest-style `path::test` ID. The Node spec parser provides the same file and test name in a different format, so a corroborated Node failure is treated as an unstructured annotation. [Matching contract](../docs/tools.md#L115) · [Log identity matching](../src/plotroom/core/main_red.py#L155) · [Classification](../src/plotroom/core/main_red.py#L187)

**Verification.** The checked-in Node spec log supplied `math.test.js:11:3 › multiplies two numbers`. A failure annotation with path `math.test.js` and title `multiplies two numbers` produced an `annotations` row and no structured `tests` row. The original identity remained in the fallback log output.

### Node spec logs lose failing test IDs when the file path contains spaces

**Low.** Node's spec reporter emits the path unquoted. Plotroom's `test at` parser expects a single run of non-whitespace characters, so it drops the test ID when a directory or file name contains a space. [Location expression](../src/plotroom/core/job_failure.py#L59) · [Node test extraction](../src/plotroom/core/job_failure.py#L225)

**Verification.** Ran a failing test with Node 26 using `node --test --test-reporter spec`. With the filename `test sample.mjs`, Node printed a `test at …/test sample.mjs:2:1` location and `locate_failure(...).tests` was empty. Renaming the same file to `test_sample.mjs` yielded one test ID.

### A pytest parameter containing a spaced hyphen is truncated in CI evidence

**Low.** The pytest summary parser interprets the first ` - ` as the start of an error message, including when that text is inside a bracketed parameter ID. The displayed test ID cannot identify the failing parametrized test. [Summary pattern](../src/plotroom/core/job_failure.py#L84) · [Extracted ID collection](../src/plotroom/core/job_failure.py#L347)

**Verification.** A real pytest failure with parameter ID `input - output` printed `FAILED …/test_case.py::test_case[input - output]`. Plotroom's parsed identity ended at `test_case[input`.

### Goal syntax errors report the wrong location with CR-only line endings

**Low.** The goal parser accepts carriage returns as whitespace. Its error formatter counts only line feeds, so it can point the operator to the wrong line and column. [Position formatter](../src/plotroom/core/goal_language.py#L23) · [Whitespace scanner](../src/plotroom/core/goal_language.py#L46)

**Verification.** Used `every issue where state=open` followed by `satisfies state=pending`. With CR as the line separator, the error reported line 1, column 46. LF and CRLF produced line 2, column 17, at the same `pending` token.

### The log documentation promises omission ranges that tail-only logs do not show

**Low, documentation.** The tool guide says the log marks the full-log range wherever it leaves lines out. The implementation and its regression tests deliberately omit that range when the failing step fits entirely in the tail. Operators get the `truncated` flag and total bytes, but have no starting line number for the retained text. [Tool guide](../docs/tools.md#L142) · [Tail-only behavior](../src/plotroom/core/log_keeper.py#L137) · [Explicit regression assertion](../tests/test_runner_failure_logs.py#L295)

**Verification.** Sent a 350,060-byte synthetic build log with the failure near the end through the 256 KiB keeper and paged the resulting text. The page started at original line 881. There was no `##[plotroom]` omission marker.

## Verification coverage

The audit covered GitHub ingestion and merge evidence, CI log retention and rendering, SQLite recovery, work-item and lane ownership, CLI import, Helm and Compose setup, triggers and message delivery, search, goals, and checklists. The probes used temporary ledgers, synthetic data, or mocked providers. The Helm Service finding uses the rendered chart, local HTTP readiness results, and Kubernetes' documented routing behavior.

The full local suite passed on CPython 3.14.10 and 3.15.2 using `python -m pytest -q -n 6 --dist worksteal` in locked uv environments. Both runs passed 3,353 tests. Python 3.14.10 finished in 115.91 seconds. Python 3.15.2 finished in 128.50 seconds with one `linecache` deprecation warning from an acceptance test. Ruff checks and formatting, Pyright, the dependency boundary check, strict lint of the default Helm chart, and package builds also passed.

The final passes over trigger and outbox recovery, issue projections, JUnit retention, and brief edge cases found no additional confirmed defects.
