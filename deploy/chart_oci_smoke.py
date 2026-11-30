"""Prove a chart archive round-trips through a disposable local OCI registry."""

from __future__ import annotations

import argparse
import json
import platform as host
import signal
import subprocess
import time
import uuid
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import URLError

from chart_release import (
    HISTORICAL,
    PLATFORM,
    Registry,
    Target,
    chart_manifest,
    digest,
    helm,
    receipt,
)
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


def native_platform(system: str, machine: str) -> str:
    architecture = {
        "amd64": "amd64",
        "x86_64": "amd64",
        "arm64": "arm64",
        "aarch64": "arm64",
    }.get(machine.lower(), machine.lower())
    return f"{system.lower()}/{architecture}"


def verify_native(platform: str, runner: str, engine: str) -> None:
    system, _, machine = engine.partition("/")
    if runner.partition("/")[2] != platform.partition("/")[2] or (
        native_platform(system, machine) != platform
    ):
        raise ValueError(
            f"the published image smoke requires a native {platform} runner and engine"
        )


def smoke(
    package: Path,
    checksum: str,
    work: Path,
    *,
    install: bool,
    target: Target = HISTORICAL,
    platform: str = PLATFORM,
) -> None:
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

    if install:
        if platform not in target.platforms:
            raise ValueError("the requested native smoke platform is not in the release target")
        engine = run(
            "docker", "info", "--format", "{{.OSType}}/{{.Architecture}}", capture=True
        ).strip()
        verify_native(platform, native_platform(host.system(), host.machine()), engine)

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
        address_host, port = address.split(":")
        if address_host != "127.0.0.1" or not port.isascii() or not port.isdecimal():
            raise ValueError("registry is not bound only to a loopback port")
        wait_for_registry(int(port))
        repository = "charts/plotroom"
        chart = f"{address}/{repository}"
        pushed = receipt(
            helm(work, "push", str(package), f"oci://{address}/charts", "--plain-http"),
            chart,
            target,
        )
        if (
            chart_manifest(Registry(repository, loopback=address), package, checksum, target)
            != pushed
        ):
            raise ValueError("the local registry manifest does not match the Helm push receipt")
        pulled = work / "pulled"
        pulled.mkdir()
        reference = f"oci://{chart}@{pushed}"
        helm(work, "pull", reference, "--plain-http", "--destination", str(pulled))
        if digest(artifact(pulled, "*.tgz")) != checksum:
            raise ValueError("the local registry did not return the exact reviewed package bytes")
        print(f"Local OCI package round trip passed for {target.package} ({pushed}).", flush=True)

        if install:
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
            nodes = json.loads(
                run("kubectl", *kube_args, "get", "nodes", "-o", "json", capture=True)
            )
            (node,) = nodes["items"]
            node_info = node["status"]["nodeInfo"]
            if f"{node_info['operatingSystem']}/{node_info['architecture']}" != platform:
                raise ValueError(f"the kind control plane does not report {platform}")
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
            if pod_spec.get("imagePullSecrets") or container["image"] != target.image:
                raise ValueError(
                    "the installed pod differs from the anonymous pinned-image fixture"
                )
            result = json.loads(
                run(
                    "kubectl",
                    *kube_args,
                    "-n",
                    fixture,
                    "exec",
                    "deployment/plotroom",
                    "--",
                    "python",
                    "-c",
                    "import json, platform; from urllib.request import urlopen; "
                    "print(json.dumps([platform.system(), platform.machine(), "
                    "json.load(urlopen('http://localhost:8765/readyz', timeout=5))]))",
                    capture=True,
                )
            )
            system, machine, ready = result
            if native_platform(system, machine) != platform:
                raise ValueError(f"the installed daemon container does not report {platform}")
            if ready != READY:
                raise ValueError("the installed chart did not return the expected /readyz response")
            print(
                f"Anonymous OCI kind install of version {target.version} passed /readyz on "
                f"{platform} with {target.image}."
            )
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
