---
tracker_id: "2"
remote: https://github.com/mgd43b/plotroom/issues/2
type: epic
title: "One inbox"
parent: initiative-orchestration-control-plane
covers: [R7, R9, R24, R26, R29]
sources: []
companions:
  - _bmad-output/initiative-orchestration-control-plane/architecture-orchestration-control-plane/architecture-orchestration-control-plane.md
after: []
refined: true
risk: high
---

# One inbox

## Description

GitHub (PRs, checks on main including image builds, review threads, issues and comments), the Codex switchboard (directly or through plotroom bridge), Claude session reports and deploy status arrive as typed, deduplicated events in one inbox, GitHub state is kept in one projection, each event names its lane when one can be inferred, work items are mirrored from a BMad tree on the default branch and from GitHub Issues, and the switchboard is acknowledged upstream once each event commits.

## Outcome

Every signal the orchestrator used to collect from four channels arrives in one place, once, behind one wake signal.

## Requirements

- R1 (parent R7; spine AD-2, AD-16): A GitHub poller turns one repository's PRs, head SHAs, checks per head (main's image-build checks included), workflow runs on main, review threads, changed files, labels with who applied them, issues and comments into typed `github.*` events, each fact once, and core keeps them in one projection.
- R2 (parent R7; decisions 2026-11-22, 2026-11-30): GitHub is reached through one credential provider: locally, a fine-grained PAT for a public repository, or a classic token with repo scope or a GitHub App installation for a private one; hosted, a GitHub App installation token; each project names one repository. A resource the credential is refused is reported, never silently left incomplete.
- R3 (parent R7, R24; spine AD-10; decision 2026-11-22): plotroom joins the Codex switchboard as an MCP client participant; Codex messages become `switchboard.message` events, and sends go out through the same participant.
- R4 (parent R9; spine AD-10): Each switchboard delivery is acknowledged upstream with its own receipt once its event commits, a duplicate included.
- R5 (parent R24; spine AD-10): `plotroom bridge` runs on the switchboard's machine and carries both directions between the switchboard and a hosted instance with a `bridge` token.
- R6 (parent R26; spine AD-2): `ingest` accepts only `claude.*` events from orchestrator, clerk and worker tokens, a worker's forced to its current lane, and the same turn sent twice is stored once.
- R7 (parent R26): A `SessionReader` port exists, and a time-boxed spike decides whether a local reader implements it; with none, `ingest` alone carries R26.
- R8 (parent R7; spine AD-17; decision 2026-11-22): The `WorkItemSource` mirror can also be supplied from GitHub, read-only: a BMad repo-store tree on the default branch, or a BMad github-store tree of issues; each project's config names exactly one work-item source, so readiness never comes from two places.
- R9 (parent R7; decision 2026-11-22): Deploy status comes from GitHub Deployments and from a deploy lane's own reports, read-only, as typed events.
- R10 (parent R7, R3, R8): An unhandled message from a worker, or a Claude turn report, raises a next item that `ack` closes and that wakes `plotroom watch`.
- R11 (parent R7; spine AD-16): Each inbound event names its lane when one can be inferred: from a PR's branch, or from a switchboard sender's configured channel address.
- R12 (parent R7; decision 2026-11-30): The GitHub credential can be named by a secret-manager reference that the daemon resolves, so the token sits in neither the environment nor a plain file.
- R13 (parent R29; spine AD-19): A signed repository or GitHub App delivery wakes a targeted poll for its configured repository. Local replay shows the resulting API observation in the same project GitHub projection ahead of the next interval poll.

## Constraints

- From the initiative: C2 (credentials stay outside records), C5 (cursors, keyed actions, at-least-once delivery), C7 (event text is data), C9 (interval polling is sufficient), C12 (the switchboard is adapted, not changed).
- From the spine: AD-2, AD-10, AD-12, AD-14, AD-16, AD-17 and AD-19 bind this epic's stories.

## Done when

