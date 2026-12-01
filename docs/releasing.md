# Releasing and publishing

Maintainer procedures for publishing Plotroom artifacts. Back to the [README](../README.md).

## Prepare and publish the Helm chart

The chart release workflow reads the version, image digest, and platforms from
the [committed chart target](../deploy/chart_release_target.json) and packages the
chart for `oci://ghcr.io/mgd43b/charts/plotroom`. The package pins the public
image by digest. The chart under `deploy/helm` defaults to the local fixture image.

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

