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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request

import release_candidate as candidate
import yaml
from release_publish import HTTP, IMAGE_ID, OWNER, digest

WORKFLOW = ".github/workflows/chart-release.yml"
CHART_REPOSITORY = f"{OWNER}/charts/plotroom"
PUSH_PREFIX = f"oci://ghcr.io/{OWNER}/charts"
COORDINATE = f"{PUSH_PREFIX}/plotroom"
PLATFORM = "linux/amd64"
ARM_PLATFORM = "linux/arm64"
BUILDER_JOB = "Build chart candidate"
ARM_JOB = "Verify chart candidate (arm64)"
# GitHub allows 50 reruns after the original workflow attempt.
MAX_WORKFLOW_ATTEMPT = 51
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
IMAGE_MEDIA = (
    OCI_MANIFEST,
    "application/vnd.docker.distribution.manifest.v2+json",
)
OCI_INDEX = "application/vnd.oci.image.index.v1+json"
MAX_DESCRIPTOR_SIZE = 1024 * 1024
CHART_LOOKUP_MEDIA = (
    *IMAGE_MEDIA,
    OCI_INDEX,
    "application/vnd.oci.artifact.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.docker.distribution.manifest.v1+prettyjws",
    "application/vnd.docker.distribution.manifest.v1+json",
)
HELM_CONFIG = "application/vnd.cncf.helm.config.v1+json"
HELM_LAYER = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
IMAGE_CONFIG_MEDIA = (
    "application/vnd.oci.image.config.v1+json",
    "application/vnd.docker.container.image.v1+json",
)
IMAGE_LAYER_MEDIA = (
    "application/vnd.oci.image.layer.v1.tar",
    "application/vnd.oci.image.layer.v1.tar+gzip",
    "application/vnd.oci.image.layer.v1.tar+zstd",
    "application/vnd.docker.image.rootfs.diff.tar.gzip",
)


@dataclass(frozen=True)
class Target:
    version: str
    image_revision: str
    image_digest: str
    platforms: tuple[str, ...]

    @property
    def multiarch(self) -> bool:
        return self.platforms == (PLATFORM, ARM_PLATFORM)

    @property
    def image_values(self) -> dict[str, str]:
        return {
            "repository": f"ghcr.io/{candidate.REPO}",
            "tag": f"{self.version}@{self.image_digest}",
            "pullPolicy": "IfNotPresent",
        }

    @property
    def image(self) -> str:
        return f"ghcr.io/{candidate.REPO}:{self.version}@{self.image_digest}"

    @property
    def package(self) -> str:
        return f"plotroom-{self.version}.tgz"

    @property
    def metadata(self) -> dict[str, Any]:
        return {
            "apiVersion": "v2",
            "name": "plotroom",
            "type": "application",
            "version": self.version,
            "appVersion": self.version,
            "maintainers": [{"name": OWNER, "url": f"https://github.com/{OWNER}"}],
        }


HISTORICAL = Target(
    "0.1.0",
    "c5033a8d84662954237b68d0394eef45e235dee4",
    "sha256:04b98397d15586fa37e7f77d5b15f35ad937282ec4cdb9fa090c4e3aa86540f3",
    (PLATFORM,),
)


def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate chart release target fields")
    return fields


def parse_target(data: str) -> Target:
    fields: Any = json.loads(data, object_pairs_hook=unique_fields)
    if not isinstance(fields, dict) or set(cast("dict[str, Any]", fields)) != {
        "version",
        "image_revision",
        "image_digest",
        "platforms",
    }:
        raise ValueError("unexpected chart release target fields")
    values = cast("dict[str, Any]", fields)
    version, revision, digest_value, platforms = (
        values["version"],
        values["image_revision"],
        values["image_digest"],
        values["platforms"],
    )
    if (
        not isinstance(version, str)
        or not re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version)
        or not isinstance(revision, str)
        or not re.fullmatch(r"[0-9a-f]{40}", revision)
        or not isinstance(digest_value, str)
        or not re.fullmatch(IMAGE_ID, digest_value)
        or not isinstance(platforms, list)
    ):
        raise ValueError("invalid chart release target values")
    entries = cast("list[object]", platforms)
    expected = HISTORICAL.platforms if version == HISTORICAL.version else (PLATFORM, ARM_PLATFORM)
    if len(entries) != len(expected) or any(platform not in entries for platform in expected):
        raise ValueError("unsupported chart release platform set")
    target = Target(version, revision, digest_value, expected)
    if version == HISTORICAL.version and target != HISTORICAL:
        raise ValueError("chart 0.1.0 must use its exact historical image release")
    return target


