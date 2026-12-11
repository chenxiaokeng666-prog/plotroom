# Releasing and publishing

Maintainer procedures for publishing Plotroom artifacts. Back to the [README](../README.md).

## Release Plotroom to PyPI and GHCR

Releasing is standard [Release Please](https://github.com/googleapis/release-please-action), in
[`release.yml`](../.github/workflows/release.yml). There are no dispatch inputs to pin and no steps
to run by hand.

1. **Every push to `main`** runs Release Please, which opens or updates the release PR
   (`release-please--branches--main--components--plotroom`) with the version bump in
   `pyproject.toml`, `uv.lock` and `.release-please-manifest.json`, and the notes in `CHANGELOG.md`.
   Conventional commit types pick the version. The notes come from GitHub's release notes
   (`"changelog-type": "github"` in [`release-please-config.json`](../release-please-config.json)),
   which list pull requests and ignore commit footers, so a `Refs #n` footer never becomes
   "closes #n" and merging the release PR closes no issues.
2. **Merge the release PR** like any other (Merge gate passes it without a Kody review, see
   [auto-merge](auto-merge.md)). Release Please then creates the tag and the GitHub release at the
   merge commit.
3. **The same run publishes that commit**: it builds the wheel, sdist and the AMD64 and ARM64
   images natively, smoke-tests them, pushes the OCI index to `ghcr.io/mgd43b/plotroom`, uploads the
   distributions through PyPI Trusted Publishing, and checks that PyPI lists the same hashes.
   Merges that land after the release PR do not matter: the build uses the release commit.
   Publishing does not wait for CI on that commit; the release PR already passed the required
   checks up to date with `main`.
4. **Check the result.** The run's jobs are green, the version is on PyPI, and the image tag
   `ghcr.io/mgd43b/plotroom:<version>` lists both platforms.

Hand edits to the release PR's `CHANGELOG.md` last only until the next push to main, when Release
Please rewrites the PR; edit it just before merging.

**If publishing fails,** rerun the failed jobs of that run (rerunning everything does nothing: the release already exists); a registry that already holds the exact
verified files is accepted and anything different fails closed. If the artifacts expired, dispatch
**Release** on `main`, only when no run for that tag is still publishing, with `tag` set to the release tag (for example `v0.2.1`). It refuses a tag that has no published GitHub release or whose commit is not on `main`, then builds that
tag's commit again and publishes the same way. Run it on `main`; any other ref publishes nothing. If GHCR already holds the index and the artifacts have
expired, a rebuild can differ from it (base images move) and GHCR refuses it; likewise a rebuilt wheel can differ from one PyPI already has and the build refuses it, so rerun failed jobs
while the run's artifacts last (GitHub keeps them 90 days). This works only for tags released with this flow: an
older tag's commit lacks the scripts the dispatch runs.

One-time repository settings (owner only):

- **Secret `UPDATE_BEHIND_TOKEN`** (already set): one fine-grained personal access token for this
  repository with Contents and Pull requests read and write serves both this workflow and
  [`update-behind.yml`](../.github/workflows/update-behind.yml). A release PR opened with the default
  `GITHUB_TOKEN` starts no CI or Merge gate, so the required checks never appear; with the token
  they do. Without it the workflow still runs, and a person closes and reopens the release PR to
  start its checks.
- **Actions can open pull requests** (Settings, Actions, General, workflow permissions): on.
- **PyPI**: the trusted publisher for `plotroom` names the workflow `release.yml`, environment Any.
  Publishing stays in that file for this reason.

## Prepare and publish the Helm chart

The chart release workflow reads the version, image digest, and platforms from
the [committed chart target](../deploy/chart_release_target.json) and packages the
chart for `oci://ghcr.io/mgd43b/charts/plotroom`. The package pins the public
image by digest. The chart under `deploy/helm` defaults to the local fixture image.
The target's `version` is the Plotroom app version, used for the chart's `version` and
`appVersion`, the image tag and the `v<version>` release tag.

1. On the latest reviewed `main`, manually run **Chart release** in
   `candidate` mode with `reviewed_sha`, `reviewed_version` from the target,
   and `ci_run` (the successful push CI run ID for that SHA). The read-only
   candidate verifies the public image and release tag, then packages once on
   native amd64. It checks the archive through a local OCI round trip and a
   credential-free kind install with `/readyz`, then uploads the archive,
   `SHA256SUMS`, and `provenance.json`. For a two-platform target, the same
   archive must also pass those checks on native arm64.
2. Download and review the candidate artifact. Independently compute the
   SHA-256 of `plotroom-<version>.tgz` and compare it with `SHA256SUMS` and the
   provenance. With explicit owner authorization, the repository owner
   can run **Chart release** in `promote` mode on the same current `main`.
   Reuse the three reviewed inputs and supply `candidate_run`,
   `candidate_attempt`, `candidate_artifact` (the artifact ID), and
   `package_sha256` (the lowercase archive checksum). Promotion verifies
   the candidate and current CI again. An existing version is accepted only
   if its chart layer matches the reviewed archive. Use this workflow as the
   sole publisher for this chart coordinate so another publisher cannot
   race the registry check and push.
3. After publication, confirm the chart package is public. Match the public
   version tag to the promotion digest and install anonymously on a fresh,
   disposable kind cluster on each required native architecture. Use
   Helm 4.3.2, kind 0.33.0, and kubectl 1.37.0.

For the historical chart `0.1.0`, the recorded anonymous install passed readiness on a
native ARM64 kind control plane with Docker emulating the pinned amd64 image.
The earlier emulated amd64 control plane failed during bootstrap. See the
[verified publication and install evidence](../_bmad-output/initiative-orchestration-control-plane/tickets/epic-helm-chart/tickets/story-publish-the-chart.md#public-oci-chart-acceptance-2026-11-29).
Use the promoted chart version and manifest digest with an empty registry
configuration. Run this recipe on a standard native release runner with Docker
available on its default local socket.

```bash
(
set -euo pipefail
fixture=$(mktemp -d)
cluster="plotroom-oci-$(basename "$fixture" | tr -cd '[:alnum:]' | tr '[:upper:]' '[:lower:]')"
export KUBECONFIG="$fixture/kubeconfig"
export DOCKER_CONFIG="$fixture/docker"
export HELM_CONFIG_HOME="$fixture/helm"
export HELM_REGISTRY_CONFIG="$HELM_CONFIG_HOME/registry.json"
export KIND_EXPERIMENTAL_PROVIDER=docker
unset DOCKER_HOST DOCKER_CONTEXT DOCKER_DEFAULT_PLATFORM HELM_KUBEAPISERVER HELM_KUBETOKEN
mkdir "$DOCKER_CONFIG" "$HELM_CONFIG_HOME"
printf '{"auths": {}}\n' > "$DOCKER_CONFIG/config.json"
cp "$DOCKER_CONFIG/config.json" "$HELM_REGISTRY_CONFIG"
trap 'kind delete cluster --name "$cluster" --kubeconfig "$KUBECONFIG"; rm -rf -- "$fixture"' EXIT

# Use the version and digest from the reviewed promotion receipt.
chart_version='REPLACE_WITH_PROMOTED_CHART_VERSION'
manifest_digest='sha256:REPLACE_WITH_PROMOTION_MANIFEST_DIGEST'
target_platform='linux/REPLACE_WITH_REQUIRED_ARCH' # amd64 or arm64
chart='oci://ghcr.io/mgd43b/charts/plotroom'

architecture() {
  case "$1" in
    amd64|x86_64) printf 'amd64\n' ;;
    arm64|aarch64) printf 'arm64\n' ;;
    *) return 1 ;;
  esac
}

target_arch=${target_platform#linux/}
test "$target_platform" = "linux/$(architecture "$target_arch")"
test "$(architecture "$(uname -m)")" = "$target_arch"
read -r docker_os docker_arch <<< "$(docker info --format '{{.OSType}} {{.Architecture}}')"
test "$docker_os/$(architecture "$docker_arch")" = "$target_platform"

receipt=$(helm pull "$chart" --version "$chart_version" --destination "$fixture" 2>&1)
tag_digest=$(sed -n 's/^Digest: //p' <<< "$receipt")
if [[ "$tag_digest" != "$manifest_digest" ]]; then
  printf 'Public chart tag resolves to %s, expected %s\n' "$tag_digest" "$manifest_digest" >&2
  exit 1
fi
kind create cluster --name "$cluster" --kubeconfig "$KUBECONFIG" --wait 120s
kube=(kubectl --kubeconfig "$KUBECONFIG" --context "kind-$cluster")
node_platform=$("${kube[@]}" get nodes -o \
  jsonpath='{.items[0].status.nodeInfo.operatingSystem}/{.items[0].status.nodeInfo.architecture}')
test "$node_platform" = "$target_platform"
helm install plotroom "$chart@$manifest_digest" \
  --kubeconfig "$KUBECONFIG" --kube-context "kind-$cluster" \
  --namespace plotroom-oci --create-namespace --wait --timeout 4m
"${kube[@]}" -n plotroom-oci exec deployment/plotroom -c plotroom -- \
  python -c '
import platform
import sys
from urllib.request import urlopen

aliases = {"x86_64": "amd64", "aarch64": "arm64"}
machine = platform.machine()
assert platform.system() == "Linux" and aliases.get(machine, machine) == sys.argv[1]
with urlopen("http://localhost:8765/readyz", timeout=10) as response:
    assert response.status == 200
    print(response.read().decode())
' "$target_arch"
)
```

The response should show `status: ready` and `projects.helm-fixture: ready`.

