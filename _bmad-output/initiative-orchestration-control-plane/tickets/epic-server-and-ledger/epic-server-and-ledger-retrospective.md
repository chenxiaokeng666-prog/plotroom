---
epic: epic-server-and-ledger
date: 2026-11-28
verdict: accepted-with-open-items
criteria: declared
headless: true
---

# Server and ledger retrospective

## Epic summary

The evidence pin is 1802b4ec5dcfd76ccafdebcd341de08f17f3ee96, the reviewed
[#249 merge](https://github.com/mgd43b/plotroom/pull/249). All 25 canonical
leaves are done and all 25 native children completed. #26 was verified
before #27. No leaf is unfinished or built-only. Epic #1 was open when the native child rollup was verified.

The inventory includes the original Requirements and Done when, all 25
leaf and index records, 24 build plans, and linked PRs, CI, and release
evidence. #12 uses the accepted public-safe [clerk log](clerk-log.md)
and [#197](https://github.com/mgd43b/plotroom/pull/197) in place of a
build plan. Complete private session logs were unavailable, so the review
excludes undocumented process causes and session performance metrics.

| Entry | Issue | Canonical state | Plan baseline |
| --- | --- | --- | --- |
| 1.1 | [#12](https://github.com/mgd43b/plotroom/issues/12) | Done | Clerk log |
| 1.2 | [#13](https://github.com/mgd43b/plotroom/issues/13) | Done | 46ff8ee5 |
| 1.3 | [#14](https://github.com/mgd43b/plotroom/issues/14) | Done | ec2d985e |
| 1.4 | [#15](https://github.com/mgd43b/plotroom/issues/15) | Done | ec2d985e |
| 1.5 | [#16](https://github.com/mgd43b/plotroom/issues/16) | Done | c3c33203 |
| 1.6 | [#17](https://github.com/mgd43b/plotroom/issues/17) | Done | 58f90f7b |
| 1.7 | [#18](https://github.com/mgd43b/plotroom/issues/18) | Done | 58f90f7b |
| 1.8 | [#19](https://github.com/mgd43b/plotroom/issues/19) | Done | 58f90f7b |
| 1.13 | [#20](https://github.com/mgd43b/plotroom/issues/20) | Done | 58f90f7b |
| 1.9 | [#21](https://github.com/mgd43b/plotroom/issues/21) | Done | 58f90f7b |
| 1.10 | [#22](https://github.com/mgd43b/plotroom/issues/22) | Done | 7409917d |
| 1.14 | [#23](https://github.com/mgd43b/plotroom/issues/23) | Done | 38240710 |
| 1.15 | [#24](https://github.com/mgd43b/plotroom/issues/24) | Done | 58f90f7b |
| 1.11 | [#25](https://github.com/mgd43b/plotroom/issues/25) | Done | ecbdc394 |
| 1.17 | [#90](https://github.com/mgd43b/plotroom/issues/90) | Done | 38419967 |
| 1.18 | [#91](https://github.com/mgd43b/plotroom/issues/91) | Done | d251a325 |
| 1.19 | [#129](https://github.com/mgd43b/plotroom/issues/129) | Done | 79055c90 |
| 1.20 | [#130](https://github.com/mgd43b/plotroom/issues/130) | Done | d45517c6 |
| 1.21 | [#138](https://github.com/mgd43b/plotroom/issues/138) | Done | 9a4db649 |
| 1.22 | [#139](https://github.com/mgd43b/plotroom/issues/139) | Done | bfe548f3 |
| 1.23 | [#140](https://github.com/mgd43b/plotroom/issues/140) | Done | c33b1a9b |
| 1.25 | [#189](https://github.com/mgd43b/plotroom/issues/189) | Done | c239c33f |
| 1.12 | [#26](https://github.com/mgd43b/plotroom/issues/26) | Done | c5033a8d |
| 1.16 | [#27](https://github.com/mgd43b/plotroom/issues/27) | Done | c5033a8d |
| 1.24 | [#172](https://github.com/mgd43b/plotroom/issues/172) | Done | 976bc295 |

The Git evidence helper derived these 15 chronological windows. Shared baselines
are grouped. Other epics landed inside some windows, so churn alone cannot
be attributed to this epic. The last endpoint is the final Epic 1 delivery.

| Entries | Derived range |
| --- | --- |
| 1.2 | 46ff8ee5..ec2d985e |
| 1.3, 1.4 | ec2d985e..d251a325 |
| 1.18 | d251a325..38419967 |
| 1.17 | 38419967..c3c33203 |
| 1.5 | c3c33203..79055c90 |
| 1.19 | 79055c90..d45517c6 |
| 1.20 | d45517c6..9a4db649 |
| 1.21 | 9a4db649..58f90f7b |
| 1.6, 1.7, 1.8, 1.13, 1.9, 1.15 | 58f90f7b..bfe548f3 |
| 1.22 | bfe548f3..976bc295 |
| 1.24 | 976bc295..7409917d |
| 1.10 | 7409917d..c239c33f |
| 1.25 | c239c33f..ecbdc394 |
| 1.11 | ecbdc394..c5033a8d |
| 1.12, 1.16 | c5033a8d..1802b4ec |

### Safe-migration integration range

The recorded 1.14 baseline, 38240710, is a branch-local container commit
outside the verified main ancestry. For the integrated container and
safe-migration changes (1.10 and 1.14), use [PR #183](https://github.com/mgd43b/plotroom/pull/183)'s
actual first-parent merge range 4460dc2f..217cd36d. This records the exact
merged diff without attributing the branch-only baseline to main.

## Findings

The aggregate review traced how the daemon, transport and writer interfaces
meet the release and acceptance suites. The exact CI dependency check
passed, and #249 added witnesses around existing runtime interfaces.
The three diff lenses covered the release workflow and final local/Compose
acceptance integration. The historical ranges interleave other epics,
so duplication and structural claims are limited to those scoped paths.

| Finding | Source | Disposition |
| --- | --- | --- |
| The stdout disconnect and rotated startup diagnostic findings were resolved. The queue cap remains a previously declined change pending a backpressure policy. | [#198](https://github.com/mgd43b/plotroom/pull/198), [#26 sweep plan](tickets/story-refactor-sweep-plan.md), [#50](https://github.com/mgd43b/plotroom/pull/50) | Accept the existing disposition. A future cap requires its own transport policy. |
| First finalization refused before writing when machine metadata was displaced. A later finalization created the release and tag before bookkeeping failed. The verified same-tag promotion succeeded. The provider's generic failure text does not establish the precise internal cause. | [First finalization](https://github.com/mgd43b/plotroom/actions/runs/46186914716), [second finalization](https://github.com/mgd43b/plotroom/actions/runs/46187323256), [promotion](https://github.com/mgd43b/plotroom/actions/runs/46187484289), and [#25 Notes](tickets/story-release-to-pypi-and-ghcr-io.md#first-public-release-2026-11-28) | Defer repeat-release hardening. Preserve the exact receipt and recovery path. |
| Release preview resolves transitive dependencies anew while the writer uses the committed lock. The GHCR push and pull time limits can consume the whole job budget. A transient PyPI read error stops receipt verification even after upload. The label repair tests substitute the callback, leaving the exact adapter add/remove calls outside that test. | At the verified pin, .github/workflows/release.yml lines 88–91, 188–193, 229–234 and 317–321. deploy/release_publish.py lines 157–169, 209–216 and 329–342. deploy/release_please_ops.cjs lines 174–180 and tests/test_release_please_finalize.cjs lines 150–157. | Defer into one bounded release-maintenance pass. These future paths leave the verified first release evidence intact. |
| Compose proves the CLI's own wait woke before the timed recheck. The deadline also includes CLI startup, so slow startup can fail a healthy run. The observed cursor must advance but is not compared to the durable sequence, leaving an exact-resume verification gap. | deploy/bridge_smoke.py lines 101–146 at the verified pin, plus the [exact image job](https://github.com/mgd43b/plotroom/actions/runs/46192468674/job/141126165074) | Keep the successful current witness. Defer stronger cursor and wait-boundary assertions as a focused test follow-up. |
| Ordinary CI exercises local and Compose runtime, while the first-publication criterion uses the verified external release receipts. | [#27 plan](tickets/story-end-to-end-suite-over-the-epic-s-done-when-plan.md) and [#25 Notes](tickets/story-release-to-pypi-and-ghcr-io.md#first-public-release-2026-11-28) | Accept the evidence split. The same future CI job need not publish another release. |

## Behavior verification

The worker ran 129 focused cases per locked Python and a fresh disposable
Compose pass on the exact merge. Both Python jobs, image and Helm passed
in [exact push CI attempt 1](https://github.com/mgd43b/plotroom/actions/runs/46192468674).
The image job records the lock, role, restart, acknowledgment and armed
watch witnesses and disposable cleanup. The retrospective uses those observed runtime results.

| Original Done-when criterion | Verified evidence |
| --- | --- |
| Data-directory lock and second serve refusal | tests/test_daemon.py verifies the second local daemon is refused. The second Compose serve refused the live owner's volume. [Exact image job](https://github.com/mgd43b/plotroom/actions/runs/46192468674/job/141126165074) |
| Failed action opens a next item, settled by ack | test_failed_action_can_be_closed_through_the_daemon and the production failed next item and ack in Compose. [#190](https://github.com/mgd43b/plotroom/pull/190) · [#249](https://github.com/mgd43b/plotroom/pull/249) |
| Orchestrator lane start and worker refusal through both transports | tests/test_transport_contract.py and verify_lane_transports in deploy/bridge_smoke.py. [Exact image job](https://github.com/mgd43b/plotroom/actions/runs/46192468674/job/141126165074) |
| Equal snapshot and next after restart, with CLI watch wake | test_a_restarted_serve_returns_the_same_nonempty_board plus an equal nonempty Compose restart and the CLI's own wait progress before ingestion. [#249](https://github.com/mgd43b/plotroom/pull/249) |
| Image and Compose run one project file on a volume with readiness | The pinned image, one database on the named volume, /readyz, persisted decision and original bearer were verified through restart. [#183](https://github.com/mgd43b/plotroom/pull/183) · [#190](https://github.com/mgd43b/plotroom/pull/190) · [exact image job](https://github.com/mgd43b/plotroom/actions/runs/46192468674/job/141126165074) |
| Both Python versions run lint, type, dependency and transport checks | Both locked Python jobs completed lint, format, Pyright, core dependency check and pytest including the transport contract. [Exact main CI](https://github.com/mgd43b/plotroom/actions/runs/46192468674) |
| First public PyPI wheel and GHCR image after green CI | [v0.1.0](https://github.com/mgd43b/plotroom/releases/tag/v0.1.0) targets c5033a8d84662954237b68d0394eef45e235dee4. [Exact release CI](https://github.com/mgd43b/plotroom/actions/runs/46186264879) passed before [promotion](https://github.com/mgd43b/plotroom/actions/runs/46187484289). The [release witness](tickets/story-release-to-pypi-and-ghcr-io.md#first-public-release-2026-11-28) records the public hashes and attestations, clean exact-version uvx loopback snapshot, and anonymous GHCR pull by digest with readiness. |

The epic Requirements have delivery evidence as well. R1 is covered by
the ledger, isolation and safe-migration tests. [#50](https://github.com/mgd43b/plotroom/pull/50) · [#92](https://github.com/mgd43b/plotroom/pull/92) · [#134](https://github.com/mgd43b/plotroom/pull/134) · [#183](https://github.com/mgd43b/plotroom/pull/183)

R2–R7 and R9 are covered by the board, action, lane, watch, read-only ticket
tree, writer-role and transport suites. Real interactive stdio cancellation
and bare HTTP 401 are recorded separately. [#144](https://github.com/mgd43b/plotroom/pull/144) · [#181](https://github.com/mgd43b/plotroom/pull/181) · [#249](https://github.com/mgd43b/plotroom/pull/249)

R8 uses local lock and volume-backed Compose evidence. R10 and R11 use
the release receipts and exact CI above. R12 uses token issue/revocation,
the local registry persistence and isolation checks, and the sweep's
concurrent-writer and digest tests. [#134](https://github.com/mgd43b/plotroom/pull/134) · [#143](https://github.com/mgd43b/plotroom/pull/143) · [#26 sweep plan](tickets/story-refactor-sweep-plan.md)

## Previous-retro follow-through

Epic 1 is first in the initiative. There is no prior epic retrospective
or preceding action list.

## Action items

1. Before the next separately authorized release, route a bounded
   release-maintenance pass to the release lane. Use the committed lock
   for preview, protect reviewed metadata, make the post-write receipt state
   clear in sanitized diagnostics, and cover label repair and registry
   recovery against fake providers. Keep all immutable provenance checks.
   The release-maintenance follow-up switched preview to the committed lock
   and verified finalization locally with Release Please 17.6.0 and a fake
   GitHub API. The truncated v0.1.0 PR-body fixture recovered immutable
   changelog notes. An injected post-creation response failure recovered
   only after verifying the exact release ID, tag target, and CI attempt.
   Label writes preserve unrelated labels and must verify before handoff.
   The GHCR timeout and transient PyPI receipt issues remain open follow-ups.
2. Route a focused Compose regression follow-up if the coordinator approves.
   Keep the actual armed wake witness and check its resume cursor against
   the delivered sequence. Preserve the pre-recheck timing guarantee.
3. Completed in the canonical closeout: the ticketer updated the #27
   verification checklist with exact-main CI and the image-job witness.

## Decision records

No new standalone ADR is proposed or written. #26 and #50 record the
writer-queue decision. #25 and its plan document the release pinning,
public evidence and recovery path.

## Acceptance verdict

**accepted-with-open-items** against the declared criteria. All 25 leaves
are complete and all seven Done-when lines have exact runtime, CI or public
release evidence. The proposed reliability and verification improvements
are nonblocking and recorded here. The first publication is verified.
No criteria were waived.

## Open questions

The finalization log does not resolve the internal bookkeeping cause.
A future maintenance pass can verify that boundary with the locked
package and fake provider responses.

## Assumptions

- The explicitly selected Epic #1 resolves to epic-server-and-ledger.
  The headless assessment uses the reviewed main pin.
- The machine verdict credits exact worker, CI and public release witnesses.
  This pass repeated no runtime, CI, registry write, deployment or pilot.
- The follow-up dispositions were proposed from evidence. They grant
  no new implementation or operational authority.