def committed_target(source: Path, sha: str) -> Target:
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("expected a full reviewed SHA for the committed chart release target")
    return parse_target(
        candidate.run(
            "git",
            "--no-replace-objects",
            "show",
            f"{sha}:deploy/chart_release_target.json",
            cwd=source,
            capture=True,
        )
    )


def numeric(value: str) -> str:
    if not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        raise argparse.ArgumentTypeError("expected a positive numeric identifier")
    return value


def context(args: argparse.Namespace, env: Mapping[str, str], target: Target = HISTORICAL) -> None:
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
        or args.version != target.version
        or any(env.get(name) != value for name, value in expected.items())
    ):
        raise ValueError("expected the exact reviewed chart version and eligible main dispatch")


def tag_proof(source: Path, target: Target = HISTORICAL) -> None:
    tag = f"v{target.version}"
    ref = candidate.github(source, f"git/ref/tags/{tag}")
    commit = ref["object"]
    if commit["type"] == "tag" and re.fullmatch(r"[0-9a-f]{40}", commit["sha"]):
        annotation = candidate.github(source, f"git/tags/{commit['sha']}")
        if annotation.get("sha") != commit["sha"] or annotation.get("tag") != tag:
            raise ValueError("the annotated release tag differs from the expected tag")
        commit = annotation["object"]
    release = candidate.github(source, f"releases/tags/{tag}")
    if (
        ref.get("ref") != f"refs/tags/{tag}"
        or commit.get("type") != "commit"
        or commit.get("sha") != target.image_revision
        or release.get("tag_name") != tag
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
        self,
        version: str,
        media: tuple[str, ...],
        *,
        allow_missing: bool = False,
        expected_size: int | None = None,
    ) -> tuple[str, dict[str, Any]] | None:
        request = Request(  # noqa: S310 - registry base is GHCR or validated loopback
            f"{self.base}/v2/{self.repository}/manifests/{version}",
            headers={**self.headers, "Accept": ", ".join(media)},
        )
        try:
            with HTTP.open(request, timeout=15) as response:
                raw = response.read(MAX_DESCRIPTOR_SIZE + 1)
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
        if len(raw) > MAX_DESCRIPTOR_SIZE or (
            expected_size is not None and len(raw) != expected_size
        ):
            raise ValueError("OCI manifest does not match its expected byte size")
        parsed: object = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("the registry did not return an OCI manifest object")
        body = cast("dict[str, Any]", parsed)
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
        value, size = descriptor.get("digest"), descriptor.get("size")
        if (
            descriptor.get("mediaType") not in media
            or not isinstance(value, str)
            or not re.fullmatch(IMAGE_ID, value)
            or type(size) is not int
            or not 0 < size <= MAX_DESCRIPTOR_SIZE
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


def image_config_proof(
    registry: Registry, manifest: dict[str, Any], platform: str, target: Target
) -> None:
    config = registry.config(manifest["config"], IMAGE_CONFIG_MEDIA)
    expected = {
        "org.opencontainers.image.source": f"https://github.com/{candidate.REPO}",
        "org.opencontainers.image.revision": target.image_revision,
        "org.opencontainers.image.version": target.version,
    }
    labels = config["config"]["Labels"]
    if f"{config['os']}/{config['architecture']}" != platform or any(
        labels.get(key) != value for key, value in expected.items()
    ):
        raise ValueError("public image config differs from the released platform or identity")


def valid_image_layers(layers: object) -> bool:
    if not isinstance(layers, list) or not layers:
        return False
    for descriptor in cast("list[object]", layers):
        if not isinstance(descriptor, dict):
            return False
        layer = cast("dict[str, object]", descriptor)
        value, size = layer.get("digest"), layer.get("size")
        if (
            layer.get("mediaType") not in IMAGE_LAYER_MEDIA
            or not isinstance(value, str)
            or not re.fullmatch(IMAGE_ID, value)
            or type(size) is not int
            or size <= 0
        ):
            return False
    return True


def image_proof(source: Path, target: Target = HISTORICAL) -> None:
    tag_proof(source, target)
    registry = Registry(candidate.REPO)
    remote = registry.manifest(target.version, (OCI_INDEX,) if target.multiarch else IMAGE_MEDIA)
    if not remote or remote[0] != target.image_digest:
        raise ValueError("the public image version differs from the pinned manifest or index")
    if not target.multiarch:
        image_config_proof(registry, remote[1], PLATFORM, target)
        return

    entries: Any = remote[1].get("manifests")
    if not isinstance(entries, list) or len(cast("list[object]", entries)) != len(target.platforms):
        raise ValueError("the public image index must contain exactly the native image manifests")
    platforms: set[str] = set()
    digests: set[str] = set()
    for entry in cast("list[Any]", entries):
        if not isinstance(entry, dict):
            raise ValueError("the public image index contains an unsupported native descriptor")
        descriptor = cast("dict[str, Any]", entry)
        platform_data: Any = descriptor.get("platform")
        if not isinstance(platform_data, dict):
            raise ValueError("the public image index descriptor has no platform")
        platform_data = cast("dict[str, Any]", platform_data)
        platform = f"{platform_data.get('os')}/{platform_data.get('architecture')}"
        media, value, size = (
            descriptor.get("mediaType"),
            descriptor.get("digest"),
            descriptor.get("size"),
        )
        valid_variant = "variant" not in platform_data or (
            platform == ARM_PLATFORM and platform_data["variant"] == "v8"
        )
        if (
            platform not in target.platforms
            or platform in platforms
            or set(platform_data) - {"os", "architecture", "variant"}
            or not valid_variant
            or media not in IMAGE_MEDIA
            or not isinstance(value, str)
            or not re.fullmatch(IMAGE_ID, value)
            or value in digests
            or type(size) is not int
            or not 0 < size <= MAX_DESCRIPTOR_SIZE
            or "artifactType" in descriptor
        ):
            raise ValueError("the public image index contains an unsupported native descriptor")
        platforms.add(platform)
        digests.add(value)
        child = registry.manifest(value, (media,), expected_size=size)
        if (
            not child
            or child[0] != value
            or not valid_image_layers(child[1].get("layers"))
            or "artifactType" in child[1]
            or "subject" in child[1]
        ):
            raise ValueError("the indexed child does not match the runnable image descriptor")
        image_config_proof(registry, child[1], platform, target)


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


# Older charts probed the aggregate /readyz, and a bundle built from such a reviewed SHA must
# still verify. tests/test_helm_chart_guards.py holds the current chart to a probe that stays
# ready while one project is unavailable (/healthz).
READINESS_PATHS = ("/healthz", "/readyz")


def probes_readiness(server: Mapping[str, Any]) -> bool:
    """Whether the server container has an HTTP readiness probe on a daemon readiness path."""
    probe = server.get("readinessProbe") or {}
    return (probe.get("httpGet") or {}).get("path") in READINESS_PATHS


def verify_package(package: Path, work: Path, target: Target = HISTORICAL) -> None:
    metadata = yaml.safe_load(helm(work, "show", "chart", str(package)))
    values = yaml.safe_load(helm(work, "show", "values", str(package)))
    if (
        any(metadata.get(key) != value for key, value in target.metadata.items())
        or values.get("image") != target.image_values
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
            container["image"] != target.image
            or container["imagePullPolicy"] != target.image_values["pullPolicy"]
            for container in pod["containers"] + pod.get("initContainers", [])
        )
        for pod in pods.values()
    ):
        raise ValueError("rendered workloads must use the pinned public image without pull secrets")
    if not probes_readiness(pods["Deployment"]["containers"][0]):
        raise ValueError("the chart does not probe the daemon /healthz or /readyz endpoint")


