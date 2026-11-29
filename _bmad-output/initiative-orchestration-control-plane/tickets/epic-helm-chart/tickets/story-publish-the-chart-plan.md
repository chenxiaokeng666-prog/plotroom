---
title: 'Prepare the OCI chart release'
type: feature
ticket: 5
created: '2026-11-28'
status: built
baseline_revision: '286fdee5a05bfcc92f5cb157841e305a858d804b'
route: full
route_source: auto
risk: high
review: quick
review_source: pinned
lenses_ran: [quick]
review_loop_iteration: 0
context: []
---

<frozen-after-approval reason="human-owned intent">

## Intent

Prepare Plotroom 0.1.0 for Helm OCI publication and credential-free kind acceptance. Provide a read-only candidate and an opt-in owner promotion of the exact candidate bytes.

## Boundaries & Constraints

**Always:** Use the separate coordinate `oci://ghcr.io/mgd43b/charts/plotroom`. Bind the packaged default to the public linux/amd64 image `ghcr.io/mgd43b/plotroom:0.1.0@sha256:04b98397d15586fa37e7f77d5b15f35ad937282ec4cdb9fa090c4e3aa86540f3`, released from `c5033a8d84662954237b68d0394eef45e235dee4`. Maintainer name and URL use `mgd43b` and `https://github.com/mgd43b`. Keep source-chart local defaults and explicit smoke overrides. Promotion must require owner, triggering owner, repository, main dispatch, exact reviewed green main SHA, candidate workflow/artifact and checksum, chart/app version, and matching released image. Restrict package writes to promotion. Fail closed on unknown registry status and existing conflicting chart bytes. Serialize promotion across runs.

**Out of scope:** Live publishing workflow dispatch, changing GHCR chart visibility or credentials, tags or releases, deployment, live pilot, issue writes or changing PyPI/image publication. No PR, remote mutation, or dispatch during implementation. Use only the existing isolated worktree. Local registry work may create and remove its own resources. The owner will perform visibility after future authorized publication.

</frozen-after-approval>

## Code Map

- `deploy/release_candidate.py` provides `prove`, `archive`, `check_version`, GitHub API, subprocess and restricted environment helpers. Reuse the four exact main push jobs and their CI attempt proof.
- `deploy/release_publish.py` supplies digest and HTTP registry verification patterns. Its owner workflow/tag rules apply to Python release and stay in place. A chart SHA can postdate the released image SHA.
- `deploy/helm` has existing helpers, chart metadata version, fixture local image defaults, and kind behavior. Generate release values in archived scratch source; keep checkout values and all templates compatible.
- `.github/workflows/ci.yml` pins Helm 4.3.2, kind 0.33.0 and kubectl 1.37.0. New manual chart path uses those versions and repository action pinning conventions.

## Tasks & Acceptance

- [x] `deploy/helm/Chart.yaml` adds release appVersion and public maintainer profile.
- [x] `deploy/chart_release.py` builds from the archived reviewed SHA. Verify public image tag manifest digest, config digest, version/source/revision/platform and exact GitHub release tag. Lint, template, package, and checksum once. Emit candidate provenance binding run ID/attempt, chart SHA, source SHA, CI run/attempt, image digest, version and expected coordinate. Check package metadata and immutable default image.
- [x] `.github/workflows/chart-release.yml` is workflow_dispatch only, with read-only candidate job and owner-only serialized promotion job. The latter takes reviewed candidate run/artifact and checksum, checks trusted exact workflow/run/attempt/artifact association and bundle bytes, and re-proves main/image immediately before writes. Accept an existing version only if its Helm chart layer matches the reviewed package with supported manifest/config/media. Look up before pushing, refuse ambiguous status, verify push receipt and remote manifest. Document that an external publisher must not race this workflow.
- [x] Add a focused local OCI push/pull/byte check and credential-free OCI kind install/readiness procedure using a fresh named registry and isolated config. Run it in the Ubuntu amd64 read-only candidate; use local registry proof without released-image execution on the ARM host if necessary. Upload candidate only after proof. Registry cleanup must be scoped to fixture resources.
- [x] `tests/test_chart_release.py` covers context, CI or provenance mismatch, corrupt bundle, unavailable registry, conflicting existing package, exact existing no-op and normal first push with fake boundaries. `README.md` describes inputs, future owner-authorized chart push, visibility and anonymous kind /readyz proof.
- Given a successful candidate, when the owner promotes its inspected package SHA from the same still-green main, then promotion can push only those bytes once to the distinct chart coordinate.
- Given a changed SHA, unverified runtime image, tampered artifact, unknown registry response or unrelated existing chart, when promotion is attempted, then no chart push occurs.
- Given a clean Ubuntu amd64 kind and fixture OCI registry, when the exact archive is installed anonymously, then its own pinned image is pulled without credentials and readiness passes.

## Implementation Notes

- The packaged image uses the released tag and digest together. Explicit source-chart fixture overrides retain their existing behavior.
- Verified the public tag and released image in read-only requests. The ARM64 host verified the archive round trip through a fresh local registry. The native amd64 kind path was wired into the read-only candidate workflow. Its verified result is recorded below.
- The registry tag-list and last main-tip regression cases passed alongside the existing Python release proof tests.

## Plan Change Log

## Review Triage Log

- High, patch. Distribution can return MANIFEST_UNKNOWN for an occupied index tag excluded by Accept. Verify tag absence separately before publication.
- High, patch. Registry lookup and Helm login occurred after the final main proof. Move login earlier and verify current main immediately before Helm push.

## Verification

- `uv run --locked --python 3.14 python -m pytest tests/test_chart_release.py tests/test_release_candidate.py tests/test_release_publish.py` and the same with 3.15.
- `actionlint .github/workflows/chart-release.yml`, Helm lint/template/package and local OCI round trip. Credentials, cluster and registry config must stay in the temporary fixture. An Ubuntu amd64 candidate can execute the installed public image. Do not dispatch it from this lane.

### Public OCI chart acceptance (2026-11-29)

Built: [PR #251](https://github.com/mgd43b/plotroom/pull/251) for guarded chart
promotion and [PR #252](https://github.com/mgd43b/plotroom/pull/252) for candidate
registry readiness. Candidate 46224429347 attempt 1 passed local OCI packaging,
pull and amd64 kind readiness on the exact green chart source. Promotion
46273989735 attempt 1 and the subsequent credential-free public digest install
passed. See the [story acceptance Notes](story-publish-the-chart.md#public-oci-chart-acceptance-2026-11-29)
for exact pins, public receipt, readiness and both fixture dispositions.