- A merged PR, a CI completion and a review thread on a test repository each appear once as typed `github.*` events and in the projection.
- A Codex message arrives through the switchboard, locally and through `plotroom bridge` against a hosted instance, and is acknowledged upstream once it commits.
- A Claude turn report sent through `ingest` twice is stored once.
- The session reader spike's answer is recorded, and R26 is met by `ingest` alone or with the reader.
- A hosted instance polls with a GitHub App installation token across a refresh, and no key or token reaches a record or log.
- GitHub Issues tickets shaped like this repository's and a BMad tree on the default branch both appear in the work-item mirror of the test repository, and nothing is written back.
- A GitHub deployment and a lane's deploy report each appear once as deploy events.
- An inbound message from a worker raises an item that wakes `plotroom watch`.
- A PR event and a switchboard message sent with no lane each land on the lane inferred from the PR's branch and the sender's channel address.
- Local replay of signed GitHub deliveries against the published package advances a poll and projects the API result before the interval elapses. Replay with an invalid signature returns 401 and starts no poll.

## Boundaries

- Out: reacting to events (triggers in epic 3, the gate in epic 4).
- Owns the GitHub projection (PRs, checks on main including image builds, review threads, issues and comments), the switchboard reader and `plotroom bridge` (both directions), upstream acknowledgment, the roles allowed to call `ingest`, the `SessionReader` port and its spike, the default-branch tree reader, the GitHub Issues work-item reader, lane inference for inbound events, and the deploy status reader.
- Owns signed GitHub wake-ups and the chart and operator documentation needed to enable them.
- Out: provider usage (epic 8).
- Hands on: the projection to epics 3, 4, 5 and 7; switchboard delivery to epic 3.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/initiative-orchestration-control-plane.md, Requirements R7, R9, R24, R26, R29
- architecture — _bmad-output/initiative-orchestration-control-plane/architecture-orchestration-control-plane/architecture-orchestration-control-plane.md

## Notes