def package_chart(
    source: Path, sha: str, bundle: Path, work: Path, target: Target = HISTORICAL
) -> Path:
    archived = work / "source"
    candidate.archive(source, sha, archived)
    chart = archived / "deploy" / "helm"
    values_file = chart / "values.yaml"
    values = yaml.safe_load(values_file.read_text())
    values["image"] = target.image_values
    values_file.write_text(yaml.safe_dump(values, sort_keys=False))
    helm(work, "lint", str(chart), "--strict")
    bundle.mkdir()
    version_args = (
        ("--version", target.version, "--app-version", target.version) if target.multiarch else ()
    )
    helm(work, "package", str(chart), "--destination", str(bundle), *version_args)
    package = bundle / target.package
    verify_package(package, work, target)
    return package


def record(
    args: argparse.Namespace,
    attempt: int,
    run: str,
    run_attempt: str,
    checksum: str,
    target: Target = HISTORICAL,
) -> dict[str, Any]:
    proof: dict[str, Any] = {
        "chart_sha": args.sha,
        "source_sha": target.image_revision,
        "ci_run": args.ci_run,
        "ci_attempt": attempt,
        "candidate_run": run,
        "candidate_attempt": run_attempt,
        "image": target.image,
        "image_digest": target.image_digest,
        "version": target.version,
        "coordinate": COORDINATE,
        "package": target.package,
        "package_sha256": checksum,
    }
    if target.multiarch:
        proof["platforms"] = list(target.platforms)
    return proof


