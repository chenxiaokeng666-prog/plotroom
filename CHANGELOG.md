# Changelog

## 0.8.0 (2026-12-11)

## What's Changed
* chore(deps): bump astral-sh/setup-uv from 10.4.0 to 10.4.2 in the actions-compatible group by @dependabot[bot] in https://github.com/mgd43b/plotroom/pull/433
* docs: record epic 2 retrospective and verdict by @mgd43b in https://github.com/mgd43b/plotroom/pull/435
* docs: sync ticket tree with closed issues and draft two tickets by @mgd43b in https://github.com/mgd43b/plotroom/pull/436
* docs: design signed GitHub webhook polling by @mgd43b in https://github.com/mgd43b/plotroom/pull/440
* fix: add a version flag and reuse cached recovery annotations by @mgd43b in https://github.com/mgd43b/plotroom/pull/441
* docs: draft four merge-gate bugs from the 0.7.0 trial by @mgd43b in https://github.com/mgd43b/plotroom/pull/443
* fix: name why the merge gate cannot judge checks or overlap yet by @mgd43b in https://github.com/mgd43b/plotroom/pull/448
* docs: record epic 2 live Codex and App renewal witnesses on kind by @mgd43b in https://github.com/mgd43b/plotroom/pull/442
* feat: wake GitHub polling from signed webhooks by @mgd43b in https://github.com/mgd43b/plotroom/pull/449
* fix: keep scheduled work running and readiness honest in the daemon and chart by @mgd43b in https://github.com/mgd43b/plotroom/pull/477
* fix: read every commit of a long PR, judge outside merges as the gate does, resume frozen branch updates by @mgd43b in https://github.com/mgd43b/plotroom/pull/478
* fix: page every CI log, keep post-step failures and whole test ids; lanes, goals and config agree by @mgd43b in https://github.com/mgd43b/plotroom/pull/479


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.7.0...v0.8.0

## 0.7.0 (2026-12-06)

## What's Changed
* docs: clarify worker and merge gate behavior and sync backlog by @mgd43b in https://github.com/mgd43b/plotroom/pull/429
* fix: report Actions step names on red main by @mgd43b in https://github.com/mgd43b/plotroom/pull/430
* feat: remind owners and move post-merge steps by @mgd43b in https://github.com/mgd43b/plotroom/pull/431


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.6.0...v0.7.0

## 0.6.0 (2026-12-06)

## What's Changed
* feat: improve orchestrator board workflows by @mgd43b in https://github.com/mgd43b/plotroom/pull/427


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.5.2...v0.6.0

## 0.5.2 (2026-12-05)

## What's Changed
* fix: end JUnit lookups on heads no pull request reads again by @mgd43b in https://github.com/mgd43b/plotroom/pull/420


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.5.1...v0.5.2

## 0.5.1 (2026-12-05)

## What's Changed
* fix: drain merged PRs held for JUnit reads in a bounded number of polls by @mgd43b in https://github.com/mgd43b/plotroom/pull/417


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.5.0...v0.5.1

## 0.5.0 (2026-12-05)

## What's Changed
* fix: separate main CI evidence age from dispatch grace by @mgd43b in https://github.com/mgd43b/plotroom/pull/406
* feat: lane binding, checklist ids and live merge, item release, kind filters, gate CLI and roll-ups by @mgd43b in https://github.com/mgd43b/plotroom/pull/415


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.4.4...v0.5.0

## 0.4.4 (2026-12-05)

## What's Changed
* fix: finalize missing JUnit reports on completed attempts by @mgd43b in https://github.com/mgd43b/plotroom/pull/399
* fix: wait for main CI dispatch before merging by @mgd43b in https://github.com/mgd43b/plotroom/pull/401
* fix: bound each JUnit read and keep a check's verified job across polls by @mgd43b in https://github.com/mgd43b/plotroom/pull/403
* fix: deduplicate same-head flake candidates by @mgd43b in https://github.com/mgd43b/plotroom/pull/400


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.4.3...v0.4.4

## 0.4.3 (2026-12-05)

## What's Changed
* fix: read a re-run check's JUnit from its own job and attempt by @mgd43b in https://github.com/mgd43b/plotroom/pull/394


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.4.2...v0.4.3

## 0.4.2 (2026-12-05)

## What's Changed
* fix: explain CI log refusals for owned pull requests by @mgd43b in https://github.com/mgd43b/plotroom/pull/390
* fix: let desktop sessions name their lane worktrees by @mgd43b in https://github.com/mgd43b/plotroom/pull/391


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.4.1...v0.4.2

## 0.4.1 (2026-12-04)

## What's Changed
* fix: defects found in the 0.4.0 trial by @mgd43b in https://github.com/mgd43b/plotroom/pull/386


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.4.0...v0.4.1

## 0.4.0 (2026-12-04)

