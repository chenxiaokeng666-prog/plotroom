"""Build and promote a reviewed Plotroom Helm OCI release."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request

import release_candidate as candidate
import yaml
from release_publish import HTTP, IMAGE_ID, IMAGE_MEDIA, OWNER, PLATFORM, digest

WORKFLOW = ".github/workflows/chart-release.yml"
CHART_REPOSITORY = f"{OWNER}/charts/plotroom"
PUSH_PREFIX = f"oci://ghcr.io/{OWNER}/charts"
COORDINATE = f"{PUSH_PREFIX}/plotroom"
VERSION = "0.1.0"
TAG = f"v{VERSION}"
IMAGE_REVISION = "c5033a8d84662954237b68d0394eef45e235dee4"
IMAGE_DIGEST = "sha256:04b98397d15586fa37e7f77d5b15f35ad937282ec4cdb9fa090c4e3aa86540f3"
IMAGE = f"ghcr.io/{candidate.REPO}:{VERSION}@{IMAGE_DIGEST}"
IMAGE_VALUES = {
    "repository": f"ghcr.io/{candidate.REPO}",
    "tag": f"{VERSION}@{IMAGE_DIGEST}",
    "pullPolicy": "IfNotPresent",
}
PACKAGE = f"plotroom-{VERSION}.tgz"
OCI_MANIFEST = IMAGE_MEDIA[0]
CHART_LOOKUP_MEDIA = (
    *IMAGE_MEDIA,
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.oci.artifact.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v1+prettyjws",
    "application/vnd.docker.distribution.manifest.v1+json",
)
HELM_CONFIG = "application/vnd.cncf.helm.config.v1+json"
HELM_LAYER = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
METADATA = {
    "apiVersion": "v2",
    "name": "plotroom",
    "type": "application",
    "version": VERSION,
    "appVersion": VERSION,
    "maintainers": [{"name": OWNER, "url": f"https://github.com/{OWNER}"}],
}


def numeric(value: str) -> str:
    if not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise argparse.ArgumentTypeError("expected a positive numeric identifier")
    return value


def context(args: argparse.Namespace, env: Mapping[str, str]) -> None:
    expected = {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REPOSITORY": candidate.REPO,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": f"{candidate.REPO}/{WORKFLOW}@refs/heads/main",
        "GITHUB_WORKFLOW_SHA": args.sha,
        "GITHUB_SHA": args.sha,
    }
    if args.mode == "promote":
        expected |= {"GITHUB_ACTOR": OWNER, "GITHUB_TRIGGERING_ACTOR": OWNER}
    if (
        not re.fullmatch(r"[0-9a-f]{40}", args.sha)
        or args.version != VERSION
        or any(env.get(name) != value for name, value in expected.items())
    ):
        raise ValueError("expected the exact reviewed chart version and eligible main dispatch")


def tag_proof(source: Path) -> None:
    ref = candidate.github(source, f"git/ref/tags/{TAG}")
    target = ref["object"]
    if target["type"] == "tag" and re.fullmatch(r"[0-9a-f]{40}", target["sha"]):
        annotation = candidate.github(source, f"git/tags/{target['sha']}")
        if annotation.get("sha") != target["sha"] or annotation.get("tag") != TAG:
            raise ValueError("the annotated release tag differs from the expected tag")
        target = annotation["object"]
    release = candidate.github(source, f"releases/tags/{TAG}")
    if (
        ref.get("ref") != f"refs/tags/{TAG}"
        or target.get("type") != "commit"
        or target.get("sha") != IMAGE_REVISION
        or release.get("tag_name") != TAG
        or release.get("draft") is not False
        or release.get("prerelease") is not False
        or not release.get("published_at")
    ):
        raise ValueError("the public release tag differs from the pinned image source")


def hash_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class Registry:
    """Read GHCR content without Docker credential discovery or unsafe redirects."""

    def __init__(self, repository: str, password: str = "", *, loopback: str = "") -> None:
        self.repository = repository
        self.base = "https://ghcr.io"
        if loopback:
            if password or not re.fullmatch(r"127\.0\.0\.1:[1-9][0-9]{0,4}", loopback):
                raise ValueError("the fixture registry must be loopback-only and anonymous")
            self.base = f"http://{loopback}"
            self.headers = {}
            return
        scope = "pull,push" if password else "pull"
        query = urlencode({"service": "ghcr.io", "scope": f"repository:{repository}:{scope}"})
        auth: dict[str, str] = {}
        if password:
            encoded = base64.b64encode(f"{OWNER}:{password}".encode()).decode("ascii")
            auth["Authorization"] = f"Basic {encoded}"
        with HTTP.open(
            Request(f"https://ghcr.io/token?{query}", headers=auth), timeout=15
        ) as response:
            token = json.load(response)["token"]
        if not isinstance(token, str) or not token:
            raise ValueError("GHCR returned no bearer token")
        self.headers = {"Authorization": f"Bearer {token}"}

    def manifest(
        self, version: str, media: tuple[str, ...], *, allow_missing: bool = False
    ) -> tuple[str, dict[str, Any]] | None:
        request = Request(  # noqa: S310 - registry base is GHCR or validated loopback
            f"{self.base}/v2/{self.repository}/manifests/{version}",
            headers={**self.headers, "Accept": ", ".join(media)},
        )
        try:
            with HTTP.open(request, timeout=15) as response:
                raw = response.read(1024 * 1024)
                expected = response.headers["Docker-Content-Digest"]
                content_type = response.headers.get_content_type()
        except HTTPError as exc:
            with exc:
                if allow_missing and exc.code == 404:
                    codes = {error["code"] for error in json.load(exc)["errors"]}
                    if codes and codes <= {"MANIFEST_UNKNOWN", "NAME_UNKNOWN"}:
                        self.confirm_absent(version)
                        return None
            raise ValueError(
                f"could not establish the registry manifest (HTTP {exc.code})"
            ) from None
        body = json.loads(raw)
        if (
            expected != hash_bytes(raw)
            or content_type not in media
            or body.get("mediaType", content_type) != content_type
            or body.get("schemaVersion") != 2
        ):
            raise ValueError("the registry returned an unsupported or unverified manifest")
        return expected, {**body, "mediaType": content_type}

    def confirm_absent(self, version: str) -> None:
        request = Request(  # noqa: S310 - registry base is GHCR or validated loopback
            f"{self.base}/v2/{self.repository}/tags/list",
            headers={**self.headers, "Accept": "application/json"},
        )
        try:
            with HTTP.open(request, timeout=15) as response:
                if response.status != 200 or response.headers.get("Link") is not None:
                    raise ValueError("the registry did not return a complete tag list")
                body = json.loads(response.read(1024 * 1024))
        except HTTPError as exc:
            with exc:
                if exc.code == 404 and [error["code"] for error in json.load(exc)["errors"]] == [
                    "NAME_UNKNOWN"
                ]:
                    return
            raise ValueError(
                f"could not establish the registry tag list (HTTP {exc.code})"
            ) from None
        tags = body.get("tags")
        if (
            body.get("name") != self.repository
            or not isinstance(tags, list)
            or any(not isinstance(tag, str) for tag in cast(list[object], tags))
        ):
            raise ValueError("the registry did not return a complete tag list for this repository")
        if version in tags:
            raise ValueError(
                "the registry lists the chart version without a verifiable chart manifest"
            )

    def config(self, descriptor: dict[str, Any], media: tuple[str, ...]) -> dict[str, Any]:
        value, size = descriptor["digest"], descriptor["size"]
        if (
            descriptor.get("mediaType") not in media
            or not re.fullmatch(IMAGE_ID, value)
            or type(size) is not int
            or not 0 < size <= 1024 * 1024
        ):
            raise ValueError("unsupported OCI config descriptor")
        request = Request(  # noqa: S310 - registry base is GHCR or validated loopback
            f"{self.base}/v2/{self.repository}/blobs/{value}", headers=self.headers
        )
        try:
            with HTTP.open(request, timeout=15) as response:
                raw = response.read(size + 1)
        except HTTPError as exc:
            with exc:
                location = exc.headers.get("Location", "")
                if (
                    self.base != "https://ghcr.io"
                    or exc.code not in {302, 307}
                    or urlsplit(location).scheme != "https"
                    or urlsplit(location).netloc != "pkg-containers.githubusercontent.com"
                ):
                    raise ValueError(
                        "GHCR config download failed or redirected unexpectedly"
                    ) from None
            # Storage URLs are signed. Keep the registry bearer off the redirected request.
            with HTTP.open(Request(location), timeout=15) as response:  # noqa: S310
                raw = response.read(size + 1)
        if len(raw) != size or hash_bytes(raw) != value:
            raise ValueError("OCI config does not match its digest and size")
        return json.loads(raw)


def image_proof(source: Path) -> None:
    tag_proof(source)
    registry = Registry(candidate.REPO)
    remote = registry.manifest(VERSION, IMAGE_MEDIA)
    if not remote or remote[0] != IMAGE_DIGEST:
        raise ValueError("the public image version differs from the pinned manifest")
    config = registry.config(
        remote[1]["config"],
        (
            "application/vnd.oci.image.config.v1+json",
            "application/vnd.docker.container.image.v1+json",
        ),
    )
    expected = {
        "org.opencontainers.image.source": f"https://github.com/{candidate.REPO}",
        "org.opencontainers.image.revision": IMAGE_REVISION,
        "org.opencontainers.image.version": VERSION,
    }
    labels = config["config"]["Labels"]
    if f"{config['os']}/{config['architecture']}" != PLATFORM or any(
        labels.get(key) != value for key, value in expected.items()
    ):
        raise ValueError("public image config differs from the released platform or identity")


def verify_main(source: Path, args: argparse.Namespace, attempt: int | None = None) -> int:
    actual = candidate.prove(source, args.sha, args.ci_run)
    if attempt is not None and actual != attempt:
        raise ValueError("the successful main CI attempt changed after candidate creation")
    return actual


def verify_main_tip(source: Path, sha: str) -> None:
    if candidate.github(source, "git/ref/heads/main").get("object", {}).get("sha") != sha:
        raise ValueError("the reviewed SHA is no longer the current main tip")


def helm(work: Path, *command: str, data: str | None = None) -> str:
    env = {
        **candidate.BUILD_ENV,
        "HOME": str(work),
        "DOCKER_CONFIG": str(work / "docker"),
        "HELM_CACHE_HOME": str(work / "helm-cache"),
        "HELM_CONFIG_HOME": str(work / "helm-config"),
        "HELM_DATA_HOME": str(work / "helm-data"),
    }
    executable = shutil.which("helm", path=env.get("PATH"))
    if executable is None:
        raise ValueError("the Helm CLI is required")
    result = subprocess.run(  # noqa: S603 - Helm commands use fixed argv and private state
        [executable, *command],
        cwd=work,
        env=env,
        input=data,
        text=True,
        capture_output=True,
        check=True,
        timeout=360,
    )
    return result.stdout + result.stderr if command[0] == "push" else result.stdout


def verify_package(package: Path, work: Path) -> None:
    metadata = yaml.safe_load(helm(work, "show", "chart", str(package)))
    values = yaml.safe_load(helm(work, "show", "values", str(package)))
    if (
        any(metadata.get(key) != value for key, value in METADATA.items())
        or values.get("image") != IMAGE_VALUES
    ):
        raise ValueError("chart metadata or packaged image defaults differ from the release")
    rendered = yaml.safe_load_all(
        helm(
            work,
            "template",
            "plotroom",
            str(package),
            "--set",
            "tokenJob.enabled=true,backup.enabled=true,backup.tokenSecret=fixture",
        )
    )
    workloads = [obj for obj in rendered if obj and obj["kind"] in {"Deployment", "CronJob", "Job"}]
    if sorted(obj["kind"] for obj in workloads) != ["CronJob", "Deployment", "Job"]:
        raise ValueError("the chart did not render the expected workloads")
    pods = {
        obj["kind"]: (
            obj["spec"]["jobTemplate"]["spec"] if obj["kind"] == "CronJob" else obj["spec"]
        )["template"]["spec"]
        for obj in workloads
    }
    if any(
        pod.get("imagePullSecrets")
        or not pod.get("containers")
        or any(
            container["image"] != IMAGE
            or container["imagePullPolicy"] != IMAGE_VALUES["pullPolicy"]
            for container in pod["containers"] + pod.get("initContainers", [])
        )
        for pod in pods.values()
    ):
        raise ValueError("rendered workloads must use the pinned public image without pull secrets")
    server = pods["Deployment"]["containers"][0]
    if server.get("readinessProbe", {}).get("httpGet", {}).get("path") != "/readyz":
        raise ValueError("the chart does not probe the daemon /readyz endpoint")


def package_chart(source: Path, sha: str, bundle: Path, work: Path) -> Path:
    archived = work / "source"
    candidate.archive(source, sha, archived)
    chart = archived / "deploy" / "helm"
    values_file = chart / "values.yaml"
    values = yaml.safe_load(values_file.read_text())
    values["image"] = IMAGE_VALUES
    values_file.write_text(yaml.safe_dump(values, sort_keys=False))
    helm(work, "lint", str(chart), "--strict")
    bundle.mkdir()
    helm(work, "package", str(chart), "--destination", str(bundle))
    package = bundle / PACKAGE
    verify_package(package, work)
    return package


def record(
    args: argparse.Namespace, attempt: int, run: str, run_attempt: str, checksum: str
) -> dict[str, Any]:
    return {
        "chart_sha": args.sha,
        "source_sha": IMAGE_REVISION,
        "ci_run": args.ci_run,
        "ci_attempt": attempt,
        "candidate_run": run,
        "candidate_attempt": run_attempt,
        "image": IMAGE,
        "image_digest": IMAGE_DIGEST,
        "version": VERSION,
        "coordinate": COORDINATE,
        "package": PACKAGE,
        "package_sha256": checksum,
    }


def write_bundle(package: Path, proof: dict[str, Any]) -> None:
    (package.parent / "provenance.json").write_text(json.dumps(proof, indent=2) + "\n")
    (package.parent / "SHA256SUMS").write_text(f"{proof['package_sha256']}  {PACKAGE}\n")


def bundle_proof(bundle: Path, proof: dict[str, Any], work: Path) -> Path:
    package = bundle / PACKAGE
    if {p.name for p in bundle.iterdir()} != {PACKAGE, "provenance.json", "SHA256SUMS"} or any(
        not p.is_file() or p.is_symlink() for p in bundle.iterdir()
    ):
        raise ValueError("unexpected candidate bundle files")
    checksum = proof["package_sha256"]
    if (
        digest(package) != checksum
        or (bundle / "SHA256SUMS").read_text() != f"{checksum}  {PACKAGE}\n"
        or json.loads((bundle / "provenance.json").read_text()) != proof
    ):
        raise ValueError("candidate checksum or provenance differs from the reviewed inputs")
    verify_package(package, work)
    return package


def artifact_proof(source: Path, args: argparse.Namespace) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", args.checksum):
        raise ValueError("expected the reviewed candidate package SHA-256")
    github = candidate.github
    run_path = f"actions/runs/{args.run}"
    workflow_id = github(source, "actions/workflows/chart-release.yml")["id"]
    run = github(source, run_path)
    artifact = github(source, f"actions/artifacts/{args.artifact}")
    jobs = github(source, f"{run_path}/attempts/{args.attempt}/jobs?per_page=100")["jobs"]
    associated: dict[str, Any] = artifact.get("workflow_run") or {}
    head_repository: dict[str, Any] = run.get("head_repository") or {}
    repository_id = head_repository.get("id")
    if (
        run.get("id") != int(args.run)
        or run.get("workflow_id") != workflow_id
        or run.get("path") != WORKFLOW
        or run.get("event") != "workflow_dispatch"
        or run.get("head_branch") != "main"
        or run.get("head_sha") != args.sha
        or head_repository.get("full_name") != candidate.REPO
        or run.get("run_attempt") != int(args.attempt)
        or run.get("status") != "completed"
        or run.get("conclusion") != "success"
        or [job.get("conclusion") for job in jobs if job.get("name") == "Build chart candidate"]
        != ["success"]
        or artifact.get("id") != int(args.artifact)
        or artifact.get("name") != f"plotroom-chart-{args.run}-{args.attempt}"
        or artifact.get("expired") is not False
        or not re.fullmatch(IMAGE_ID, artifact.get("digest") or "")
        or associated.get("id") != int(args.run)
        or associated.get("head_sha") != args.sha
        or associated.get("head_branch") != "main"
        or not repository_id
        or associated.get("head_repository_id") != repository_id
        or associated.get("repository_id") != repository_id
    ):
        raise ValueError("artifact is not from the exact successful candidate workflow attempt")


def chart_manifest(registry: Registry, package: Path, checksum: str) -> str | None:
    remote = registry.manifest(VERSION, CHART_LOOKUP_MEDIA, allow_missing=True)
    if remote is None:
        return None
    value, manifest = remote
    expected_layer = {
        "mediaType": HELM_LAYER,
        "digest": f"sha256:{checksum}",
        "size": package.stat().st_size,
    }
    if manifest.get("mediaType") != OCI_MANIFEST or manifest.get("layers") != [expected_layer]:
        raise ValueError("existing registry chart differs from the reviewed package")
    config = registry.config(manifest["config"], (HELM_CONFIG,))
    if any(config.get(key) != item for key, item in METADATA.items()):
        raise ValueError("existing registry chart config differs from the reviewed metadata")
    return value


def promote(
    lookup: Callable[[], str | None],
    prepare: Callable[[], None],
    verify_tip: Callable[[], None],
    push: Callable[[], str],
) -> str:
    current = lookup()
    if current is not None:
        return current
    prepare()
    current = lookup()
    if current is not None:
        return current
    verify_tip()
    receipt = push()
    actual = lookup()
    if receipt != actual:
        raise ValueError("the remote chart manifest differs from the Helm push receipt")
    return receipt


def receipt(output: str, reference: str) -> str:
    pushed = re.findall(r"(?m)^Pushed: (\S+)\s*$", output)
    digests = re.findall(rf"(?m)^Digest: ({IMAGE_ID})\s*$", output)
    if pushed != [f"{reference}:{VERSION}"] or len(digests) != 1:
        raise ValueError("Helm returned no unique receipt for the expected chart version")
    return digests[0]


def main() -> None:
    signal.signal(signal.SIGTERM, candidate.terminate)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    for name in ("candidate", "promote"):
        command = commands.add_parser(name)
        command.add_argument("--sha", required=True)
        command.add_argument("--version", required=True)
        command.add_argument("--ci-run", type=numeric, required=True)
        command.add_argument("--bundle", type=Path, required=True)
        if name == "promote":
            command.add_argument("--run", type=numeric, required=True)
            command.add_argument("--attempt", type=numeric, required=True)
            command.add_argument("--artifact", type=numeric, required=True)
            command.add_argument("--checksum", required=True)
            command.add_argument(
                "--preflight", action="store_true", help="verify Actions metadata before download"
            )
    args = parser.parse_args()
    context(args, os.environ)
    source = candidate.CHECKOUT
    if args.mode == "promote" and args.preflight:
        artifact_proof(source, args)
        return
    bundle = args.bundle.resolve()
    attempt = verify_main(source, args)
    image_proof(source)
    with tempfile.TemporaryDirectory(prefix="plotroom-chart-") as scratch:
        work = Path(scratch)
        if args.mode == "candidate":
            from chart_oci_smoke import smoke

            run = numeric(os.environ["GITHUB_RUN_ID"])
            run_attempt = numeric(os.environ["GITHUB_RUN_ATTEMPT"])
            package = package_chart(source, args.sha, bundle, work)
            checksum = digest(package)
            smoke(package, checksum, work, install=True)
            verify_main(source, args, attempt)
            write_bundle(package, record(args, attempt, run, run_attempt, checksum))
            print(f"{PACKAGE} SHA-256 {checksum}")
            return
        artifact_proof(source, args)
        proof = record(args, attempt, args.run, args.attempt, args.checksum)
        package = bundle_proof(bundle, proof, work)
        password = os.environ.pop("GHCR_TOKEN")
        if not password:
            raise ValueError("promotion requires the job's scoped GHCR token")
        registry = Registry(CHART_REPOSITORY, password)

        def prepare() -> None:
            image_proof(source)
            artifact_proof(source, args)
            verify_main(source, args, attempt)
            helm(
                work,
                "registry",
                "login",
                "ghcr.io",
                "--username",
                OWNER,
                "--password-stdin",
                data=password + "\n",
            )

        def push() -> str:
            return receipt(
                helm(work, "push", str(package), PUSH_PREFIX), COORDINATE.removeprefix("oci://")
            )

        result = promote(
            lambda: chart_manifest(registry, package, args.checksum),
            prepare,
            lambda: verify_main_tip(source, args.sha),
            push,
        )
        print(f"{COORDINATE}:{VERSION}@{result}")


if __name__ == "__main__":
    try:
        main()
    except HTTPError as exc:
        raise SystemExit(f"chart release HTTP operation failed ({exc.code})") from None
    except URLError, TimeoutError:
        raise SystemExit("chart release network operation did not complete") from None
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"{exc.cmd[0]} {exc.cmd[1]} failed (exit {exc.returncode})") from None
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