def write_bundle(package: Path, proof: dict[str, Any]) -> None:
    (package.parent / "provenance.json").write_text(json.dumps(proof, indent=2) + "\n")
    (package.parent / "SHA256SUMS").write_text(f"{proof['package_sha256']}  {package.name}\n")


def bundle_proof(
    bundle: Path, proof: dict[str, Any], work: Path, target: Target = HISTORICAL
) -> Path:
    package = bundle / target.package
    if {p.name for p in bundle.iterdir()} != {
        target.package,
        "provenance.json",
        "SHA256SUMS",
    } or any(not p.is_file() or p.is_symlink() for p in bundle.iterdir()):
        raise ValueError("unexpected candidate bundle files")
    checksum = proof["package_sha256"]
    if (
        digest(package) != checksum
        or (bundle / "SHA256SUMS").read_text() != f"{checksum}  {target.package}\n"
        or json.loads((bundle / "provenance.json").read_text()) != proof
    ):
        raise ValueError("candidate checksum or provenance differs from the reviewed inputs")
    verify_package(package, work, target)
    return package


def artifact_proof(source: Path, args: argparse.Namespace, target: Target = HISTORICAL) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", args.checksum):
        raise ValueError("expected the reviewed candidate package SHA-256")
    invalid = "artifact is not from the exact successful candidate workflow attempt"
    run_id = int(args.run)
    current_attempt = int(args.attempt)
    if not 1 <= current_attempt <= MAX_WORKFLOW_ATTEMPT:
        raise ValueError(invalid)

    github = candidate.github
    run_path = f"actions/runs/{args.run}"
    workflow_id = github(source, "actions/workflows/chart-release.yml")["id"]
    run = github(source, run_path)
    artifact = github(source, f"actions/artifacts/{args.artifact}")
    associated: dict[str, Any] = artifact.get("workflow_run") or {}
    head_repository: dict[str, Any] = run.get("head_repository") or {}
    repository_id = head_repository.get("id")
    verifying = getattr(args, "mode", None) == "verify-candidate"
    expected_status = "in_progress" if verifying else "completed"
    expected_conclusion = None if verifying else "success"
    artifact_name = re.fullmatch(
        rf"plotroom-chart-{run_id}-([1-9][0-9]?)", artifact.get("name") or ""
    )
    if (
        (verifying and not target.multiarch)
        or run.get("id") != run_id
        or run.get("workflow_id") != workflow_id
        or run.get("path") != WORKFLOW
        or run.get("event") != "workflow_dispatch"
        or run.get("head_branch") != "main"
        or run.get("head_sha") != args.sha
        or head_repository.get("full_name") != candidate.REPO
        or run.get("run_attempt") != current_attempt
        or run.get("status") != expected_status
        or run.get("conclusion") != expected_conclusion
        or artifact.get("id") != int(args.artifact)
        or artifact_name is None
        or artifact.get("expired") is not False
        or not re.fullmatch(IMAGE_ID, artifact.get("digest") or "")
        or associated.get("id") != run_id
        or associated.get("head_sha") != args.sha
        or associated.get("head_branch") != "main"
        or not repository_id
        or associated.get("head_repository_id") != repository_id
        or associated.get("repository_id") != repository_id
    ):
        raise ValueError(invalid)

    builder_attempt = int(artifact_name[1])
    if builder_attempt > current_attempt or (
        not target.multiarch and builder_attempt != current_attempt
    ):
        raise ValueError(invalid)

    def jobs_at(attempt: int) -> list[dict[str, Any]]:
        result = github(source, f"{run_path}/attempts/{attempt}/jobs?per_page=100")
        jobs: list[dict[str, Any]] = result["jobs"]
        if target.multiarch and (
            result.get("total_count") != len(jobs)
            or any(
                (job.get("run_id"), job.get("run_attempt"), job.get("head_sha"))
                != (run_id, attempt, args.sha)
                for job in jobs
            )
        ):
            raise ValueError(invalid)
        return jobs

    current_jobs = jobs_at(builder_attempt)
    builders = [job for job in current_jobs if job.get("name") == BUILDER_JOB]
    if [job.get("conclusion") for job in builders] != ["success"] or (
        target.multiarch and builders[0].get("status") != "completed"
    ):
        raise ValueError(invalid)
    for later_attempt in range(builder_attempt + 1, current_attempt + 1):
        current_jobs = jobs_at(later_attempt)
        if any(job.get("name") == BUILDER_JOB for job in current_jobs):
            raise ValueError(f"{invalid}: a later attempt has another chart builder")
    if (
        target.multiarch
        and not verifying
        and [
            (job.get("status"), job.get("conclusion"))
            for job in current_jobs
            if job.get("name") == ARM_JOB
        ]
        != [("completed", "success")]
    ):
        raise ValueError(invalid)
    if target.multiarch:
        latest = github(source, run_path)
        if (latest.get("run_attempt"), latest.get("status"), latest.get("conclusion")) != (
            current_attempt,
            expected_status,
            expected_conclusion,
        ):
            raise ValueError(invalid)
    return artifact_name[1]


