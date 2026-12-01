---
title: Prepare and publish the first Plotroom release
type: feature
ticket: 11
created: '2026-11-28'
status: built
baseline_revision: 'ecbdc394ce93cbd22cd9d4346eb4049898efba6d'
route: full
route_source: auto
risk: medium
lenses_ran: []
review_loop_iteration: 0
context: []
---

<frozen-after-approval>

## Intent

Produce a verified release candidate for an explicitly reviewed main commit. Retain the read-only Release Please preview. The manual publishing path takes a separately approved tag and promotes verified artifacts.

## Boundaries & Constraints

The candidate check can read GitHub build evidence and fetch public dependencies. It can build and run private disposable fixtures. Repository writes, registry credentials, release creation, tags, and deployments are outside candidate mode.

</frozen-after-approval>

## Code Map

- `.github/workflows/release.yml` selects the default preview, opt-in candidate check, or separately requested publishing.
- `deploy/release_candidate.py` validates the run and required jobs by attempt, archives tracked objects in an isolated Git directory, builds the artifacts, and exercises their runtime entry points.
- `.github/workflows/ci.yml` supplies push CI evidence. `Dockerfile` is the image build input. `uv.lock` supplies hashed Python runtime dependencies.

## Tasks & Acceptance

- Given the current main SHA and a matching successful push run of CI, when a candidate is requested, then it builds from archived tracked source and checks the Python metadata against the reviewed version, lockfile, and release manifest.
- Given incomplete, stale, or unsuccessful CI proof, when candidate mode starts, then it fails before building and emits no candidate directory.
- Given valid proof and a version agreement, when the candidate builds, then the wheel and sdist agree, the clean wheel install answers loopback readiness and authenticated MCP, and the local image answers readiness on its isolated network.
- Given successful checks and stable CI proof, when the candidate finishes, then provenance identifies the repository, full SHA, version, CI run and attempt, image ID and platform, committed verifier SHA, and the sorted SHA-256 artifact checksums.

## Implementation Notes

The runner writes the candidate directory to temporary storage and prints the provenance. For a local run, set `--output` to a new directory outside the checkout to retain the files. The workflow uses read permissions and has no artifact upload step.

## Release Please operator modes