- Decision: On 2026-12-10 in the coordinator chat, mgd43b approved the work with “i want to design/build it” and delegated the design with “or you design it / we need to fold it in to bmad anyways”. One inbox owns R29 because its poller already owns GitHub intake. Entry 26 extends the built poller and secret resolution without revisiting the earlier stories.
- Waits on epic-server-and-ledger story by story, through each entry's `1.<id>` prerequisites, not as a whole.
- Decision: 2026-11-22, refined with the owner: a fine-grained PAT locally and a GitHub App when hosted ("we use PAT for local, for hosted we can use a GH app"); the switchboard reached as an MCP client; deploy status from GitHub Deployments and lane reports; one repository per project.
- Decision: 2026-11-22, the owner chose story-level prerequisites over a whole-epic gate on epic 1 ("Story-level only"), added work items from GitHub Issues ("Add a story", entry 16) and kept the epic whole at 18 entries ("Keep one epic").
- Decision: 2026-11-22, the tracer bullet is entry 2; entry 7 (the switchboard adapter, the least certain) follows it, then the one-session spike (entry 1). The GitHub fetchers run in one chain (14, 3, 4, 15, 5) because they share the projection schema; the switchboard chain (7, 17, 8) runs in parallel with it. A refactor sweep (12) and an end-to-end suite (13) close the epic, as in epic 1.
- Decision: 2026-11-22, `deploy_report` is called by a deploy lane's worker token for its own lane, and its handler appends `deploy.*` as system; a scripted switchboard participant stands in for Codex workers in tests.
- Finding (entry 1, #31, 2026-11-22): a local process can read Claude desktop session turn ends, turn reports and inbound session messages, read-only, with no cooperation from the app, so the `SessionReader` port has a mechanism and entry 18 (#44) stays. Checked on macOS at one app/CLI version, local mode only (cloud and remote sessions were not examined). The probe is `spikes/claude-session-state/probe.py` (standard library only; `survey`, `events`, `watch`; its tests run with `python3 -I -m unittest discover -s spikes/claude-session-state -p "test_*.py"`, outside CI's scope).
- Mechanism, three sources, all internal formats (the Claude Code docs say transcript entries change between versions): (1) the process registry `~/.claude/sessions/<pid>.json`, with `status` busy, idle or waiting and `statusUpdatedAt`, the same data the documented `claude agents --json` prints; a busy to idle flip is the turn end, each seen within about half a second of `statusUpdatedAt` at a 0.5 s poll, in 5 of 5 flips observed in 150 s, with the transcript already grown at that poll. (2) The app's per-session state `~/Library/Application Support/<app>/claude-code-sessions/<account>/<org>/local_<id>.json`, with `cliSessionId`, `completedTurns`, `lastTurnEdgeAt` and `lastTurnReport` (up to 400 characters seen, the latest turn only, replaced by the next turn's). (3) The transcript `~/.claude/projects/<project>/<cliSessionId>.jsonl`, append-only, with every turn's final text and `wrap_up` recap, inbound session messages as user rows whose `origin.kind` is `peer` (with `from`, `name`, `body`), and outbound `SendMessage` tool uses (the probe does not emit those). Join: the registry's `sessionId` is the app state's `cliSessionId` and the transcript's file name; find the transcript by globbing on that id, since the project folder name is internal.
- Turn identity for entries 9 and 18: a turn is a user row carrying `turnPosition.turnIndex` (1-based) up to the next such row; on the 16 live sessions the count of turns equals the app's `completedTurns` counter or exceeds it by one (a turn open or not yet counted), except the longest-lived session, 25 apart over about 2,600 turns, so `completedTurns` is a hint and never the key. Do not key on Stop-hook rows (0 to 4 per turn seen) or `end_turn` rows (0 to 5 per turn seen). The reader's key is (`cliSessionId`, `turnIndex`). A Stop hook's payload has `session_id`, `prompt_id` and `last_assistant_message` but no turn index, so an `ingest()` caller cannot compute that key: entry 9 should accept an optional `turn_index` on `claude.turn_report`, and otherwise dedupe on (session, digest of the report text) inside one turn.
- Limits and rules for entry 18: read-only, never write to the app's files, never connect to the `messagingSocketPath` the registry lists (sending as a session is out of scope), never open the `*.key` files beside the registry. Version-guard every field with a default and degrade to `ingest()` alone when a field is missing. Treat transcript text as data (C7) and keep only the turn report and inbound message bodies, never the rest of a transcript. The supported push alternative is a `Stop` hook (its payload carries `last_assistant_message`; Stop-hook rows appear in desktop-app transcripts, so hooks run there), but installing one edits the user's settings and stays a human step.
- Decision: 2026-11-23, the coordinator lifted its own pre-PR hold and allowed fixture verification for the inbox batch to enter normal review and CI. The [#29 GitHub comment](https://github.com/mgd43b/plotroom/issues/29#issuecomment-7094580644), posted under the repository account, records that split and leaves #29 open. It does not independently establish who authored the comment or any owner approval of live credentials. The coordinator later released the verified fixture completions for #32, #37, #40, and #52 after [#145](https://github.com/mgd43b/plotroom/pull/145), [#147](https://github.com/mgd43b/plotroom/pull/147), [#154](https://github.com/mgd43b/plotroom/pull/154), and [#148](https://github.com/mgd43b/plotroom/pull/148), respectively. #29 retains the live re-check for those four outcomes.
- Decision: 2026-11-23, the coordinator released the fixture-backed completions for #34, #56, #57, #63, and #65 after [#147](https://github.com/mgd43b/plotroom/pull/147), [#154](https://github.com/mgd43b/plotroom/pull/154), and [#152](https://github.com/mgd43b/plotroom/pull/152). The [#33 workflow ask](https://github.com/mgd43b/plotroom/issues/33#issuecomment-7103539911) kept the dedicated-repository check open. Separate prior owner authorization to waive live acceptance or to take these specific fixture closures was not located. #33 retains the live re-check for those five outcomes.
- Native acceptance dependency: #39 supplies hosted GitHub App polling across an installation-token refresh required by R2 and Done when.

### Deferred live acceptance (2026-11-28)

The owner's decision in [#46](https://github.com/mgd43b/plotroom/issues/46) accepts the local daemon, isolated Compose, and available integrated CI suite for that story. Epic #2 remains open. The following Done-when evidence stays with this epic.

- Hosted bridge delivery, including upstream acknowledgment after commit.
- Hosted GitHub App polling across an installation token refresh, with a clean credential scan. The accepted #39 refresh was local.
- A recorded GitHub deployment and an owned lane deploy report, each appearing once. The dedicated fixture had no recorded deployments and the integrated suite exercised synthetic deployment cases.

Live pilot, deployment, and publishing remain deferred.
- Decision: 2026-11-30, mgd43b chose "Allow classic token" for local mode. A fine-grained PAT cannot read check runs on a private repository, since GitHub offers no Checks permission for it, so R2 now allows a classic token with repo scope or a GitHub App installation for a private repository. Found in a trial of 0.1.1 on a private repository.
- Decision: 2026-11-30, mgd43b chose "Plan it now" for secret-manager references to the GitHub credential (R12): running serve under a password-manager wrapper needs an approval on every start.
- Decision: 2026-11-30, entries 20-23 come from the 0.1.1 trial and follow the epic's done refactor sweep (12) and end-to-end suite (13). They get no second sweep; each batch's combined review and Kodus review cover cleanup.
- Decision: 2026-12-10, mgd43b in the Plotroom coordinator chat: "Yes, use kind". A local kind cluster running the published chart and image counts as the hosted instance for the deferred R2 and R5 checks (Done-when rows 2 and 5). Earlier, they approved closing the epic: "Yes, close #2". The approval applies once every declared criterion is met.
- Live evidence, 2026-12-10, row 7 (R9): published 0.7.0 recorded one fixture GitHub deployment and one owned lane deploy report once each, with no duplicates after a re-poll and a restart. [Comment on #2](https://github.com/mgd43b/plotroom/issues/2#issuecomment-7593319047)
- Live evidence, 2026-12-10, row 2 (R5): a real Codex CLI 0.172.0 participant exchanged messages with the `plotroom==0.7.0` wheel through a disposable Switchboard Relay 0.2.12 store, twice: directly on a local daemon, and through `plotroom bridge` against the published chart 0.1.1 on a fresh kind cluster, running image `ghcr.io/mgd43b/plotroom:0.7.0` pinned by digest `sha256:0b03aadb…`. No later chart is published, and chart 0.1.1's templates match main's `deploy/helm`. In both runs, the inbound message was recorded as one `switchboard.message` on the lane inferred from the sender's channel address. It woke an armed CLI `watch`, and the relay acknowledged it only after the ledger transaction returned. With the bridge stopped, the message stayed unclaimed and the hosted ledger unchanged until delivery. A trigger's reply went out in both runs, and Codex acknowledged it. The role tokens were revoked and the cluster was deleted. [Retrospective witness](epic-one-inbox-retrospective.md#codex-switchboard-witness-december-10)
- Live evidence, 2026-12-10, row 5 (R2): the published chart 0.1.1 with the same digest-pinned 0.7.0 image, on a fresh kind cluster, polled `mgd43b/plotroom-test` through the fixture GitHub App for over an hour with no pod restart. After the first installation token had expired, it committed a poll of a new fixture PR: `github.pr_opened`, its check runs and its file. A scan found no key, JWT or token in the rendered chart, live objects, pod log or ledger files. The fixture App first lacked the commit-statuses read permission that 0.7.0 requests; the refused mint showed as one logged warning, and mgd43b granted the permission. The fixture PR and branch were removed and the cluster was deleted. [Retrospective witness](epic-one-inbox-retrospective.md#github-app-renewal-witness-december-10)
- Open, 2026-12-10, R13 and the tenth Done-when line: the only remaining criteria, not met until story 2.26 (#439) is built and its signed-delivery replay is recorded. The epic stays open, and the retrospective verdict stays `not-accepted`.