def chart_manifest(
    registry: Registry, package: Path, checksum: str, target: Target = HISTORICAL
) -> str | None:
    remote = registry.manifest(target.version, CHART_LOOKUP_MEDIA, allow_missing=True)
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
    if any(config.get(key) != item for key, item in target.metadata.items()):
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


def receipt(output: str, reference: str, target: Target = HISTORICAL) -> str:
    pushed = re.findall(r"(?m)^Pushed: (\S+)\s*$", output)
    digests = re.findall(rf"(?m)^Digest: ({IMAGE_ID})\s*$", output)
    if pushed != [f"{reference}:{target.version}"] or len(digests) != 1:
        raise ValueError("Helm returned no unique receipt for the expected chart version")
    return digests[0]


def main() -> None:
    signal.signal(signal.SIGTERM, candidate.terminate)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    for name in ("candidate", "verify-candidate", "promote"):
        command = commands.add_parser(name)
        command.add_argument("--sha", required=True)
        command.add_argument("--version", required=True)
        command.add_argument("--ci-run", type=numeric, required=True)
        command.add_argument("--bundle", type=Path, required=True)
        if name != "candidate":
            command.add_argument("--run", type=numeric, required=True)
            command.add_argument("--attempt", type=numeric, required=True)
            command.add_argument("--artifact", type=numeric, required=True)
            command.add_argument("--checksum", required=True)
        if name == "promote":
            command.add_argument(
                "--preflight", action="store_true", help="verify Actions metadata before download"
            )
    args = parser.parse_args()
    source = candidate.CHECKOUT
    target = committed_target(source, args.sha)
    context(args, os.environ, target)
    if args.mode == "verify-candidate" and (
        not target.multiarch
        or args.run != os.environ.get("GITHUB_RUN_ID")
        or args.attempt != os.environ.get("GITHUB_RUN_ATTEMPT")
    ):
        raise ValueError("native verification requires the current multiarch candidate attempt")
    builder_attempt = artifact_proof(source, args, target) if args.mode != "candidate" else None
    if args.mode == "promote" and args.preflight:
        return

    def recheck_artifact() -> None:
        if artifact_proof(source, args, target) != builder_attempt:
            raise ValueError("the candidate artifact builder attempt changed")

    bundle = args.bundle.resolve()
    attempt = verify_main(source, args)
    image_proof(source, target)
    with tempfile.TemporaryDirectory(prefix="plotroom-chart-") as scratch:
        work = Path(scratch)
        if args.mode == "candidate":
            from chart_oci_smoke import smoke

            run = numeric(os.environ["GITHUB_RUN_ID"])
            run_attempt = numeric(os.environ["GITHUB_RUN_ATTEMPT"])
            package = package_chart(source, args.sha, bundle, work, target)
            checksum = digest(package)
            smoke(package, checksum, work, install=True, target=target)
            verify_main(source, args, attempt)
            write_bundle(package, record(args, attempt, run, run_attempt, checksum, target))
            print(f"{target.package} SHA-256 {checksum}")
            return
        assert builder_attempt is not None
        proof = record(args, attempt, args.run, builder_attempt, args.checksum, target)
        package = bundle_proof(bundle, proof, work, target)
        if args.mode == "verify-candidate":
            from chart_oci_smoke import smoke

            smoke(package, args.checksum, work, install=True, target=target, platform=ARM_PLATFORM)
            verify_main(source, args, attempt)
            recheck_artifact()
            return
        password = os.environ.pop("GHCR_TOKEN")
        if not password:
            raise ValueError("promotion requires the job's scoped GHCR token")
        registry = Registry(CHART_REPOSITORY, password)

        def prepare() -> None:
            image_proof(source, target)
            recheck_artifact()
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
                helm(work, "push", str(package), PUSH_PREFIX),
                COORDINATE.removeprefix("oci://"),
                target,
            )

        result = promote(
            lambda: chart_manifest(registry, package, args.checksum, target),
            prepare,
            lambda: verify_main_tip(source, args.sha),
            push,
        )
        print(f"{COORDINATE}:{target.version}@{result}")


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