- **Propose.** Dispatch only `propose_release` on owner-reviewed main with the current SHA, the current version, and the exact successful main push CI run. The locked Release Please CLI package applies the proposal-only behavior of `skip-github-release`. Proposal planning reads reviewed files by SHA and checks the head on every commit-history page. Both proposal and overflow-note writers refuse a different base commit. The one Python component uses its separate Release Please PR branch and keeps a bare `v` tag. Repository Settings > Actions > General > Workflow permissions currently blocks GitHub Actions from creating or approving pull requests. Enable that setting only with separate owner authorization before the first proposal. CI on a PR opened by the default token may require the eligible maintainer's workflow approval in the PR. The clerk reviews and merges the release PR through the normal gate.
- **Finalize.** After the reviewed merge and green CI on that exact current main tip, dispatch only `finalize_release` with the reviewed PR number, SHA, new version, matching v-tag, and CI run. The locked Release Please CLI package applies the same release-only behavior as `skip-github-pull-request`. Its manifest planner must return exactly the reviewed root release. The adapter rechecks the approved CI attempt and GitHub state and passes that one plan to Release Please's writer. It verifies the release and actual tag target before emitting the version, tag, SHA, and attempt to this same run's artifact builder. An exact existing release can resume through the verified receipt and repair interrupted release PR labels. A matching tag with a missing release can complete via the reviewed plan. Conflicts fail closed.
- **Publish or recover.** The existing explicit `publish` dispatch still consumes an existing approved tag using its original gates. Finalization feeds these same verified jobs through workflow dependencies. Promotion does not depend on a tag or release event starting a second run.
- **Merge hold.** Finalize and publish build from main's tip, so nothing may merge between the release PR's merge and the end of the release run (0.1.2 lost its commit's CI run to a README merge in that gap). `Merge gate` refuses every PR while a merged Release Please PR is labeled `autorelease: pending` or a `Release finalize` or `Release publish` run of `release.yml` is queued or running; the run's end re-runs the gate of every open PR. Dispatch finalize promptly after the release PR merges. If a release cannot finalize (for example a red release commit), the owner removes the `autorelease: pending` label from the merged PR, or uses the ruleset bypass for the fix, so main does not stay frozen. After a failed publish run, rerun its failed jobs before anything else merges, or main moves and the rerun's main-tip check fails.
- **PyPI listing lag.** The PyPI job's check waits up to ten minutes (delays of 5, 10, 20, then 30 seconds) for the verified files to be listed, retries a transient PyPI error, and fails at once on a different or yanked file. On timeout it names the missing files.

References for permissions and default-token events are the [Release Please action](https://github.com/googleapis/release-please-action#workflow-permissions) and [GitHub Actions workflow trigger documentation](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow). The proposal and finalize jobs have separate scopes. PyPI and GHCR permissions remain confined to their publishing jobs.

## Manual publishing

The repository owner dispatches `release.yml` on main with `publish=true`, `candidate=false`, the exact reviewed SHA, stable non-seed version, existing matching v-tag, and successful main push CI run. The gate resolves the tag to the commit and rechecks the same current CI attempt before the verified bundle moves to either publish job. The build records the full bundle ID, a distribution-only bundle ID, one shared provenance checksum, and the CI attempt. Each publish job checks its pinned artifact and the provenance and digests for its required files.

GHCR runs first with job-scoped `packages: write`. It checks the saved config digest, root filesystem, platform, source, revision, and version and records the registry manifest digest after pulling that digest and checking image identity and labels. An existing version must match the verified image. PyPI uses the pending Trusted Publisher for `mgd43b/plotroom` and `release.yml` with environment Any. Its separate job has `id-token: write` and invokes the pinned official publishing action. Existing files must match verified hashes, and only missing files are staged.

After a partial failure with the reviewed SHA still current and the same CI attempt, rerun the failed publishing job within the same workflow run to reuse the successful build job's artifact ID and provenance. If the artifact expired, compare independently verified bytes and existing registry state before attempting a new build. A conflicting immutable file or a different image fails closed. Eligible owner publishing dispatches share one concurrency group. The read-only PyPI receipt check stays bound to the verified build attempt so it can finish if main advances after upload. The registry version must be managed through this path to avoid an out-of-band tag race.

The actual release requires separate authorization. PyPI environment Any trusts eligible workflow identities across repository refs. Restrict who can modify and run `release.yml` as part of the repository trust boundary. GHCR first publishes packages with private visibility. Public digest-pull acceptance requires an authorized visibility decision. After promotion, verify `uvx plotroom serve` and pull the GHCR image by the recorded digest before completing #25. Release and tag creation remain separate operations.

### Native image index from 0.1.1

The AMD64 runner builds the wheel, sdist and native image. The ARM64 runner
builds its native image in a separate bundle. Each archive has its own
provenance and checksums. Promotion requires matching source, version and exact
CI attempt from both jobs. GHCR verifies each child by digest and writes one
OCI index to the version tag. The receipt reports the index and both child
digests. PyPI continues to use the AMD64 build's verified distributions.

The serialized release workflow is the exclusive writer for its GHCR staging
references and version tag. If promotion is interrupted after both builds
succeed, audit the stable tag and each content-derived child reference. With
the same current main, CI attempt, and original artifacts, a separately
authorized failed-job retry of that workflow run reuses both build outputs.
A conflicting index or child stops the release. The published 0.1.0 app image
continues to resolve to its original single-platform manifest.

## Verification

- Run the candidate entry point against the current reviewed main SHA with successful push CI.
- Pass an unrelated CI run and a mismatched version. Both must fail without a candidate directory.
- Run `actionlint .github/workflows/release.yml` and Ruff on `deploy/release_candidate.py`.

## Local evidence

- The complete candidate command passed at `ad13e7c72683463fc89d841497aa93647d6b2b74` with version `0.0.0` and successful main push CI run `46158892557`, attempt 1.
- Python 3.14.10 installed the wheel with the locked runtime dependencies. The installed CLI answered loopback readiness and an authenticated stdio snapshot. The Linux arm64 image built from the same revision and passed container-local readiness.
- SHA-256 verification passed for the wheel, sdist, and saved image. The saved image labels identify the reviewed source SHA and version.
- Wrong run, version, and checkout SHA each failed without emitting an output directory. Ruff and actionlint passed.

## Review follow-up

The check reads main after verifying all required jobs for the exact CI attempt. An isolated Git directory excludes local replacement refs and archive attributes. The installed-wheel smoke runs a copy of the committed verifier. The container check binds readiness to the installed version and saves the verified image ID. Output accepts exactly three regular artifacts and is staged beside the destination for atomic placement.

Build, install, smoke, and Docker commands use disposable credential and home paths. After reading the historical job results, the check confirms the CI attempt is still current before reading main again. The nine review regressions cover local archive overrides, skipped jobs, a moving CI attempt or main ref, atomic output placement, symlink artifacts, and failure during container cleanup.

## Publishing verification

- The focused suites exercise owner and ref eligibility, annotated and lightweight tag resolution, stale CI evidence, manifest and file tampering, PyPI partial publication, and GHCR first-write and retry behavior.
- The promotion checks bind the approved bundle to the saved image configuration and root filesystem independently of Docker’s storage-specific image ID. The reviewed workflow uses distinct scoped publishing jobs and the default preview still performs its read-only dry run.

## Release Please verification

- Run the focused Python candidate, publish, and Release Please guard suites on locked Python 3.14 and 3.15.
- For local Node tests, run `(cd deploy/release-please && npm ci --ignore-scripts --no-audit --no-fund)`
  from the repository root. Then run `node --test tests/test_release_please_finalize.cjs`
  and `actionlint` on both workflows.
- Exercise the pinned Release Please package with fake GitHub calls and verify its Python package configuration updates the editable lock entry and plans the bare v-tag from the component PR.

The locked Release Please package was exercised locally with a fake GitHub API. It produced the component PR, bumped project, lock and manifest versions, and finalized the requested bare v-tag. The before-write tests exercise stale base SHAs, wrong or extra proposals, draft conflicts, and interrupted label repair. The first-release registry smoke is recorded below.

### First public release (2026-11-28)

Built: [PR #245](https://github.com/mgd43b/plotroom/pull/245) for the Release Please
handoff and [PR #247](https://github.com/mgd43b/plotroom/pull/247) for the reviewed
0.1.0 release source. The [canonical #25 Notes](story-release-to-pypi-and-ghcr-io.md#first-public-release-2026-11-28)
record the release, promotion, public receipts, local smoke, and finalization
disposition. Both registries passed independent public readback.
