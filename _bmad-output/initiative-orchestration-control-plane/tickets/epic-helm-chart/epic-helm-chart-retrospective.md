---
epic: epic-helm-chart
date: 2026-11-29
verdict: accepted-with-open-items
criteria: declared
headless: true
---

# Helm chart retrospective

The local technical acceptance evidence is complete. Matt accepted the
recorded #123 client checks and authorized Epic #11 closeout.

Decision (2026-11-29, Plotroom coordinator chat): Matt said “yes, accept the recorded #123 client checks and close #11. keep deployment and the live pilot deferred.”

## Epic summary

The evidence pin is d6a4b05565f5e92789f6bdcf561f9fc8746a8a82, the reviewed
[#253 merge](https://github.com/mgd43b/plotroom/pull/253).
All seven canonical leaves are done and built. All seven native children
are completed. #125 was verified before #126. There are no pending leaves.
The epic retains its completed historical #125 acceptance link.

The inventory includes the original Requirements and both Done-when lines,
all seven leaves, their index and build plans, PR receipts and CI. The Git
evidence helper measured each recorded baseline window. The windows contain
interleaved work, so the review scopes code attribution to the relevant merged
PRs. The final endpoint is the last delivery merge at the evidence pin.
Full private session logs are outside the evidence set.

| Entry | Issue | Build baseline | Primary delivery or evidence |
| --- | --- | --- | --- |
| 11.1 | #121 | 4f15cb9c | [#185](https://github.com/mgd43b/plotroom/pull/185) |
| 11.2 | #122 | 7e06a751 | [#215](https://github.com/mgd43b/plotroom/pull/215) · [#217](https://github.com/mgd43b/plotroom/pull/217) |
| 11.3 | #123 | ba65727a | [#187](https://github.com/mgd43b/plotroom/pull/187) · [#188](https://github.com/mgd43b/plotroom/pull/188) |
| 11.4 | #124 | 05cf90f8 | [#185](https://github.com/mgd43b/plotroom/pull/185) |
| 11.5 | #125 | 286fdee5 | [#251](https://github.com/mgd43b/plotroom/pull/251) · [#252](https://github.com/mgd43b/plotroom/pull/252) · [#253](https://github.com/mgd43b/plotroom/pull/253) |
| 11.6 | #126 | 6549f1c5 | [#253](https://github.com/mgd43b/plotroom/pull/253) |
| 11.7 | #127 | 731e07b2 | [#213](https://github.com/mgd43b/plotroom/pull/213) |

| Entry | Derived Git range |
| --- | --- |
| 11.1 | 4f15cb9c..05cf90f8 |
| 11.4 | 05cf90f8..ba65727a |
| 11.3 | ba65727a..731e07b2 |
| 11.7 | 731e07b2..7e06a751 |
| 11.2 | 7e06a751..286fdee5 |
| 11.5 | 286fdee5..6549f1c5 |
| 11.6 | 6549f1c5..d6a4b055 |

## Findings

The BMad lenses reviewed the merged install/backup and OCI publication
boundaries. The source chart keeps the daemon, data volume, token Job and
backup scheduling separate. OCI preparation reuses the existing reviewed
release and immutable runtime image. Exact CI's Helm and core dependency
checks passed. Claims about duplicate code and aggregate churn are limited
to these attributed paths.

| Finding | Source and disposition |
| --- | --- |
| The README release overview still describes chart publication as separately tracked while its Helm section records the public chart. | README at d6a4b055, lines 100–102 and 224–228. The README overview now links to the verified public chart. |
| The kind smoke established a bound ReadWriteOnce claim and persistence after replacement. The claim inherits the cluster storage class when left unset. That witness does not establish actual block backing. | deploy/helm/templates/data.yaml and [#127 evidence](tickets/story-end-to-end-suite-over-the-epic-s-done-when.md). Retain the earlier limit on #127. The separate local block-backed witness below establishes the required backing. |
| The real client/bridge evidence is complete as an agent-run test. The acceptance audit reserved an owner decision, and Matt accepted the recorded checks on November 29. | [#188](https://github.com/mgd43b/plotroom/pull/188), [#193](https://github.com/mgd43b/plotroom/pull/193), [#123](https://github.com/mgd43b/plotroom/issues/123). The exact #123 disposition is recorded above and in its canonical story. |
| Promotion verifies the remote manifest and config against the approved bundle. A later public pull verified this release's actual layer bytes. Checking the digest-pinned layer in promotion and refreshing volatile proof immediately before a first write would improve future receipt reliability. | deploy/chart_release.py lines 437–473 and 533–559. Proposed future promotion tests and bounded readback, preserving visibility and permission boundaries. No mismatch was observed in the verified publication. |
| The published chart's default install proves its pinned runtime and readiness. Source fixtures prove persistence, backup, and Secrets separately. Bundle tests stub the rendered verifier, leaving room for negative cases on optional and init workloads. | deploy/chart_release.py lines 298–338, tests/test_chart_release.py lines 241–244, deploy/chart_oci_smoke.py lines 103–164. Record a nonblocking packaged-render regression follow-up with no broader public claim. |
| The primary claim lacks the backup claim's retain annotation. The backup documentation covers its own lifecycle, while primary-data removal depends on Helm ownership and underlying reclaim policy. | deploy/helm/templates/data.yaml, deploy/helm/templates/backup.yaml lines 3–7, docs/running.md lines 189–195. Future documentation follow-up only. No retention policy change or observed data-loss event. |

## Behavior verification

| Original criterion or component | Evidence at the reviewed pin |
| --- | --- |
| R1 and Done-when 1 — one replica, Recreate, readiness and persisted data | Exact #185 Helm verified one Recreate replica, bound RWO claim, token Job and authenticated snapshot. A recorded event survived pod replacement. #127 repeated readiness, SDK and bridge smoke. The separate block-backed test below completes the local backing evidence. [#185 Helm](https://github.com/mgd43b/plotroom/actions/runs/45510847317/job/138857860127) · [#127 Helm](https://github.com/mgd43b/plotroom/actions/runs/45925376913/job/140265343705) |
| R1 — mounted app Secret and optional scheduled backups | #122's fresh local kind daemon read the selected read-only App key as non-root, projected the dedicated repo and passed readiness with a clean credential scan. #124 verified the separate backup claim and two retained, reopenable backups per project. [#217](https://github.com/mgd43b/plotroom/pull/217) · [#185](https://github.com/mgd43b/plotroom/pull/185) |
| R1 — public OCI publication | Chart 0.1.0 OCI manifest sha256:18214af6c7b9b8b47bdd5235c9f437bec9ca38bc0ffa11d024f3a41f1b46a00e and archive SHA-256 798cab753927ac799e9522b9b2b75c1668c614dd9abc7e0b683a11b6303d3c0f matched the reviewed candidate and public anonymous pull. A fresh cluster installed by public manifest digest, pulled the immutable amd64 image and passed HTTP 200 /readyz. The successful cluster had a native ARM64 control plane with Docker emulating the unchanged amd64 app. Both that fixture and the failed emulated control-plane bootstrap fixture were cleaned. [Promotion](https://github.com/mgd43b/plotroom/actions/runs/46273989735) · [#125 receipt](https://github.com/mgd43b/plotroom/issues/125) |
| R2 and Done-when 2 — real MCP clients and bridge | Claude Code 2.1.323 called snapshot on the chart. Codex CLI 0.169.0 sent and received a message through the actual outside-kind bridge, acknowledged its receipt, and used the returned lane in a snapshot against the same chart. The scripted earlier bridge round trip is distinct. Matt accepted the recorded checks on November 29. [#187](https://github.com/mgd43b/plotroom/pull/187) · [#188](https://github.com/mgd43b/plotroom/pull/188) · [#123 Notes](https://github.com/mgd43b/plotroom/issues/123) |

The exact [#253 push CI](https://github.com/mgd43b/plotroom/actions/runs/46276023306)
passed both locked Python jobs, image and Helm. The retrospective uses the exact CI and recorded worker runtime receipts.

### Dedicated local block-volume witness (2026-11-29)

On exact main d6a4b05565f5e92789f6bdcf561f9fc8746a8a82, a disposable ARM64
Linux VM attached a dedicated virtual block disk separate from the root disk.
A single-node kind cluster installed the exact public chart 0.1.0 by its
OCI manifest digest. It ran the same published amd64 application image.
The fixture selected a static ReadWriteOnce Filesystem PV backed by an
ext4 partition on the dedicated disk. The bound claim matched the selected PV
and node affinity. The worker captured these observations from the local
fixture. The CI and chart receipt links establish the reviewed base and
artifact identity.

| Observation | Before replacement | After replacement |
| --- | --- | --- |
| VM partition and kind node mount backing the Bound RWO PV | Dedicated ext4 block device 253:17 | Same bound PV |
| Pod /data mount and project SQLite file | Both on device 253:17 | Same device on a different pod UID |
| Recreate deployment and /readyz | One ready replica, HTTP 200 | One ready replica, HTTP 200 |
| Authenticated decision | Recorded and read back | Same decision recovered |

An initial guest emulator fault cleared after an update inside the
disposable VM. The chart and image bytes remained unchanged. The worker verified removal
of the kind cluster, VM, dedicated disk and scratch. This proves backing
on a disposable local block device. Hosted provider backing remains
outside this witness. [Reviewed main CI](https://github.com/mgd43b/plotroom/actions/runs/46276023306) · [Exact public chart receipt](https://github.com/mgd43b/plotroom/issues/125)

## Previous-retro follow-through

Epic #10 recorded no new implementation actions. Its existing #171/#172
follow-ups were completed before closure. There is no open action to carry
from that retrospective. [Search retrospective](../epic-search/epic-search-retrospective.md)

## Action items

1. Completed: record Matt’s explicit #123 acceptance in its canonical story
   and this retrospective.
2. The documentation closeout records the completed local block-device
   witness and corrects the README public chart link.
3. Keep optional promotion/readback, packaged workload coverage, and storage
   lifecycle documentation as future Helm/release maintenance. The coordinator
   can route them separately.

## Decision records

No new ADR is proposed. The existing separate backup
volume and one-replica decisions are recorded in the epic, #124 and their
plans. The controlled local storage witness does not select a hosted provider.

## Acceptance verdict

**accepted-with-open-items** against declared R1/R2 and both Done-when
criteria. All seven leaves are complete, the local block-backed witness
met the storage criterion, and Matt accepted the recorded real-client
checks. The remaining promotion, packaged workload and storage lifecycle
follow-ups are nonblocking. Deployment and the live pilot remain deferred.

## Open questions

No open decision remains for this epic’s local acceptance.

## Assumptions

- Epic #11 was explicitly selected. The evidence and review use the exact
  pinned main and verified public receipts.
- Local validation is scoped to throwaway fixtures. The hosted rollout and
  live pilot remain deferred. No PVC access mode is treated as a backing-type claim.
