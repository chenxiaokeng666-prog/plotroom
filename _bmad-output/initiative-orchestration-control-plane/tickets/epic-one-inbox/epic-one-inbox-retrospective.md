---
epic: epic-one-inbox
date: 2026-12-10
verdict: not-accepted
criteria: declared
headless: true
---

# Epic 2 retrospective

## Epic summary

Reviewed main `40d0f7d5f08a696155962e4f281a43265573d2c6` and the 12 Requirements and nine Done-when lines in [One inbox](epic-one-inbox.md). All 25 native children of [#2][epic] are closed. BMad finds 25 built plans and no unfinished tickets. Two closed issues, [#274][c274] and [#323][c323], still mapped to backlog in the tree. This PR brings their `tracker_status` to `done`, consistent with the [Epic 3 tree](../epic-triggers/tickets/story-claude-lane-outbox-and-its-drain.md). Closure of #46 accepted the integrated suite's limited scope and explicitly kept the three live checks on #2. [#46 scope and owner decision][e46] · [Audited main CI][main]

The audit used the epic, `tickets.toml`, 25 story and plan pairs, the cited [architecture decisions][ad2], Git history, GitHub issue comments and recorded acceptance runs. The diff inventory compared recorded plan baselines with the corresponding implementation merges. Shared baselines use the same range. The #39 plan's baseline belongs to its independent local refresh witness, so the implementation diff uses the [merge's first parent][pr212]. Overlapping ranges and cross-epic batches were attributed by the first-parent PR diffs. Historical session logs were unavailable for process analysis.

### Merges and CI

Each row links the merged implementation and CI on that merge's exact main SHA. Where GitHub has no CI run for the merge SHA, the row names the available runs and their scope. The criterion tables refer to this index by PR number.

| Work | Merged PR and merge SHA | Main CI |
| --- | --- | --- |
| Session-state spike (#31) | [#48](https://github.com/mgd43b/plotroom/pull/48) · `071b3684938251c04105e3ae77bea0ca92bf9d8e` | [CI 45090256977](https://github.com/mgd43b/plotroom/actions/runs/45090256977) |
| Local GitHub and Switchboard adapters, Claude ingest and reader (#29, #30, #32, #41, #43, #44) | [#145](https://github.com/mgd43b/plotroom/pull/145) · `518642b7e89ca29eec8ce4f693f48f85eb966b02` | [CI 45184631398](https://github.com/mgd43b/plotroom/actions/runs/45184631398) |
| GitHub checks, threads, files and labels, issues and mirrors (#33–#38) | [#147](https://github.com/mgd43b/plotroom/pull/147) · `e09371505fef2d84711108c044f7ed7bfe862236` | [CI 45190704163](https://github.com/mgd43b/plotroom/actions/runs/45190704163) |
| GitHub Deployments and owned lane reports (#40) | [#154](https://github.com/mgd43b/plotroom/pull/154) · `65ed0835eeab89276f197f375cc1ebdcd87dfc54` | [CI 45214712018](https://github.com/mgd43b/plotroom/actions/runs/45214712018) |
| Real Desktop reader and ingest evidence (#44) | [#183](https://github.com/mgd43b/plotroom/pull/183) · `217cd36df30086b025934a12bd8e63f117088502` | [CI 45490101083](https://github.com/mgd43b/plotroom/actions/runs/45490101083) |
| Bridge implementation and local kind smoke (#42, #123) | [#185](https://github.com/mgd43b/plotroom/pull/185) · `d21eeea86ce72d80fd8930e1453308b4761de41e` | [CI 45510847317](https://github.com/mgd43b/plotroom/actions/runs/45510847317) |
| Reviewed main for the real local kind Codex witness (#123) | [#187](https://github.com/mgd43b/plotroom/pull/187) · `4e0ce93f666f28304bcdb2c21286322eda6ae7ea` | [CI 45516312100](https://github.com/mgd43b/plotroom/actions/runs/45516312100) |
| Recorded real Codex round trip against the local chart (#123) | [#188](https://github.com/mgd43b/plotroom/pull/188) · `07e70037d9c4743ed2cd4d2fe7d92b03b796b2e0` | [CI 45520794605](https://github.com/mgd43b/plotroom/actions/runs/45520794605) |
| GitHub App credential provider (#39) | [#212](https://github.com/mgd43b/plotroom/pull/212) · `731e07b2c72f06582124eac780a1a4ac6569a9e0` | [CI 45925376913](https://github.com/mgd43b/plotroom/actions/runs/45925376913) |
| Local kind App Secret and initial poll (#122) | [#215](https://github.com/mgd43b/plotroom/pull/215) · `d1904857f3c9b919a1ced078eee4c5e45d9892d5` | [CI 46007832740](https://github.com/mgd43b/plotroom/actions/runs/46007832740) |
| Refactor and spike review sweep (#45) | [#223](https://github.com/mgd43b/plotroom/pull/223) · `481757f70cb489ffd0afc9bf35e041b67de80dfc` | [CI 46041587531](https://github.com/mgd43b/plotroom/actions/runs/46041587531) |
| Local and Compose end-to-end suite (#46) | [#224](https://github.com/mgd43b/plotroom/pull/224) · `65f4dcb2ed7ed8b49a889c7c8408779fbe200348` | [CI 46047142276](https://github.com/mgd43b/plotroom/actions/runs/46047142276) |
| Archived GitHub terminal-fact witness (#46) | [#225](https://github.com/mgd43b/plotroom/pull/225) · `3a521d235f5123de68fd02491bbfc83a039eb081` | [CI 46052245549](https://github.com/mgd43b/plotroom/actions/runs/46052245549) |
| Protected integrated acceptance workflow (#46) | [#229](https://github.com/mgd43b/plotroom/pull/229) · `e39b03555ef69d0bda7cdaefc7f16e99db86abf5` | [CI 46080176126](https://github.com/mgd43b/plotroom/actions/runs/46080176126) |
| Snapshot and PR projection coherence (#235) | [#236](https://github.com/mgd43b/plotroom/pull/236) · `cb8dc6a06001b2d0d0ac9acf06216e8890d7cdc2` | [CI 46115319948](https://github.com/mgd43b/plotroom/actions/runs/46115319948) |
| Archived GitHub replay and protected integration (#46) | [#238](https://github.com/mgd43b/plotroom/pull/238) · `0a60033e3e2807904b943e6c10d81f0699310d19` | [CI 46113612353](https://github.com/mgd43b/plotroom/actions/runs/46113612353) |
| Closure scope and integrated witness record (#46) | [#239](https://github.com/mgd43b/plotroom/pull/239) · `ed1e80c8ea7ea134e61cbea0de6c75322334d43d` | [CI 46122142066](https://github.com/mgd43b/plotroom/actions/runs/46122142066) |
| Refusal reporting, history backfill and poll progress (#271–#273) | [#284](https://github.com/mgd43b/plotroom/pull/284) · `5dff13702e98c202191e1b3b589523da4af4c154` | [CI 46569552572](https://github.com/mgd43b/plotroom/actions/runs/46569552572) |
| Secret-manager resolution (#274) | [#290](https://github.com/mgd43b/plotroom/pull/290) · `81327dc08bbede630f58189c3b7c13c6c6cba078` | [CI 46587687889](https://github.com/mgd43b/plotroom/actions/runs/46587687889) |
| Pinned archive read correction (#279) | [#291](https://github.com/mgd43b/plotroom/pull/291) · `f89b4eb4b951363cc5ff83f228772cb7dd3e9fb6` | [CI 46595331745](https://github.com/mgd43b/plotroom/actions/runs/46595331745) |
| Restart freshness, bounded merge backfill and archive repair (#307) | [#309](https://github.com/mgd43b/plotroom/pull/309) · `a5fd3dbcb1bd912af4561be9d503e9c32435426d` | [CI 46709245003](https://github.com/mgd43b/plotroom/actions/runs/46709245003) |
| Invalid deployment-row warning aggregation (#323) | [#325](https://github.com/mgd43b/plotroom/pull/325) · `6ae0d51c7244bc47b13b4d57cc8f06b7a9f2079f` | No exact-merge CI recorded. [PR CI](https://github.com/mgd43b/plotroom/actions/runs/46927463811) and [subsequent main CI](https://github.com/mgd43b/plotroom/actions/runs/46965553238) passed. |

<details>
<summary>Audited plan and implementation ranges</summary>

Ranges end at the applicable implementation merge. Some end at a shared merge and include unrelated work.
- 2.2 · `10881fe4d5ae596bc10fc1e2dc43aeeb9a76a126..518642b7e89ca29eec8ce4f693f48f85eb966b02`
- 2.7 · `fe1077b741a32c3eb017dc54918902d192c631c9..518642b7e89ca29eec8ce4f693f48f85eb966b02`
- 2.1 · `46ff8ee555c11adaa49fda20f5e89e202336544d..071b3684938251c04105e3ae77bea0ca92bf9d8e`
- 2.14 · `1749cb7171f60fd14e15bd02d4fb30427d126fa6..518642b7e89ca29eec8ce4f693f48f85eb966b02`
- 2.3, 2.4, 2.15, 2.5, 2.10, 2.16 · `518642b7e89ca29eec8ce4f693f48f85eb966b02..e09371505fef2d84711108c044f7ed7bfe862236`
- 2.6 · `1674f67b28ab2c7be2c3f4426c2a0bb7114119e1..731e07b2c72f06582124eac780a1a4ac6569a9e0`
- 2.11 · `3ecf20da2ba64a6e5e2e18f4e41b50db05b3fab0..65ed0835eeab89276f197f375cc1ebdcd87dfc54`
- 2.17 · `af28da0ede39ff4730d2b53bf74abac9e6717bbe..518642b7e89ca29eec8ce4f693f48f85eb966b02`
- 2.8 · `642e286c6dd225f90070c7a52c7137296dc502b8..d21eeea86ce72d80fd8930e1453308b4761de41e`
- 2.9 · `afe463bc58840dfff86021320b1f7b8fd737fe2d..518642b7e89ca29eec8ce4f693f48f85eb966b02`
- 2.18 · `de1ffb507681aa2d9429c6d1dfc21a3add9cdeee..518642b7e89ca29eec8ce4f693f48f85eb966b02`
- 2.12 · `00f87df964b2059c4b5b3f8f27d80d41c9acc503..481757f70cb489ffd0afc9bf35e041b67de80dfc`
- 2.13 · `481757f70cb489ffd0afc9bf35e041b67de80dfc..0a60033e3e2807904b943e6c10d81f0699310d19`
- 2.19 · `c2e8a1bb04d42a1d8d0110450404cbce223d2835..cb8dc6a06001b2d0d0ac9acf06216e8890d7cdc2`
- 2.20 · `fb440a6d8c38583a3b1827376a351e13b2d3003c..5dff13702e98c202191e1b3b589523da4af4c154`
- 2.21 · `6fb40ebd664ac12a5313bdb85793d5096168b22e..5dff13702e98c202191e1b3b589523da4af4c154`
- 2.22 · `dbdfc3065858b284d8d0eb208a5ec8b75a89b89a..5dff13702e98c202191e1b3b589523da4af4c154`
- 2.23 · `933752d97e9ff6b22804891809de936843b9c74b..81327dc08bbede630f58189c3b7c13c6c6cba078`
- 2.24 · `6f1684c0ecab5df6e4e0bacc1d4f5c1370fa0153..a5fd3dbcb1bd912af4561be9d503e9c32435426d`
- 2.25 · `ad2a6603252af9e257472d98892b2a90939424d2..6ae0d51c7244bc47b13b4d57cc8f06b7a9f2079f`

</details>

### Issue closure evidence

- [#31][c31], [#39][c39], [#271][c271], [#272][c272], [#273][c273], [#274][c274], [#307][c307] and [#323][c323] have verification comments. #39's separate local witness ran on `f43bf770150c8346766095b3e32fc0b2d0e6f43c` with [green exact-main CI][app-ci]. The three #284 closure comments cite a later main run, and the index above links CI for #284's own merge.
- [#29][c29], [#33][c33] and [#44][c44] have pre-closure requests. Their later results are recorded in the [tracer][e29], [checks][e33] and [SessionReader][e44] story Notes.
- GitHub returned no comments for [#30][i30], [#32][i32], [#34][i34], [#35][i35], [#36][i36], [#37][i37], [#38][i38], [#40][i40], [#41][i41], [#42][i42], [#43][i43], [#45][i45], [#46][i46] or [#235][i235]. Their closed states are recorded on the issues. Their evidence comes from the linked plans, PRs and runs.

## Findings

- **Typed intake and replay.** The local adapter and bridge use the same Switchboard receipt protocol. The recorded tests exercise interrupted acknowledgment, redelivery with the delivery's own receipt and reuse of a send action key after interruption. Claude ingest and the reader converge on one turn through the session/index and digest matching logged in the reader plan. The commit boundary and lane ownership match AD-2, AD-10 and AD-14. [Architecture][ad10] · [Local adapter tests][switch] · [Compose receipt witness][bridge] · [Real Desktop evidence][e44]
- **One projection and one work-item source.** The protected host run reads the pinned merge, check and thread facts and re-polls them with no additional ledger events. Isolated Compose replays the captured responses. Both work-item readers match their expected ready entries on the same fixture repository, with one source in each configured mirror. GitHub Issues and secret-manager references extend the original source and credential choices in AD-17 and AD-12 through the epic's dated decisions. [AD-12][ad12] · [AD-16][ad16] · [AD-17][ad17] · [Integrated run][integrated] · [Mirror plan and results][p46] · [Epic decisions](epic-one-inbox.md#notes)
- **The archive needs maintenance when polling changes.** The archived witness failed at the #290 merge because its assertions still expected the prior merge-record behavior. #291 updated its pinned reads, and #309 removed a stale dependency on the old time window. Their successful integrated runs are on different commits from the failed run. This is resolved by the recorded witness updates. [Failed #290 integrated run][row290] · [#291 repair][pr291] · [#291 integrated run][row291] · [#307 verification][c307]
- **Published GitHub reads corroborate the fixture evidence.** On December 6 the observer read `prs`, `pr_ci` and the stored gate in a trial on a private consumer repository. The fixture merge also surfaced in the lane snapshot. On December 10, the published 0.7.0 package recorded a new head before the poll caught up, read the merged PR on its lane, and projected separate workflow attempts across a rerun. When this retrospective was first recorded, the December records held no hosted bridge, hosted App renewal or committed deployment pair. The bridge and deployment witnesses were added later on December 10; see [Live witnesses on December 10](#live-witnesses-on-december-10-re-evaluated). [#426 observer][c426] · [#425 merge][c425] · [#368 head][c368] · [#382 lane][c382] · [#384 attempts][c384]

The adversarial, edge-case and verification-gap lenses focused on the projection, read-only mirror, receipt and commit boundary, Claude replay and the deferred live checks. Architecture reconciliation covered the cited boundaries. The audit used recorded behavior and omitted a whole-repository duplication and size review.

## Behavior verification

The evidence includes the November protected runs and the December 6 and 10 published-package closure comments. The integrated runner expressly leaves the three external acceptance rows deferred. The retrospective itself ran no daemon. The December 10 live witnesses below were added afterward, under the owner's ruling that a local kind cluster running the published chart and image counts as hosted. [Runner verdict logic][runner] · [November integrated run][integrated] · [December integrated run][integrated-later]

### Live witnesses on December 10, re-evaluated

On December 10, mgd43b ruled in the Plotroom coordinator chat: "Yes, use kind". A local kind cluster running the published chart and image counts as the hosted instance for R2, R5 and Done-when rows 2 and 5. Earlier, they had approved closing the epic: "Yes, close #2". That approval takes effect only once every declared criterion is met.

The same day, [#440](https://github.com/mgd43b/plotroom/pull/440) added R13 and a tenth Done-when line to the epic: signed GitHub deliveries wake a targeted poll, shown by local replay against the published package. Story 2.26, [#439](https://github.com/mgd43b/plotroom/issues/439), carries them. Both are counted below.

- **Row 7 deployment witness (R9).** Met live on the published 0.7.0 package against `mgd43b/plotroom-test`. One GitHub deployment and one owned lane deploy report each appeared once, and neither duplicated after an extra poll and a daemon restart. The deployment, branch, environment and tokens were then removed. [Comment on #2][c2deploy]
- **Real Codex through the switchboard (R3, R4, R5, R10, R11; rows 2 and 8).** Met on the published package. The participants were the `plotroom==0.7.0` wheel from PyPI, Codex CLI 0.172.0 and Switchboard Relay 0.2.12, with one disposable relay store per run. The daemon ran from the wheel via `uvx`. The bridge and `watch` ran from the same wheel via `uv run --with`, and `watch` ran through a small wrapper around the CLI entry point that reports when its wait is armed. The hosted instance was the published chart 0.1.1 on a fresh kind cluster. Its templates are identical to main's `deploy/helm`, and no later chart is published. It ran `ghcr.io/mgd43b/plotroom:0.7.0` pinned by its index digest `sha256:0b03aadb41d25495b2e878280b9fdc766e34264367dd4122d3443b1177f44c83`, and the pod reported that digest. Details are in [Codex switchboard witness](#codex-switchboard-witness-december-10).
- **Hosted App polling across a token renewal (R2; row 5).** Met on the published chart 0.1.1 and the same digest-pinned 0.7.0 image, on a second fresh kind cluster, against `mgd43b/plotroom-test` with the fixture App from #122 and #215. The pod polled for over an hour without a restart, committed a poll of a new fixture PR after its first installation token had expired, and left no key, JWT or token in its configuration, logs or ledger. Details are in [GitHub App renewal witness](#github-app-renewal-witness-december-10).

#### Codex switchboard witness, December 10

In each run, an orchestrator started lane `witness-lane` for worker `codexw` and set a `message_from` → `send` trigger. The worker's channel address was `codex-witness`. Before Codex sent, a published-package `plotroom watch` was armed on the current cursor. A real Codex CLI session registered as `codex-witness`, sent one message to `plotroom`, waited for the reply and acknowledged it with the reply's receipt. Relay times come from the relay store, on the host's clock. Ledger times are each event's `observed_at`, stamped when it is appended inside the ledger transaction; in the bridge run they are on the hosted pod's clock. The millisecond ordering corroborates, but does not by itself prove, acknowledgment after commit. The proof is in the "Acknowledged only after commit" row.

| Witness | Observation |
| --- | --- |
| Direct, local daemon (no bridge) | The 0.7.0 daemon's own participant claimed relay message 1 at 21:18:54.048Z. It appended one `switchboard.message`, upstream `witness-direct:1`, stamped 21:18:54.053Z, with `lane_id` `witness-lane` and fields `sender` `codex-witness` and `worker` `codexw`. The relay recorded its acknowledgment at 21:18:54.068Z. The armed `watch` exited with one `inbound_message` item for that event, in that lane. The trigger fired once, and its `send` action reached `done` after one attempt. Relay message 2 from `plotroom` carried that action key. Codex claimed it at 21:18:59.442Z and acknowledged it at 21:18:59.451Z (`ack_ok: true`). |
| Bridge inbound, kind-hosted | `plotroom bridge` registered `plotroom` on the relay and was then stopped. Codex's message queued in the relay at 21:25:45.518Z, unclaimed. At 21:25:51Z the hosted ledger cursor was unchanged from the armed cursor and `watch` was still waiting. After the bridge restarted, it claimed the message at 21:25:53.164Z. The hosted ledger recorded one `switchboard.message`, upstream `witness-bridge:1`, stamped 21:25:53.177Z, on `witness-lane`, with the inferred worker, and then the `core.bridge_receive` record. The relay acknowledgment followed at 21:25:53.244Z. `watch` woke on that event's `inbound_message` item. |
| Bridge outbound, kind-hosted | The trigger fired at 21:25:53.190Z. The bridge leased the `send` action, and relay message 2 to `codex-witness` was created at 21:25:53.321Z with the action key. The hosted ledger then recorded `core.action_done` and `core.bridge_done`, and the action stayed `done` after one attempt. Codex claimed the reply at 21:25:53.370Z and acknowledged it at 21:25:53.380Z (`ack_ok: true`). |
| Acknowledged only after commit | In the bridge run, with the bridge stopped, the message stayed unclaimed and the ledger unchanged. After delivery, the hosted ledger holds both the event and its `core.bridge_receive` record. The bridge acknowledges upstream only after `bridge_receive` returns success. The daemon's direct participant (`Switchboard._receive_one`) acknowledges only after its ledger transaction returns. In both runs the relay's acknowledgment time is also later than the event's stamp. |
| Single delivery | Each ledger held exactly one `switchboard.message`. A first bridge attempt was abandoned before its bridge restarted, because of a fault in the witness script, not in Plotroom. Its relay store was discarded, and its message never reached the hosted ledger. |
| Cleanup | All five role tokens issued for the runs (one local, four hosted) were revoked with `--no-local`. `token show` listed none. The hosted server pod restarted 0 times, and its log has no bearer or authorization text. The bridge itself ran on the host. The daemon, bridge, port-forward and kind cluster were stopped or deleted. The live trial on a private consumer repository was not touched. |

#### GitHub App renewal witness, December 10

The kind-hosted instance ran one project polling `mgd43b/plotroom-test` every 60 seconds with the fixture GitHub App from #122 and #215, by client ID and installation ID. The App key went from its file straight into a Kubernetes Secret and reached the pod only as the chart's mounted key file. Times are the ledger's `observed_at` and the pod log's timestamps, both on the pod's clock.

| Witness | Observation |
| --- | --- |
| Visible refusal, then first token | 0.7.0 asks for every read permission it uses, including commit statuses, and the fixture App did not yet hold that one. The mint was refused at 21:48:02Z, and the daemon logged one warning, `Cannot mint a GitHub App installation token`, with no credential text. [Features](https://github.com/mgd43b/plotroom/blob/main/docs/features.md) documents that the owner grants it. mgd43b granted it on the App and the installation, and the same pod recovered without a restart. Its first committed GitHub event was stamped 21:52:03.260Z, and the first full poll recorded 91 events and 18 PRs. |
| Across the renewal | An installation token is valid for one hour, so the first token expired by 22:52:03Z at the latest. Polls kept committing every minute through that point and after it, at 22:53, 22:54 and 22:55. The container started at 21:47:58Z and restarted 0 times, so these polls ran in the same process on a token minted after the first. The pod reported image digest `sha256:0b03aadb…`. |
| Committed poll after renewal | At 22:55:29Z a fixture PR, [plotroom-test#22](https://github.com/mgd43b/plotroom-test/pull/22) on a new branch, was opened on `mgd43b/plotroom-test`. The 22:56 poll committed `github.pr_opened` for that PR at 22:56:03.535Z, three `github.check_run` completions on its head at 22:56:08.9Z and its `github.pull_file` at 22:56:10.272Z, and projected the PR as open. The poll cycle ended at 22:56:11Z. Plotroom logs no token renewal itself, so the proof is a committed poll after the first token's hard expiry, in the same process. |
| Credential scan | A scanner counted PEM armor, every interior line of the App key, App-JWT-shaped strings, `ghs_`/`ghp_`/`gho_`/`ghu_`/`ghr_` tokens and `Bearer` values, and printed counts only. It found 0 in the rendered chart, the values, the live ConfigMaps, Deployment, Service and Pod objects, and the full pod log (65 poll cycles). Inside the pod it found 0 in the ledger database, its WAL and shared-memory files, the lock and port files, and the mounted configuration. As a control, the same scan of the mounted key found its armor and all 25 key lines. |
| Cleanup | The fixture PR was closed and its branch deleted. `mgd43b/plotroom-test` main stayed at `cf23bfd`. The run issued no Plotroom role tokens, and the kind cluster was deleted. The live trial on a private consumer repository was not touched. |

### Requirements

| Criterion | Recorded evidence | Result |
| --- | --- | --- |
| R1. Poll one repository into one typed, deduplicated GitHub projection | #145 and #147 cover PR lifecycle, head and main checks and runs, thread states, label actor, changed/renamed files, issues and byte-for-byte comment bodies. The later projection and polling fixes are indexed above. Live and archived reads verify PR, CI, issue and thread facts. Label actor, changed/renamed file details and exact issue-comment replay are covered by fixtures. [Tracer][e29] · [Checks][e33] · [GitHub details tests][details] · [#271][c271] · [#272][c272] · [#273][c273] · [#307][c307] · [0.7.0 input reads][c367] | Met |
| R2. Shared credential provider, mode-specific credentials and visible read refusals | #145 covers the mounted fine-grained PAT on the public fixture. #212 and #215 cover the App, with live renewal on a disposable local daemon and polling in local kind. #284 diagnoses fixture HTTP 403 credential refusals, and #290 records private-repository polling via a resolved token. 0.7.0 also names an injected HTTP 503 main-run read failure in the log and read tools. On December 10 the published 0.7.0 image on kind polled through the fixture App across an installation-token renewal with a clean credential scan, and logged a refused mint as a visible warning. [Public PAT run][live29] · [App refresh comment][c39] · [Kind App witness][i122] · [#271][c271] · [#274][c274] · [0.7.0 read-failure witness][c365] · [December 10 App witness](#github-app-renewal-witness-december-10) | Met |
| R3. Switchboard MCP participation with typed inbound events and outbound sends | #145 verifies the direct local MCP participant and keyed send, including retry. A real Codex worker exchanged a message and reply via an isolated Relay and local kind bridge in the #188 record. On December 10 a real Codex CLI also used the 0.7.0 daemon's direct participant, inbound and outbound. [#30][i30] · [#41][i41] · [Local tests][switch] · [Real Codex record][e123] · [December 10 witness](#codex-switchboard-witness-december-10) | Met |
| R4. Acknowledge each delivery's own receipt after commit, including duplicates | #145 verifies crash-before-ack replay locally. #185 and the integrated Compose scenario verify the event is durable before ack and a second receipt gets its own ack while the ledger retains one event. The local kind scripted round trip observed one inbound relay ack. On December 10, real Codex messages were acknowledged after their events committed, directly and through the kind-hosted bridge. [#30][i30] · [#42][i42] · [Compose witness][bridge] · [Kind record][e123] · [December 10 witness](#codex-switchboard-witness-december-10) | Met |
| R5. Bridge both directions against a hosted instance with a bridge token | #185 exercises the authenticated bridge in isolated Compose and local kind. #188 records the real Codex round trip against local kind. On December 10, under the owner's kind ruling, the published 0.7.0 bridge carried a real Codex message in and the trigger's reply out against the published chart and image on kind, each with a bridge-role token. [#42][i42] · [#123 Notes][e123] · [December 10 witness](#codex-switchboard-witness-december-10) | Met |
| R6. Claude-only ingest with role checks, worker lane ownership and turn deduplication | #145 verifies allowed roles, forcing the worker's lane, refusing other kinds and replay with and without an index. The integrated authenticated Compose run observes one durable event. Published 0.7.0 also observed ingest and item lifecycle. [#43][i43] · [Intake test][intake] · [Integrated run][integrated] · [#424][c424] | Met |
| R7. SessionReader port and recorded spike decision | #48 records the live local spike and selects the reader mechanism. #145 implements the port and adapter. #183 records a fresh desktop turn repeating through reader and ingest exactly once in four arrival-order/index combinations. [#31 closure][c31] · [#44 request][c44] · [#44 result][e44] | Met |
| R8. Read-only default-branch and GitHub Issues mirrors with one source per project | #147 implements both source modes. #229 and #238 exercise the public fixture's ordered tree refs and one native ready child, including byte-for-byte issue body parity. The host read through a scoped PAT and Compose replayed captured responses with networking disabled. Blocker and pagination cases are covered by fixtures. [#37][i37] · [#38][i38] · [Mirror plan][p46] · [Protected run][integrated] | Met |
| R9. Typed GitHub deployment and owned lane-report events | #154 implements both paths. The live fixture produced one owned report and refused the foreign-lane call. The GitHub deployment read succeeded with zero records. #325 and the 0.2.2 trial verify log aggregation for invalid deployment rows. On December 10, published 0.7.0 recorded one fixture GitHub deployment and one owned lane report once each, with no duplicates after a re-poll and a restart. [#40][i40] · [Live report][e29] · [Deployment tests][deploytests] · [#323][c323] · [Comment on #2][c2deploy] | Met |
| R10. Inbound worker messages or turn reports open a next item, wake watch and close on ack | #145 and #224 show an armed CLI waking on a worker turn report and a Switchboard delivery waking MCP wait, followed by ack. The 0.7.0 #424 closure confirms published-package ingest, next and bulk acknowledgment via `ack_kind`. On December 10 a real Codex message woke an armed published-package CLI `watch`, directly and through the kind bridge. [#43][i43] · [Intake][intake] · [Integrated run][integrated] · [#424][c424] · [December 10 witness](#codex-switchboard-witness-december-10) | Met |
| R11. Infer inbound lanes from a PR branch or configured sender address | #145 and #147 provide the shared resolver. #238 shows one archived PR merge on the inferred lane from actual GitHub facts. Compose checks the inferred lane for a scripted sender without a supplied lane. #382 corroborates the merged PR and its owning lane in the published package. On December 10, real Codex messages with no lane landed on the lane inferred from the sender's channel address. [#30][i30] · [#35][i35] · [Protected run][integrated] · [Compose witness][bridge] · [#382][c382] | Met |
| R12. Resolve a GitHub credential from a secret-manager reference | #290 covers successful resolution, failure and credential exclusion from config, logs and ledger. The published 0.1.2 wheel polled on the first run with one 1Password approval and no wrapper in a trial on a private consumer repository. [Resolver plan][p274] · [#274 live comment][c274] | Met |
| R13. A signed repository or GitHub App delivery wakes a targeted poll, shown by local replay ahead of the next interval poll | Added on December 10 by #440. Story 2.26 ([#439](https://github.com/mgd43b/plotroom/issues/439)) is not yet built, and no replay is recorded. | Not met |

### Done when

| Declared criterion | Recorded evidence | Result |
| --- | --- | --- |
| 1. A merged PR, CI completion and review thread each appear once as typed events and in the projection | #145/#147 implement the pollers. The #238 host witness read fixture PR #1's merge, PR #2's completed checks and its resolved thread once per fact, with projected state for each and zero additional events on detail replay. The earlier fixture runs recorded the live merge and check/thread observations. [#29 Notes][e29] · [#33 Notes][e33] · [Archived assertions][archive] · [Protected run][integrated] | Met |
| 2. A Codex message arrives locally and through the hosted bridge and is acknowledged after commit | #145 and #185 show scripted local delivery and commit-before-ack/replay in Compose. #188 records real Codex through a local kind bridge, with the worker acknowledging the outbound reply. On December 10 a real Codex message arrived through the 0.7.0 daemon directly and through the bridge against the kind-hosted chart. Each was acknowledged upstream only after its event committed. [#30][i30] · [#42][i42] · [Compose receipt witness][bridge] · [Real Codex record][e123] · [December 10 witness](#codex-switchboard-witness-december-10) | Met |
| 3. A Claude turn report sent twice through ingest is stored once | #145 and #224 exercise both index forms. The authenticated worker repeats the payload through the Compose daemon and the ledger contains one turn report. #183 adds real Desktop turn deduplication across reader and ingest. [#43][i43] · [Intake test][intake] · [Protected run][integrated] · [Desktop result][e44] | Met |
| 4. The spike answer is recorded and R26 is met through ingest alone or with the reader | #48 records the observed local reader mechanism and its limits. #145 and #224 verify turn and session-message ingest, and #183 records the independent Desktop overlap check. [#31 closure][c31] · [Spike result](epic-one-inbox.md#notes) · [#44 result][e44] · [Protected run][integrated] | Met |
| 5. A hosted instance polls through App installation-token renewal, with no key or token in records or logs | #212 has live local refresh with two distinct provider-issued tokens and a clean scan. #215 adds local kind polling and its own credential scan. On December 10 the published chart and 0.7.0 image on kind committed a poll of a new fixture PR after the first installation token had expired, in the same process, and the scan found no key, JWT or token in configuration, logs or the ledger. [#39 closure][c39] · [#122][i122] · [#46 scope][e46] · [December 10 App witness](#github-app-renewal-witness-december-10) | Met |
| 6. Both fixture work-item mirrors populate with no write-back | #147 implements both readers. The #238 protected run reads tree refs `1.1` and `1.2` and the ready Issues child from milestone 1 on the same fixture. Scoped read requests and offline Compose replay establish no write-back. [#37][i37] · [#38][i38] · [Mirror plan][p46] · [Protected run][integrated] | Met |
| 7. A GitHub deployment and an owned lane deploy report each appear once | #154 fixture cases exercise GET-only deployment deduplication and one owned report over both MCP transports. The live #29 run records one owned report, but the deployments endpoint returned zero records. On December 10, published 0.7.0 recorded one fixture deployment and one owned report once each, with no duplicates after a re-poll and a restart. [#40][i40] · [Deployment tests][deploytests] · [Live report][live29] · [Comment on #2][c2deploy] | Met |
| 8. An inbound worker message raises an item that wakes `plotroom watch` | The #46 runner uses an authenticated worker turn report as the `inbound_message` witness. #145 tests the armed CLI locally. The December Compose run verifies the armed CLI wake before its timer recheck and equality of its resume cursor and the persisted item sequence. The relay witness exercises MCP wait for a scripted worker message and CLI catch-up from the earlier cursor. On December 10 a real Codex message woke an armed published-package CLI `watch`, directly and through the kind bridge. [#43][i43] · [Intake][intake] · [Runner definition][runner] · [December run][integrated-later] | Met |
| 9. A PR event and a switchboard message without a lane each land on the inferred lane | #145/#147 cover both inference routes. #238 verifies the merged PR on its inferred lane from pinned GitHub facts. Compose observes the configured sender's inferred lane on the committed event using the scripted participant. On December 10, real Codex messages with no lane were committed on the lane inferred from the sender's channel address. [#30][i30] · [#35][i35] · [Archived assertions][archive] · [Compose witness][bridge] · [Protected run][integrated] | Met |
| 10. Local replay of signed GitHub deliveries against the published package advances a poll and projects the API result before the interval elapses; an invalid signature returns 401 and starts no poll | Added on December 10 by #440. It waits on story 2.26 ([#439](https://github.com/mgd43b/plotroom/issues/439)) being built and replayed. | Not met |

### Deferred live acceptance from November 28

| Deferred item | Status on December 10 |
| --- | --- |
| Hosted bridge delivery and upstream acknowledgment after commit | **Met December 10** on the published chart and image in kind, which the owner ruled counts as hosted. [December 10 witness](#codex-switchboard-witness-december-10) |
| Hosted GitHub App polling across token refresh, with clean credential scan | **Met December 10** on the published chart and image in kind. [December 10 App witness](#github-app-renewal-witness-december-10) |
| One recorded GitHub deployment and one owned lane deploy report | **Met December 10** on published 0.7.0 against the public fixture. [Comment on #2][c2deploy] |

## Previous-retro follow-through

- The release lane's receipt recovery work landed in [#252](https://github.com/mgd43b/plotroom/pull/252). The Epic 1 record retains the GHCR timeout and transient PyPI receipt follow-ups with the release lane.
- The requested Compose wake cursor assertion landed in the integrated witness. It compares the observed cursor, returned item sequence and persisted item sequence. [Compose wake check][wake]
- Epic 1 records the ticketer's #27 verification checklist update as complete. [Epic 1 action items](../epic-server-and-ledger/epic-server-and-ledger-retrospective.md#action-items)

## Action items

All three deferred acceptance items were met on December 10. R13 and row 10, added on December 10, wait on #439. The December replay maintenance is already recorded by #291 and #307.

## Follow-up dispositions

| Open item | Disposition |
| --- | --- |
| Real Codex delivery and acknowledgment, including the hosted bridge | **Done December 10.** [December 10 witness](#codex-switchboard-witness-december-10) |
| Hosted App polling across refresh | **Done December 10.** [December 10 App witness](#github-app-renewal-witness-december-10) |
| Deployment and owned lane report, once each | **Done December 10.** [Comment on #2][c2deploy] |
| Signed webhook wake-ups (R13, row 10) | **Open.** Build story 2.26 ([#439](https://github.com/mgd43b/plotroom/issues/439)), then record a local replay against the published package that shows a valid delivery's poll projected before the interval, and a 401 with no poll for an invalid signature. |

## Decision records

The delivery, transaction and projection choices are recorded in the architecture spine and the source and credential refinements in the epic Notes. No separate decision record is proposed.

## Acceptance verdict

**not-accepted** against the declared criteria. Re-evaluated on December 10 under the owner's "Yes, use kind" ruling: R2, R5, R9 and Done-when rows 2, 5 and 7 are now met. R13 and Done-when row 10, added by #440 on December 10, are the only remaining items. They are not met until story 2.26 (#439) is built and its signed-delivery replay is recorded. The owner's "Yes, close #2" applies once every criterion is met. [#46 scope][e46] · [Protected run][integrated] · [December 10 witnesses](#live-witnesses-on-december-10-re-evaluated)

## Open questions

None. The remaining items depend on #439 being built.

## Assumptions

- The explicit headless target `epic-one-inbox` resolves to #2. BMad reports no pending child tickets. The first verdict used the checked-in 12 Requirements and nine Done-when lines. The December 10 re-evaluation also counts R13 and the tenth Done-when line from #440.
- R4, R10 and Done-when rows 8 and 9 use the bounded local and integrated observations defined by the acceptance runner. The table records which inputs were scripted and where packaged evidence stops.
- The headless verdict follows the skill's rejected outcome for unmet declared criteria, using the requested spelling `not-accepted`. As first recorded, the three dispositions retained the epic checks. After December 10, all three are met, and only R13 and row 10 from #440 remain.

[epic]: https://github.com/mgd43b/plotroom/issues/2
[main]: https://github.com/mgd43b/plotroom/actions/runs/48568930860
[integrated]: https://github.com/mgd43b/plotroom/actions/runs/46114285478
[integrated-later]: https://github.com/mgd43b/plotroom/actions/runs/46709409077
[live29]: https://github.com/mgd43b/plotroom/actions/runs/45845942573
[app-ci]: https://github.com/mgd43b/plotroom/actions/runs/45937043552
[row290]: https://github.com/mgd43b/plotroom/actions/runs/46587879282
[row291]: https://github.com/mgd43b/plotroom/actions/runs/46595365091
[c29]: https://github.com/mgd43b/plotroom/issues/29#issuecomment-7094580644
[c31]: https://github.com/mgd43b/plotroom/issues/31#issuecomment-7088743773
[c33]: https://github.com/mgd43b/plotroom/issues/33#issuecomment-7103539911
[c39]: https://github.com/mgd43b/plotroom/issues/39#issuecomment-7218523340
[c44]: https://github.com/mgd43b/plotroom/issues/44#issuecomment-7102843184
[c271]: https://github.com/mgd43b/plotroom/issues/271#issuecomment-7300183820
[c272]: https://github.com/mgd43b/plotroom/issues/272#issuecomment-7300185607
[c273]: https://github.com/mgd43b/plotroom/issues/273#issuecomment-7300186924
[c274]: https://github.com/mgd43b/plotroom/issues/274#issuecomment-7317777758
[c307]: https://github.com/mgd43b/plotroom/issues/307#issuecomment-7320478223
[c323]: https://github.com/mgd43b/plotroom/issues/323#issuecomment-7356908790
[c2deploy]: https://github.com/mgd43b/plotroom/issues/2#issuecomment-7593319047
[c365]: https://github.com/mgd43b/plotroom/issues/365#issuecomment-7590477217
[c367]: https://github.com/mgd43b/plotroom/issues/367#issuecomment-7590478731
[c368]: https://github.com/mgd43b/plotroom/issues/368#issuecomment-7589794609
[c382]: https://github.com/mgd43b/plotroom/issues/382#issuecomment-7589796318
[c384]: https://github.com/mgd43b/plotroom/issues/384#issuecomment-7590486435
[c424]: https://github.com/mgd43b/plotroom/issues/424#issuecomment-7463538240
[c425]: https://github.com/mgd43b/plotroom/issues/425#issuecomment-7463534778
[c426]: https://github.com/mgd43b/plotroom/issues/426#issuecomment-7452304914
[e29]: tickets/story-tracer-a-merged-pr-on-a-test-repository-reaches-the-projecti.md#live-fixture-acceptance-2026-11-26
[e33]: tickets/story-checks-runs-and-image-builds-on-main.md#live-fixture-observations-2026-11-26
[e44]: tickets/story-local-sessionreader-adapter.md#notes
[e46]: tickets/story-end-to-end-suite-over-the-epic-s-done-when.md#notes
[e123]: ../epic-helm-chart/tickets/story-clients-and-codex-workers-against-the-chart.md#notes
[p46]: tickets/story-end-to-end-suite-over-the-epic-s-done-when-plan.md#credential-backed-ci-for-row-6
[p274]: tickets/story-name-the-github-credential-by-a-secret-manager-reference-plan.md
[ad2]: ../../architecture-orchestration-control-plane/architecture-orchestration-control-plane.md#ad-2--every-input-is-a-typed-event-appended-only-by-its-owner-adopted
[ad10]: ../../architecture-orchestration-control-plane/architecture-orchestration-control-plane.md#ad-10--delivery-and-acknowledgment-by-channel-adopted
[ad12]: ../../architecture-orchestration-control-plane/architecture-orchestration-control-plane.md#ad-12--credentials-stay-outside-the-ledger-adopted
[ad16]: ../../architecture-orchestration-control-plane/architecture-orchestration-control-plane.md#ad-16--one-github-projection-adopted
[ad17]: ../../architecture-orchestration-control-plane/architecture-orchestration-control-plane.md#ad-17--outside-sources-are-read-only-ports-adopted
[i30]: https://github.com/mgd43b/plotroom/issues/30
[i32]: https://github.com/mgd43b/plotroom/issues/32
[i34]: https://github.com/mgd43b/plotroom/issues/34
[i35]: https://github.com/mgd43b/plotroom/issues/35
[i36]: https://github.com/mgd43b/plotroom/issues/36
[i37]: https://github.com/mgd43b/plotroom/issues/37
[i38]: https://github.com/mgd43b/plotroom/issues/38
[i40]: https://github.com/mgd43b/plotroom/issues/40
[i41]: https://github.com/mgd43b/plotroom/issues/41
[i42]: https://github.com/mgd43b/plotroom/issues/42
[i43]: https://github.com/mgd43b/plotroom/issues/43
[i45]: https://github.com/mgd43b/plotroom/issues/45
[i46]: https://github.com/mgd43b/plotroom/issues/46
[i122]: https://github.com/mgd43b/plotroom/issues/122
[i235]: https://github.com/mgd43b/plotroom/issues/235
[pr212]: https://github.com/mgd43b/plotroom/pull/212/files
[pr291]: https://github.com/mgd43b/plotroom/pull/291
[archive]: https://github.com/mgd43b/plotroom/blob/40d0f7d5f08a696155962e4f281a43265573d2c6/deploy/epic_two_archived.py#L611-L686
[bridge]: https://github.com/mgd43b/plotroom/blob/40d0f7d5f08a696155962e4f281a43265573d2c6/deploy/bridge_smoke.py#L523-L557
[wake]: https://github.com/mgd43b/plotroom/blob/40d0f7d5f08a696155962e4f281a43265573d2c6/deploy/bridge_smoke.py#L101-L151
[details]: https://github.com/mgd43b/plotroom/blob/40d0f7d5f08a696155962e4f281a43265573d2c6/tests/test_github_details.py
[deploytests]: https://github.com/mgd43b/plotroom/blob/40d0f7d5f08a696155962e4f281a43265573d2c6/tests/test_deploy_status.py
[intake]: https://github.com/mgd43b/plotroom/blob/40d0f7d5f08a696155962e4f281a43265573d2c6/tests/test_intake.py
[runner]: https://github.com/mgd43b/plotroom/blob/40d0f7d5f08a696155962e4f281a43265573d2c6/deploy/epic_two_acceptance.py
[switch]: https://github.com/mgd43b/plotroom/blob/40d0f7d5f08a696155962e4f281a43265573d2c6/tests/test_switchboard.py
[workflow]: https://github.com/mgd43b/plotroom/blob/40d0f7d5f08a696155962e4f281a43265573d2c6/.github/workflows/github-fixture-row-six.yml
