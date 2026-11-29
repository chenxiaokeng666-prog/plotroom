"""Prove a chart archive round-trips through a disposable local OCI registry."""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import time
import uuid
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import URLError

from chart_release import IMAGE, PACKAGE, VERSION, Registry, chart_manifest, digest, helm, receipt
from release_candidate import BUILD_ENV, artifact, terminate
from release_publish import HTTP

READY = {
    "status": "ready",
    "projects": {"helm-fixture": "ready"},
}


def wait_for_registry(port: int) -> None:
    endpoint = f"http://127.0.0.1:{port}/v2/"
    for _ in range(50):
        with (
            suppress(ConnectionResetError, URLError, TimeoutError),
            HTTP.open(endpoint, timeout=1) as response,
        ):
            if response.status == 200:
                return
        time.sleep(0.2)
    raise ValueError("local registry never became ready")


def smoke(package: Path, checksum: str, work: Path, *, install: bool) -> None:
    fixture = f"plotroom-chart-{uuid.uuid4().hex[:12]}"
    kubeconfig = work / "kubeconfig"
    docker_config = work / "docker"
    docker_config.mkdir()
    (docker_config / "config.json").write_text("{}\n")
    environment = {
        **BUILD_ENV,
        "HOME": str(work),
        "DOCKER_CONFIG": str(docker_config),
        "KUBECONFIG": str(kubeconfig),
        "KIND_EXPERIMENTAL_PROVIDER": "docker",
    }

    def run(*command: str, capture: bool = False) -> str:
        result = subprocess.run(  # noqa: S603 - fixed tool argv, no shell
            command,
            cwd=work,
            env=environment,
            check=True,
            text=True,
            stdout=subprocess.PIPE if capture else None,
            timeout=360,
        )
        return result.stdout or ""

    registry_id = work / "registry.cid"
    cluster_started = False
    try:
        run(
            "docker",
            "run",
            "--detach",
            "--name",
            fixture,
            "--cidfile",
            str(registry_id),
            "--publish",
            "127.0.0.1::5000",
            "--tmpfs",
            "/var/lib/registry",
            "registry:3.0.0@sha256:6c5666b861f3505b116bb9aa9b25175e71210414bd010d92035ff64018f9457e",
            capture=True,
        )
        address = run("docker", "port", fixture, "5000/tcp", capture=True).strip()
        host, port = address.split(":")
        if host != "127.0.0.1" or not port.isascii() or not port.isdecimal():
            raise ValueError("registry is not bound only to a loopback port")
        wait_for_registry(int(port))
        repository = "charts/plotroom"
        chart = f"{address}/{repository}"
        pushed = receipt(
            helm(work, "push", str(package), f"oci://{address}/charts", "--plain-http"), chart
        )
        if chart_manifest(Registry(repository, loopback=address), package, checksum) != pushed:
            raise ValueError("the local registry manifest does not match the Helm push receipt")
        pulled = work / "pulled"
        pulled.mkdir()
        reference = f"oci://{chart}@{pushed}"
        helm(work, "pull", reference, "--plain-http", "--destination", str(pulled))
        if digest(artifact(pulled, "*.tgz")) != checksum:
            raise ValueError("the local registry did not return the exact reviewed package bytes")
        print(f"Local OCI package round trip passed for {PACKAGE} ({pushed}).", flush=True)

        if install:
            platform = run(
                "docker", "info", "--format", "{{.OSType}}/{{.Architecture}}", capture=True
            ).strip()
            if platform not in {"linux/x86_64", "linux/amd64"}:
                raise ValueError("the published image smoke requires a fresh linux/amd64 kind node")
            cluster_started = True
            run(
                "kind",
                "create",
                "cluster",
                "--name",
                fixture,
                "--kubeconfig",
                str(kubeconfig),
                "--wait",
                "120s",
            )
            kube_args = ("--kubeconfig", str(kubeconfig), "--context", f"kind-{fixture}")
            helm(
                work,
                "install",
                "plotroom",
                reference,
                "--plain-http",
                "--kubeconfig",
                str(kubeconfig),
                "--kube-context",
                f"kind-{fixture}",
                "--namespace",
                fixture,
                "--create-namespace",
                "--wait",
                "--timeout",
                "4m",
            )
            pod_list = json.loads(
                run("kubectl", *kube_args, "-n", fixture, "get", "pods", "-o", "json", capture=True)
            )
            (pod,) = pod_list["items"]
            pod_spec = pod["spec"]
            (container,) = pod_spec["containers"]
            if pod_spec.get("imagePullSecrets") or container["image"] != IMAGE:
                raise ValueError(
                    "the installed pod differs from the anonymous pinned-image fixture"
                )
            ready = run(
                "kubectl",
                *kube_args,
                "-n",
                fixture,
                "exec",
                "deployment/plotroom",
                "--",
                "python",
                "-c",
                "from urllib.request import urlopen; print(urlopen('http://localhost:8765/readyz').read().decode())",
                capture=True,
            )
            if json.loads(ready) != READY:
                raise ValueError("the installed chart did not return the expected /readyz response")
            print(f"Anonymous OCI kind install of version {VERSION} passed /readyz with {IMAGE}.")
    finally:
        try:
            if cluster_started:
                run("kind", "delete", "cluster", "--name", fixture, "--kubeconfig", str(kubeconfig))
        finally:
            if registry_id.is_file():
                run(
                    "docker",
                    "rm",
                    "--force",
                    "--volumes",
                    registry_id.read_text().strip(),
                    capture=True,
                )


def main() -> None:
    signal.signal(signal.SIGTERM, terminate)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument(
        "--kind", action="store_true", help="also verify install on linux/amd64 kind"
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="plotroom-chart-oci-") as folder:
        package = args.package.resolve()
        smoke(package, digest(package), Path(folder), install=args.kind)


if __name__ == "__main__":
    main()
