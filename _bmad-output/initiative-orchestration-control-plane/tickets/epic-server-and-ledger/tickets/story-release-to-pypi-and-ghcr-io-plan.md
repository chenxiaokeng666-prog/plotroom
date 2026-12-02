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

> **Superseded by #312 (2026-12-02):** the preview, candidate, propose, finalize and owner-dispatch publish modes, the CI-run proof and the merge hold described below were replaced by plain Release Please. See "Operator notes: plain Release Please" and `docs/releasing.md`.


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

## Operator notes: plain Release Please (from #312, 2026-12-02)

The propose and finalize dispatch modes, the owner-dispatch and CI-run gates, and the merge hold
were replaced by the standard flow. The operator procedure is in
[docs/releasing.md](../../../../../docs/releasing.md#release-plotroom-to-pypi-and-ghcr); in short:

- **Propose.** A push to main runs the pinned `googleapis/release-please-action`, which opens or
  updates the release PR. Release notes come from GitHub (`"changelog-type": "github"`), so `Refs #n`
  footers do not become "closes #n".
- **Release.** Merging the release PR makes Release Please create the tag and GitHub release at the
  merge commit. A later merge to main cannot block or change it: nothing is built from main's tip,
  and Merge gate has no release hold (its Release Please exemption stays).
- **Publish.** The same workflow run builds from the release commit, then publishes GHCR (AMD64 and
  ARM64 index) and PyPI (Trusted Publishing, publisher bound to `release.yml`, environment Any),
  with no dispatch and no pinned inputs. The CI-run proof is gone: the release PR already passed the
  required checks, up to date with main, before it merged.
- **Recover.** Rerun the failed jobs of the run, or dispatch `release.yml` with `tag` set to an
  existing tag of this flow to build and publish it again.
- **PyPI listing lag.** The PyPI job's check waits up to ten minutes (delays of 5, 10, 20, then 30
  seconds) for the verified files to be listed, retries a transient PyPI error, and fails at once on
  a different or yanked file.

## Manual publishing

The build records the full bundle ID, a distribution-only bundle ID and one provenance checksum per
bundle. Each publish job checks the tag against the release commit, the bundle hashes against the
provenance, and the digests for its required files.

GHCR runs first with job-scoped `packages: write`. It checks the saved config digest, root filesystem, platform, source, revision, and version and records the registry manifest digest after pulling that digest and checking image identity and labels. An existing version must match the verified image. PyPI uses the Trusted Publisher for `mgd43b/plotroom` and `release.yml` with environment Any. Its separate job has `id-token: write` and invokes the pinned official publishing action. Existing files must match verified hashes, and only missing files are staged.

PyPI environment Any trusts eligible workflow identities across repository refs. Restrict who can modify and run `release.yml` as part of the repository trust boundary. The registry version must be managed through this workflow to avoid an out-of-band tag race.

### Native image index from 0.1.1

The AMD64 runner builds the wheel, sdist and native image. The ARM64 runner
builds its native image in a separate bundle. Each archive has its own
provenance and checksums. Promotion requires matching source, version and exact
CI attempt from both jobs. GHCR verifies each child by digest and writes one
OCI index to the version tag. The receipt reports the index and both child
digests. PyPI continues to use the AMD64 build's verified distributions.

The release workflow is the exclusive writer for its GHCR staging
references and version tag. If promotion is interrupted after both builds
succeed, audit the stable tag and each content-derived child reference. A
failed-job retry of that workflow run reuses both build outputs.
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

- Run `actionlint .github/workflows/release.yml` and the release and Merge gate suites:
  `uv run pytest tests/test_release_publish.py tests/test_release_index.py tests/test_release_candidate.py tests/test_merge_gate*.py`.
- The next real release is the live check of the Release Please action, the notes and the publish chain.

### First public release (2026-11-28)

Built: [PR #245](https://github.com/mgd43b/plotroom/pull/245) for the Release Please
handoff and [PR #247](https://github.com/mgd43b/plotroom/pull/247) for the reviewed
0.1.0 release source. The [canonical #25 Notes](story-release-to-pypi-and-ghcr-io.md#first-public-release-2026-11-28)
record the release, promotion, public receipts, local smoke, and finalization
disposition. Both registries passed independent public readback.