## What's Changed
* docs: file the CI test job's time-limit gap (#373) by @mgd43b in https://github.com/mgd43b/plotroom/pull/374
* docs: file per-session lane identity under a shared worker token (#375) by @mgd43b in https://github.com/mgd43b/plotroom/pull/376
* fix: get the CI test job well under its time limit by @mgd43b in https://github.com/mgd43b/plotroom/pull/378
* feat: bind a lane session to its lane from its worktree, under one worker token by @mgd43b in https://github.com/mgd43b/plotroom/pull/379
* fix: index a worker's open lanes and replay its unassigned Desktop reports by @mgd43b in https://github.com/mgd43b/plotroom/pull/380


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.3.2...v0.4.0

## 0.3.2 (2026-12-04)

## What's Changed
* docs: file the shared GitHub rate-limit gap (#355) by @mgd43b in https://github.com/mgd43b/plotroom/pull/356
* docs: file the job-log retention gap (#353) by @mgd43b in https://github.com/mgd43b/plotroom/pull/354
* docs: record #349 done, verified on 0.3.1 by @mgd43b in https://github.com/mgd43b/plotroom/pull/360
* docs: file five findings from the 0.3.1 trial (#364-#368) by @mgd43b in https://github.com/mgd43b/plotroom/pull/369
* fix: delete unreachable kept job logs, and give each verdict input its age by @mgd43b in https://github.com/mgd43b/plotroom/pull/370
* fix: keep a checklist through a default-branch merge, and accept a confirmed head by @mgd43b in https://github.com/mgd43b/plotroom/pull/372
* fix: count failed jobs in a canceled main run, and report a failing main read by @mgd43b in https://github.com/mgd43b/plotroom/pull/371


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.3.1...v0.3.2

## 0.3.1 (2026-12-03)

## What's Changed
* Keep a floor under the shared GitHub rate limit by @mgd43b in https://github.com/mgd43b/plotroom/pull/357
* test: cover on-demand reads against the rate floor by @mgd43b in https://github.com/mgd43b/plotroom/pull/358


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.3.0...v0.3.1

## 0.3.0 (2026-12-03)

## What's Changed
* chore(deps): bump python from 3.14-slim-trixie to 3.15-slim-trixie in the docker-base group across 1 directory by @dependabot[bot] in https://github.com/mgd43b/plotroom/pull/320
* docs: file the update-behind gap for Dependabot PRs (#344) by @mgd43b in https://github.com/mgd43b/plotroom/pull/345
* fix(update-behind): ask Dependabot to rebase instead of updating its branch by @mgd43b in https://github.com/mgd43b/plotroom/pull/346
* docs: record #338 done, verified on #320 by @mgd43b in https://github.com/mgd43b/plotroom/pull/347
* feat: a worker reads the CI state and failing-job logs of its own PRs by @mgd43b in https://github.com/mgd43b/plotroom/pull/351
* docs: file two trial feature requests (#348, #349) by @mgd43b in https://github.com/mgd43b/plotroom/pull/350
* feat(tokens): bind a token to one working directory by @mgd43b in https://github.com/mgd43b/plotroom/pull/352
* docs: record #329 done by @mgd43b in https://github.com/mgd43b/plotroom/pull/341

## New Contributors
* @dependabot[bot] made their first contribution in https://github.com/mgd43b/plotroom/pull/320

**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.2.5...v0.3.0

## 0.2.5 (2026-12-03)

## What's Changed
* docs: record the 0.2.4 live check (#332 done; #305, #306 still open) by @mgd43b in https://github.com/mgd43b/plotroom/pull/336
* docs: file the merge gate's Dependabot gap (#338) by @mgd43b in https://github.com/mgd43b/plotroom/pull/339
* test: hold the daemon and timing tests steady on a loaded machine by @mgd43b in https://github.com/mgd43b/plotroom/pull/335
* fix: find node:test and Playwright failures, and keep the log around the first one by @mgd43b in https://github.com/mgd43b/plotroom/pull/340
* fix: let a Dependabot version bump pass the merge gate by @mgd43b in https://github.com/mgd43b/plotroom/pull/342


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.2.4...v0.2.5

## 0.2.4 (2026-12-02)

## What's Changed
* fix: count only real tests among failure annotations by @mgd43b in https://github.com/mgd43b/plotroom/pull/333
* docs: file two backlog bugs from #328 (#329, #332) by @mgd43b in https://github.com/mgd43b/plotroom/pull/330


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.2.3...v0.2.4

## 0.2.3 (2026-12-02)

## What's Changed
* docs: file the start-up flap from the 0.2.2 trial (#326) by @mgd43b in https://github.com/mgd43b/plotroom/pull/327
* fix: find the failure in real Actions logs; hold merge_gate steady from start-up by @mgd43b in https://github.com/mgd43b/plotroom/pull/328


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.2.2...v0.2.3

## 0.2.2 (2026-12-02)

## What's Changed
* docs: record #312, #315 and #316 done after 0.2.1 by @mgd43b in https://github.com/mgd43b/plotroom/pull/321
* docs: file the deployment-status warning flood (#323) by @mgd43b in https://github.com/mgd43b/plotroom/pull/324


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.2.1...v0.2.2

## 0.2.1 (2026-12-02)

## What's Changed
* docs: file the plain Release Please redesign (#312) by @mgd43b in https://github.com/mgd43b/plotroom/pull/313
* ci: release with plain Release Please, publish when its PR merges by @mgd43b in https://github.com/mgd43b/plotroom/pull/314
* docs: file the 0.2.0 trial findings (#315, #316) by @mgd43b in https://github.com/mgd43b/plotroom/pull/317
* fix: hold the poll cadence so merge_gate stops flapping; honor ignore_checks for same-head retries by @mgd43b in https://github.com/mgd43b/plotroom/pull/319


**Full Changelog**: https://github.com/mgd43b/plotroom/compare/v0.2.0...v0.2.1

## [0.2.0](https://github.com/mgd43b/plotroom/compare/v0.1.2...v0.2.0) (2026-12-01)

Fixes from a second trial on a real repository, aimed at running Plotroom beside a human-run clerk: red-main reports that say why main is red, a merge gate that is current after a restart, clearer refusals, and the setup docs. The release workflow itself now merges and finalizes releases without manual steps.

### Features

* `plotroom connect --help` now lists `--existing-local`, the option clerks and workers should use to reach an already-running daemon ([#283](https://github.com/mgd43b/plotroom/issues/283)).
* `ci_log` can open a kept job log at the failing step instead of the first page ([#306](https://github.com/mgd43b/plotroom/issues/306)).

### Bug Fixes

* Red-main reports start each job's excerpt at its failing step and first error, not at GitHub Actions' post-job cleanup, find failures in post-action hooks, keep spaced pytest ids whole, and name a root-cause job when the logs show one ([#305](https://github.com/mgd43b/plotroom/issues/305), [#306](https://github.com/mgd43b/plotroom/issues/306)).
* After a restart, the merge gate reconciles every PR row before answering, and the merge-record backfill fills older merged PRs in bounded batches ([#307](https://github.com/mgd43b/plotroom/issues/307)).
* A `lane_ready` refusal names the head the projection holds for that PR and when it last polled, and says the projection is behind only when a fresh read confirms the given head ([#308](https://github.com/mgd43b/plotroom/issues/308)).

### Repository and release process

* Merge gate lets a Release Please PR that changes only the version files and changelog through without a Kody review, and holds other merges while a release is waiting to finalize ([#299](https://github.com/mgd43b/plotroom/issues/299), [#300](https://github.com/mgd43b/plotroom/issues/300)).
* The PyPI publish step waits, with a bounded backoff, for PyPI to list the uploaded files before verifying them ([#301](https://github.com/mgd43b/plotroom/issues/301)).

### Documentation

* Setup and client docs from both trials: which GitHub token a private repository needs, a copy-paste Codex configuration, the local token file, watchers, the first poll, and how flake candidates treat CI policy jobs ([#283](https://github.com/mgd43b/plotroom/issues/283)).
* The README is brought up to date with 0.1.2.

## [0.1.2](https://github.com/mgd43b/plotroom/compare/v0.1.1...v0.1.2) (2026-12-01)

Follow-ups from a trial of 0.1.1 as a clerk replacement on a real repository: the GitHub projection and merge gate behave on large private repositories, and Plotroom now records what a clerk's ledger needs.

### Features

* **Merge records.** Each observed merge records its merge commit, merge time, the merger and whether GitHub auto-merge was armed ([#279](https://github.com/mgd43b/plotroom/issues/279), [#290](https://github.com/mgd43b/plotroom/pull/290)).
* **`prs`.** One call lists the project's PRs with head, branch, state, merge state, labels, merge details and owning lane ([#280](https://github.com/mgd43b/plotroom/issues/280)).
* **Red-main reports.** When main's latest CI run goes red, the orchestrator gets one item naming the failing jobs and tests with short log excerpts, and `ci_log` reads the kept job logs ([#281](https://github.com/mgd43b/plotroom/issues/281)).
* **Lane merge notices.** A lane's worker is told once, over its configured route, when its PR merges ([#282](https://github.com/mgd43b/plotroom/issues/282)).
* **Secret-manager references.** The GitHub credential can be named by a reference (`op://` first) that the daemon resolves, so no token sits in the environment or a plain file ([#274](https://github.com/mgd43b/plotroom/issues/274)).

### Bug Fixes

* A GitHub read the credential is refused now logs its endpoint and status, shows in `snapshot()`, and gives `merge_gate` a reason; the GitHub App requests Commit statuses read ([#271](https://github.com/mgd43b/plotroom/issues/271)).
* Recently merged PRs get their merge commit first, and a read that keeps failing stops after bounded attempts ([#272](https://github.com/mgd43b/plotroom/issues/272)).
* The first poll of a busy repository shows its progress and wakes waiters a bounded number of times ([#273](https://github.com/mgd43b/plotroom/issues/273)).
* A PR whose comparison passes GitHub's 300-file compare cap is refused with a reason naming the cap, and the cause is logged ([#275](https://github.com/mgd43b/plotroom/issues/275)).
* A CI policy job configured as ignored is no longer reported as a flake candidate ([#276](https://github.com/mgd43b/plotroom/issues/276)).
* A `merge_refusal` item stays open while its reason holds instead of closing and reopening ([#277](https://github.com/mgd43b/plotroom/issues/277)).
* The epic 2 live witness keeps its archived merge facts current, and accepts a complete merge record outside the merger backfill window ([#291](https://github.com/mgd43b/plotroom/pull/291)).

### Repository

* A required `Merge gate` job accepts a Kody review on any commit of a PR, the branch ruleset is kept in `.github/rulesets/main.json`, and an update-behind workflow keeps auto-merge PRs current with main ([#286](https://github.com/mgd43b/plotroom/issues/286), [#287](https://github.com/mgd43b/plotroom/pull/287)).

### Documentation

* The README is rewritten around the problem Plotroom solves and a real session; operator procedures moved to `docs/` ([#292](https://github.com/mgd43b/plotroom/pull/292)).
* New guides for lane merge notices and secret-manager references, and the public chart smoke and 0.1.1 links were refreshed.

## [0.1.1](https://github.com/mgd43b/plotroom/compare/v0.1.0...v0.1.1) (2026-11-30)


### Features

* add an opt-in atomic branch-update fixture runner ([fa887be](https://github.com/mgd43b/plotroom/commit/fa887beb3080266173492fd9a3bd239938540603)), closes [#67](https://github.com/mgd43b/plotroom/issues/67)
* prepare OCI Helm chart publication ([f318011](https://github.com/mgd43b/plotroom/commit/f318011e4c382759e46a5cae822c517931db9061)), closes [#125](https://github.com/mgd43b/plotroom/issues/125)
* publish native app images as a verified OCI index ([ec6560c](https://github.com/mgd43b/plotroom/commit/ec6560c9fe477f511866e5a4010737cf47a3b3ad))


### Bug Fixes

* preserve definite fixture protection refusals ([546c8e4](https://github.com/mgd43b/plotroom/commit/546c8e4607e2cf99d90902a7946d640f3e760de4))
* preserve native artifact lineage through promotion ([e0bd337](https://github.com/mgd43b/plotroom/commit/e0bd3376cacb78c846396e6e1042e82531948baa))
* preserve the atomic fixture test-merge witness ([3d50b77](https://github.com/mgd43b/plotroom/commit/3d50b7765e0356463a314c1314c9074a1fd34338))
* read scratch protection with scoped contents access ([55ff601](https://github.com/mgd43b/plotroom/commit/55ff6011bfbc832992d41b844ef84ce4bd554595))
* surface unresolved fixture branch update receipts ([913b42d](https://github.com/mgd43b/plotroom/commit/913b42df034435a3898a88ae3131ac949ede7ba4)), closes [#67](https://github.com/mgd43b/plotroom/issues/67)
* tolerate local chart registry startup resets ([c712d47](https://github.com/mgd43b/plotroom/commit/c712d477aba41097d16c7a5f69d41e5ebac692e3))
* verify chart promotion inputs before download ([8b06e22](https://github.com/mgd43b/plotroom/commit/8b06e22c15e708888252ceabe41ceaf339b11f61))
* verify scratch protection before atomic fixture updates ([4e2fbf7](https://github.com/mgd43b/plotroom/commit/4e2fbf73e7d9e3448c2572b68af4f9a3674735af))


### Documentation

* describe the token registry lock witness accurately ([4a2363c](https://github.com/mgd43b/plotroom/commit/4a2363cf9a16eaff876dabe3cd10f5946e0c0416)), closes [#26](https://github.com/mgd43b/plotroom/issues/26)
* distinguish public chart acceptance from the amd64 procedure ([625ebef](https://github.com/mgd43b/plotroom/commit/625ebeff0a85837af37b8173b11b86451b05908c)), closes [#125](https://github.com/mgd43b/plotroom/issues/125)
* link the Helm publication and sweep evidence ([0014036](https://github.com/mgd43b/plotroom/commit/0014036d38aeba72ceea11ca9c1e5643c49c21c6))
* reconcile Helm chart cleanup findings ([f8bbf4f](https://github.com/mgd43b/plotroom/commit/f8bbf4f0b18c7f29cf1af80ebee9d0d8d506561a)), closes [#126](https://github.com/mgd43b/plotroom/issues/126)
* record canonical Epic 1 batch completion ([e2cc9a4](https://github.com/mgd43b/plotroom/commit/e2cc9a4d0685abc76281304291fc5f80be59d126))
* record usage meter timeout verification ([ee70f39](https://github.com/mgd43b/plotroom/commit/ee70f39fd14956d0bcb51a98aba5a279fd8170b8)), closes [#264](https://github.com/mgd43b/plotroom/issues/264)
* record verified Helm sweep completion ([7ff64a5](https://github.com/mgd43b/plotroom/commit/7ff64a566e470c6d04c8ae4d625ec36408dc4fdf)), closes [#126](https://github.com/mgd43b/plotroom/issues/126)
* show Plotroom’s claim overlap workflow ([14d60dd](https://github.com/mgd43b/plotroom/commit/14d60dd81c93ee23e11ee261dea39a06f4ef0969))

## 0.1.0 (2026-11-28)


### Features

* add durable local triggers and action delivery ([e2d8ef7](https://github.com/mgd43b/plotroom/commit/e2d8ef7445ee3d9bf18dbd08586a5f63d456c051))
* add local budget and routing guardrails ([88f4511](https://github.com/mgd43b/plotroom/commit/88f451177894e32f7cb632545bc55c7cfcb61ef5)), closes [#101](https://github.com/mgd43b/plotroom/issues/101) [#103](https://github.com/mgd43b/plotroom/issues/103) [#104](https://github.com/mgd43b/plotroom/issues/104) [#105](https://github.com/mgd43b/plotroom/issues/105)
* add local message search and embedding index ([70a63f4](https://github.com/mgd43b/plotroom/commit/70a63f43cfcf2280ee6a6abb33cabc8c8dc89c8e))
* add local path claims and overlap items ([20169a7](https://github.com/mgd43b/plotroom/commit/20169a7b643fb26157848ef741cd5ba6820b0ce2))
* add the dedicated branch-update fixture runner ([c43a381](https://github.com/mgd43b/plotroom/commit/c43a38177fad66b1659d8495f871fcfa61eb667e)), closes [#67](https://github.com/mgd43b/plotroom/issues/67)
* backfill retained search records ([86cc0c3](https://github.com/mgd43b/plotroom/commit/86cc0c3a2aa0cdd46837df20504bd9ff2232b48e)), closes [#117](https://github.com/mgd43b/plotroom/issues/117)
* build the local MCP orchestration board ([07db711](https://github.com/mgd43b/plotroom/commit/07db7116e332baed3c6b8737f30e9ddba9382767)), closes [#17](https://github.com/mgd43b/plotroom/issues/17) [#18](https://github.com/mgd43b/plotroom/issues/18) [#19](https://github.com/mgd43b/plotroom/issues/19) [#20](https://github.com/mgd43b/plotroom/issues/20) [#21](https://github.com/mgd43b/plotroom/issues/21) [#24](https://github.com/mgd43b/plotroom/issues/24)
* complete local merge controller ([bad206a](https://github.com/mgd43b/plotroom/commit/bad206ac3da5cec03aa436cf920128c87a6b6c54))
* complete local trigger coverage ([852f3a8](https://github.com/mgd43b/plotroom/commit/852f3a8dcd8efd7b2024f28b47cc830ec92966a6))
* connect manual Release Please finalization to publishing ([56e995e](https://github.com/mgd43b/plotroom/commit/56e995e47e6f084fda09475cd0ba1ed05f0d469e)), closes [#25](https://github.com/mgd43b/plotroom/issues/25)
* dispatch durable Switchboard send actions ([afe463b](https://github.com/mgd43b/plotroom/commit/afe463bc58840dfff86021320b1f7b8fd737fe2d)), closes [#41](https://github.com/mgd43b/plotroom/issues/41)
* **gate:** require configured Kodus review evidence ([420c29a](https://github.com/mgd43b/plotroom/commit/420c29a746b19852cd0cb4f878fb4e1b90020f70)), closes [#230](https://github.com/mgd43b/plotroom/issues/230)
* implement the local merge controller ([dfbbe8d](https://github.com/mgd43b/plotroom/commit/dfbbe8d0e2bb2971b85ca508637ba3f3ebc6a4ad)), closes [#63](https://github.com/mgd43b/plotroom/issues/63) [#64](https://github.com/mgd43b/plotroom/issues/64) [#65](https://github.com/mgd43b/plotroom/issues/65) [#66](https://github.com/mgd43b/plotroom/issues/66) [#67](https://github.com/mgd43b/plotroom/issues/67) [#68](https://github.com/mgd43b/plotroom/issues/68)
* import the local clerk templates ([b535414](https://github.com/mgd43b/plotroom/commit/b535414fbc8b22151228c4dd5f85c138500210f0))
* index local search sources ([7310290](https://github.com/mgd43b/plotroom/commit/7310290da1eddf784cff34ddc0116b34c4715115)), closes [#116](https://github.com/mgd43b/plotroom/issues/116)
* ingest Claude reports and wake the local inbox ([de1ffb5](https://github.com/mgd43b/plotroom/commit/de1ffb507681aa2d9429c6d1dfc21a3add9cdeee)), closes [#43](https://github.com/mgd43b/plotroom/issues/43)
* meter OpenRouter usage for dedicated runs ([7c2bd14](https://github.com/mgd43b/plotroom/commit/7c2bd14c9586feec165da6a7ab28d05457616b40)), closes [#102](https://github.com/mgd43b/plotroom/issues/102)
* mount per-project credentials from Helm Secret references ([4f68943](https://github.com/mgd43b/plotroom/commit/4f689436067d17951f424ac83ceaf78caf29d6ba)), closes [#122](https://github.com/mgd43b/plotroom/issues/122)
* persist permanent embedding rejections ([976bc29](https://github.com/mgd43b/plotroom/commit/976bc2958e57ebbdb4b693968cd6478ddc4cf889)), closes [#171](https://github.com/mgd43b/plotroom/issues/171)
* poll GitHub pull requests with local credentials ([1749cb7](https://github.com/mgd43b/plotroom/commit/1749cb7171f60fd14e15bd02d4fb30427d126fa6)), closes [#29](https://github.com/mgd43b/plotroom/issues/29)
* project GitHub reads and work items ([ff27214](https://github.com/mgd43b/plotroom/commit/ff272146263e40a866beb4d95a704a676c7fff4f))
* rank local search by meaning ([db27092](https://github.com/mgd43b/plotroom/commit/db27092f0b8185458c32f7477f4593375831feb7)), closes [#118](https://github.com/mgd43b/plotroom/issues/118)
* read explicitly bound local Claude Desktop sessions ([10881fe](https://github.com/mgd43b/plotroom/commit/10881fe4d5ae596bc10fc1e2dc43aeeb9a76a126)), closes [#44](https://github.com/mgd43b/plotroom/issues/44)
* read job-attributed JUnit flake evidence ([7adcfc2](https://github.com/mgd43b/plotroom/commit/7adcfc22b6f8d49ad45b16f19ce50b3876b16ae4)), closes [#65](https://github.com/mgd43b/plotroom/issues/65)
* receive and acknowledge local Switchboard mail ([af28da0](https://github.com/mgd43b/plotroom/commit/af28da0ede39ff4730d2b53bf74abac9e6717bbe)), closes [#30](https://github.com/mgd43b/plotroom/issues/30)
* recover bounded local search writes ([f3bedbe](https://github.com/mgd43b/plotroom/commit/f3bedbea5b48ad489332a01ab2d53cd9f81ae3a9)), closes [#172](https://github.com/mgd43b/plotroom/issues/172)
* render local lane briefs from ticket and claim facts ([809aead](https://github.com/mgd43b/plotroom/commit/809aeadcff460398ff3b9998fbe1fb015d7cd8b7)), closes [#95](https://github.com/mgd43b/plotroom/issues/95)
* resume GitHub PR polling and project state changes ([30c052a](https://github.com/mgd43b/plotroom/commit/30c052a033dd56dc112c44fcc1ada8056748bf67)), closes [#32](https://github.com/mgd43b/plotroom/issues/32)
* scope MCP access with project tokens ([df259bd](https://github.com/mgd43b/plotroom/commit/df259bda59dd85cbbfe89777c158a18964df8f0a)), closes [#16](https://github.com/mgd43b/plotroom/issues/16)
* support GitHub App installation credentials ([fc5d748](https://github.com/mgd43b/plotroom/commit/fc5d748a7ddfc25adff39d3fa8638d1bc45fcae3)), closes [#39](https://github.com/mgd43b/plotroom/issues/39)
* track post-merge checklists and archive proposals ([2f2b49e](https://github.com/mgd43b/plotroom/commit/2f2b49e061afb77f7cd8ca45163eebd4f54f3715)), closes [#96](https://github.com/mgd43b/plotroom/issues/96) [#97](https://github.com/mgd43b/plotroom/issues/97) [#98](https://github.com/mgd43b/plotroom/issues/98) [#99](https://github.com/mgd43b/plotroom/issues/99) [#100](https://github.com/mgd43b/plotroom/issues/100)


### Bug Fixes

* address automatic Epic 5 review feedback ([11bdf4d](https://github.com/mgd43b/plotroom/commit/11bdf4dc2c5c2d208df57914c82407c035e8dd64))
* address automatic review feedback for local inbox adapters ([2657ee5](https://github.com/mgd43b/plotroom/commit/2657ee5ec8103c9b994baa00cb9a80928208d2c7))
* address local claims and overlap review findings ([74ec2c0](https://github.com/mgd43b/plotroom/commit/74ec2c0697a2e9fa53d0203551e61bbcf128453d))
* address local inbox batch review findings ([34360e0](https://github.com/mgd43b/plotroom/commit/34360e0f16ef205c0042fd3ba844b69f9160cb1f))
* address opening GitHub projection review ([d777253](https://github.com/mgd43b/plotroom/commit/d77725319ac821786bf904f67f8b0a8e27d28fe0))
* bind fixture branch updates to durable receipts ([3381f7a](https://github.com/mgd43b/plotroom/commit/3381f7a5e1f4265a751ec4695d17cf5d90c69be9)), closes [#67](https://github.com/mgd43b/plotroom/issues/67)
* bound artifact polling and require confirmed test recovery ([f0f6dc7](https://github.com/mgd43b/plotroom/commit/f0f6dc7e6b09b3cca680899ddc2ed68ca66662de))
* bound the lock owner probe to regular files ([c0c9897](https://github.com/mgd43b/plotroom/commit/c0c98971cf08c157d7bece86d964664a5c48b6b8)), closes [#130](https://github.com/mgd43b/plotroom/issues/130)
* bound trigger nesting before copying arguments ([dd24411](https://github.com/mgd43b/plotroom/commit/dd24411391fc83ca8497647dcef27fdb3613db43))
* **clerk:** require completed Kody review evidence ([7fad082](https://github.com/mgd43b/plotroom/commit/7fad082ed4166d2406090a02510626a7f021a2f3)), closes [#141](https://github.com/mgd43b/plotroom/issues/141)
* **clerk:** verify final CI attempt and review replies ([7d1d75d](https://github.com/mgd43b/plotroom/commit/7d1d75d8b84591672292e129aad4c44b7230c280)), closes [#141](https://github.com/mgd43b/plotroom/issues/141)
* confirm merge pins and batch lane reconciliation ([c3d7433](https://github.com/mgd43b/plotroom/commit/c3d7433f993cfb426620e405c36346e60005b2b7))
* enforce owner dispatch and preserve fixture evidence ([4e1f062](https://github.com/mgd43b/plotroom/commit/4e1f06257d21ed161bee3c5bfbcec10e9f1cbe0e))
* fail closed on pinned provider errors ([71cd4b0](https://github.com/mgd43b/plotroom/commit/71cd4b0c5c1c033123c7855a7c67df73a2762fad))
* finish daemon teardown before replaying SIGTERM ([6f85d87](https://github.com/mgd43b/plotroom/commit/6f85d87501c3461923dcf1fa97f529370c59098a)), closes [#129](https://github.com/mgd43b/plotroom/issues/129)
* guard release preview against main movement ([215c555](https://github.com/mgd43b/plotroom/commit/215c55565d5c2c3fca86cfa9e54a0932c44b0d67)), closes [#25](https://github.com/mgd43b/plotroom/issues/25)
* harden App credential exchange and rejection ([c72c764](https://github.com/mgd43b/plotroom/commit/c72c7644fd3d96379f81f00cd3842719fae7537e))
* harden deployment status pages and run lookups ([3fff469](https://github.com/mgd43b/plotroom/commit/3fff469fe33b1c0bda47e1adb19d115e0379e478))
* hold unresolved recovery and cap JUnit failure records ([bda9297](https://github.com/mgd43b/plotroom/commit/bda9297ad7309832a719cb0a25802927afc23d65))
* identify the observer witness when a stage times out ([044f9fe](https://github.com/mgd43b/plotroom/commit/044f9fe7a842790784db782a7b327a80f95fa2bd))
* ignore incomplete cumulative spend observations ([ca6db78](https://github.com/mgd43b/plotroom/commit/ca6db789f2a6752bb187e10559719e936080c98e)), closes [#102](https://github.com/mgd43b/plotroom/issues/102)
* keep epic acceptance children schedulable ([88cb38b](https://github.com/mgd43b/plotroom/commit/88cb38b86118ad663274cb7fcb4497d8697fac70)), closes [#211](https://github.com/mgd43b/plotroom/issues/211)
* keep fixture recovery separate from write attempts ([13628bb](https://github.com/mgd43b/plotroom/commit/13628bb058d8dc4d9825b043fe6085a59c5f865f))
* keep normalized claims releasable and flag move cycles ([097dcb8](https://github.com/mgd43b/plotroom/commit/097dcb8af693f527db58389226455201b089d8c3))
* order trigger globs by accepted projection writes ([80c005e](https://github.com/mgd43b/plotroom/commit/80c005e5be3d51f939084b19242dd2e8bae0fb77))
* pin main CI and flake evidence to their sources ([4cf4871](https://github.com/mgd43b/plotroom/commit/4cf48717bfbd43da60229bd72be84c860dafd705))
* pin the fixture workflow checkout to the full SHA ([edf0d65](https://github.com/mgd43b/plotroom/commit/edf0d65dfdb5ac2c298fb94970cdec69305dc849))
* preserve check producers and bound action queue scans ([c3d9ab0](https://github.com/mgd43b/plotroom/commit/c3d9ab0ce36f439b86996ca2321b8eddcf46227b))
* preserve checklist and ticket identity through follow-through ([7d8511a](https://github.com/mgd43b/plotroom/commit/7d8511a324a56a475b906d01fea79027b890c05c)), closes [#95](https://github.com/mgd43b/plotroom/issues/95) [#96](https://github.com/mgd43b/plotroom/issues/96) [#97](https://github.com/mgd43b/plotroom/issues/97) [#98](https://github.com/mgd43b/plotroom/issues/98) [#99](https://github.com/mgd43b/plotroom/issues/99) [#100](https://github.com/mgd43b/plotroom/issues/100)
* preserve clerk template and lane boundaries ([eca9cb8](https://github.com/mgd43b/plotroom/commit/eca9cb8315786ce79e9d8f28f4a833c65209074c))
* preserve Ctrl+C during project teardown ([6db27b0](https://github.com/mgd43b/plotroom/commit/6db27b0b3f761a8ac347d81d9ed6bc2a576231a6)), closes [#129](https://github.com/mgd43b/plotroom/issues/129)
* preserve fixture receipts and require complete check evidence ([1760dbd](https://github.com/mgd43b/plotroom/commit/1760dbd8e373e39f68447016dac4cb0b8f98b8f6))
* preserve search excerpts and offload embedding decode ([4787deb](https://github.com/mgd43b/plotroom/commit/4787deb7565aea7c7845cac7b4ca404f85296cd0))
* preserve the fixture call budget and index receipt recovery ([1aa7ef5](https://github.com/mgd43b/plotroom/commit/1aa7ef5f5d79214cf76c83c70ddcce8516801815))
* preserve trigger evidence and deployment progress ([4d33de0](https://github.com/mgd43b/plotroom/commit/4d33de08fdd796f491f5158482e541fd49468dd7))
* preserve unavailable check evidence and fair artifact retries ([9cb2f3d](https://github.com/mgd43b/plotroom/commit/9cb2f3d42e991b72e9e47ab4d123e828b0affc09))
* preserve unresolved flake evidence and rotate artifact reads ([827d848](https://github.com/mgd43b/plotroom/commit/827d848f6d2a83cb2c44cde3dfefe89fc0007a61))
* read the recorded daemon PID without taking the lock ([56a74d8](https://github.com/mgd43b/plotroom/commit/56a74d898af8d4553c2119c6733b8aa8016c53c3)), closes [#130](https://github.com/mgd43b/plotroom/issues/130)
* report invalid embedder Secret file paths ([3bf1d90](https://github.com/mgd43b/plotroom/commit/3bf1d902a5eee25514f4752e985539d945916ca6))
* retain clerk holds and batch lane refresh ([5dfcc5c](https://github.com/mgd43b/plotroom/commit/5dfcc5ca08cd9e5f27cf753f14a691ee56740656))
* retain the recorded attempt on receipt recovery ([13ba5d2](https://github.com/mgd43b/plotroom/commit/13ba5d2fa4b45e6a9fe90087440d3585c39873db))
* route branch update conflict receipts to lane owners ([532df4c](https://github.com/mgd43b/plotroom/commit/532df4ca13b0144b3e017d6300b0cbb3439af411)), closes [#67](https://github.com/mgd43b/plotroom/issues/67)
* scope graceful SIGTERM to standalone serve ([4e58194](https://github.com/mgd43b/plotroom/commit/4e58194f8603ae32a83f4c43bc2fed4fbefa8e56)), closes [#129](https://github.com/mgd43b/plotroom/issues/129)
* serialize budget stop handoff and retire stale stops ([bc27587](https://github.com/mgd43b/plotroom/commit/bc2758785e0581c8d1c765f44b9b7950295c1ccc))
* verify OpenRouter reservations and bound reconciliation ([2f64e18](https://github.com/mgd43b/plotroom/commit/2f64e189245252adc159b90dc4263b49ac4e1153))


### Performance Improvements

* limit brief fetches and checklist completion writes ([92b6a5d](https://github.com/mgd43b/plotroom/commit/92b6a5d7d9c9c9c68c23d501073bc4d838ed906d)), closes [#95](https://github.com/mgd43b/plotroom/issues/95) [#97](https://github.com/mgd43b/plotroom/issues/97) [#99](https://github.com/mgd43b/plotroom/issues/99)


### Documentation

* account for Guardrails review findings ([b665731](https://github.com/mgd43b/plotroom/commit/b665731a6ca87168161fa450c1d0253fa7e72705)), closes [#106](https://github.com/mgd43b/plotroom/issues/106)
* clarify checklist setup and local config path ([5914808](https://github.com/mgd43b/plotroom/commit/5914808f5b8dd56901d9bbc97c50bc37d2613670))
* clarify Plotroom local setup and release status ([78e4ff3](https://github.com/mgd43b/plotroom/commit/78e4ff386ea6e2cbd2a80461f120d6abd0cef904))
* explain Plotroom through its first workflow ([1754f55](https://github.com/mgd43b/plotroom/commit/1754f558855373c7307f963cd1cbda369459d301))
* link local inbox stories to the implementation PR ([8367f35](https://github.com/mgd43b/plotroom/commit/8367f35e54804486609045cbfe36e6b2283a96a6))
* link six GitHub stories to the build PR ([6f029b0](https://github.com/mgd43b/plotroom/commit/6f029b0264f701461d78392ae36927f4cb9d21f9))
* link six trigger plans to the build ([5406ed1](https://github.com/mgd43b/plotroom/commit/5406ed1c7622de81f18e43ad8c0a01f49e9f4413))
* link the Epic 9 build evidence ([f4e388d](https://github.com/mgd43b/plotroom/commit/f4e388de7ffc626d524f2749069f7c87cb3aff17))
* link the four guardrails builds ([d03c35e](https://github.com/mgd43b/plotroom/commit/d03c35e295744a15bb2f7c9e83ae700ec6f6f9ab))
* link the read-only lock owner build ([517b44a](https://github.com/mgd43b/plotroom/commit/517b44a97d3140826a3aa1ebfb9981e2139cd79b)), closes [#130](https://github.com/mgd43b/plotroom/issues/130)
* link the seven merge controller builds ([bd56bc7](https://github.com/mgd43b/plotroom/commit/bd56bc7b8361997ef45fe2cffcc5107b5e3627b0))
* link the six Epic 5 stories to their build PR ([212a2bb](https://github.com/mgd43b/plotroom/commit/212a2bb6bdeba3e3ca1b6790741806be314500f7))
* link the six merge-controller plans to PR 152 ([9a6a2ab](https://github.com/mgd43b/plotroom/commit/9a6a2abe97f472ae59af5e46ac9dce506c254bc0))
* record OpenRouter story completion ([43bd157](https://github.com/mgd43b/plotroom/commit/43bd1570680de4d24479341e7ccaafe8d5375188))
* record the project token story build ([1d5eeae](https://github.com/mgd43b/plotroom/commit/1d5eeaeeb5cc333b06698d8a571c58de51b1eec6)), closes [#16](https://github.com/mgd43b/plotroom/issues/16)
* record the SIGTERM teardown build ([93edfc0](https://github.com/mgd43b/plotroom/commit/93edfc07fb119f11090bcc883316dac0dff6bbaa)), closes [#129](https://github.com/mgd43b/plotroom/issues/129)
* record verified search acceptance ([129480e](https://github.com/mgd43b/plotroom/commit/129480e294ec01f9939e41051b9557c37784e059))
* record verified transport and search reliability ([92ab428](https://github.com/mgd43b/plotroom/commit/92ab4289f23f77889e0e2434c236d0b61eb6dbb3))
* state the image check prerequisite for readiness ([f6beb8f](https://github.com/mgd43b/plotroom/commit/f6beb8f6a7423780c5ee8b27edf0974534051c42))
