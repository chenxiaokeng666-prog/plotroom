---
title: 'Reconcile deferred Helm chart findings'
type: chore
ticket: '6'
created: '2026-11-29'
status: built
baseline_revision: '6549f1c580ec07e9bdf2e6196a8402d150eca726'
route: oneshot
route_source: auto
risk: low
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent">

## Intent

Reconcile the deferred Helm chart findings for [#126](https://github.com/mgd43b/plotroom/issues/126), with local cleanup for any confirmed outstanding defect. Keep the publication and anonymous install evidence required by [#125](https://github.com/mgd43b/plotroom/issues/125).

</frozen-after-approval>

## Implementation Notes

The five prerequisites are #121–#125. #121–#124 are closed. The local Helm cleanup review found the following dispositions in the build plans, merged changes, and native review threads.

| Scope | Disposition at the audited revision |
| --- | --- |
| Chart install and backup | The tracer preserves the data lock through replacement, handles Service-first environment isolation, and keeps the fixture bearer in a private handoff. The backup path validates the mount before startup, drains in-flight copies before releasing the lock, and checks project binding and retention. Disabling the scheduler retains the backup PVC, and a deterministic suffix bounds long CronJob names. The shared PR also settled bridge lease timing, backlog filtering, relay argument handling, and plan housekeeping. [#185](https://github.com/mgd43b/plotroom/pull/185) · [Tracer plan](story-tracer-helm-install-runs-plotroom-as-one-replica-plan.md) · [Backup plan](story-scheduled-backups-plan.md) |
| Chart clients and bridge | Older values, Host parsing, and bridge token validation were addressed during build. The Helm bridge job now uses runtime-only dependencies. The real-worker evidence links a bridge round trip to the same chart's authenticated snapshot. [#187](https://github.com/mgd43b/plotroom/pull/187) · [#188](https://github.com/mgd43b/plotroom/pull/188) |
| Per-project Secrets | The chart and daemon distinguish Secret mapping validation from endpoint checks. Malformed or unresolvable key paths return controlled errors. The separate local kind acceptance records mounted App authentication, readiness, and a credential scan. [#215](https://github.com/mgd43b/plotroom/pull/215) · [#217](https://github.com/mgd43b/plotroom/pull/217) |
| Local kind evidence | The suite verifies a bound RWO claim and data surviving replacement. The Helm epic still carries the block-volume criterion. The owner-approved local witness leaves hosted backing unverified. The canonical/native completion ordering was resolved in review. [#213](https://github.com/mgd43b/plotroom/pull/213) · [Local evidence](story-end-to-end-suite-over-the-epic-s-done-when-plan.md) |
| OCI release preparation | The merged workflow verifies exact candidate run and artifact metadata before download, then checks the archive. The anonymous procedure compares the public version tag with the promotion receipt before digest-pinned install. The build review also addressed occupied tags and main-tip verification immediately before push. [#251](https://github.com/mgd43b/plotroom/pull/251) · [Publication plan](story-publish-the-chart-plan.md) |
| Release follow-through | The loopback OCI smoke now retries transient registry connection resets with a bounded probe and surfaces other errors. The Release Please review settled standalone test setup, the first recovery result's verification flag, and verified-release label repair. [#252](https://github.com/mgd43b/plotroom/pull/252) |

The sweep required an evidence update. All reviewed findings were addressed in the implementation PRs above. The public publication and anonymous kind install required by #125 are recorded in the [publication story](story-publish-the-chart.md). Native closeout follows the exact merged CI check, with #125 first.

## Plan Change Log

## Review Triage Log

- Independent review confirmed the prerequisite and local evidence boundary. It identified two already-resolved backup details to include in the disposition above.

## Verification

- The audited main passed both locked Python jobs, image, and the Helm job including lint, render, kind install/restart, backups, and the bridge. [Exact-main CI](https://github.com/mgd43b/plotroom/actions/runs/46223819340)
- The chart release, project Secret, backup, candidate, and publication suites passed 116 tests each on locked CPython 3.14.10 and 3.15.2. Helm lint and rendering with the token Job enabled passed with Helm 4.3.2. Actionlint passed for CI, chart release, and release workflows.
- [Promotion attempt 1](https://github.com/mgd43b/plotroom/actions/runs/46273989735) published chart `0.1.0` with manifest `sha256:18214af6c7b9b8b47bdd5235c9f437bec9ca38bc0ffa11d024f3a41f1b46a00e`. A fresh kind install used the public digest-pinned chart without registry credentials and passed `/readyz`. The archive SHA-256 was `798cab753927ac799e9522b9b2b75c1668c614dd9abc7e0b683a11b6303d3c0f`.
- Built: [sweep and completion commit](https://github.com/mgd43b/plotroom/commit/7ff64a566e470c6d04c8ae4d625ec36408dc4fdf).
