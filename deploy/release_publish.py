"""Gate and promote the exact artifact set produced by the release candidate builder."""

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
import tarfile
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import release_candidate as candidate

REPOSITORY = candidate.REPO
REGISTRY = f"ghcr.io/{REPOSITORY}"
OWNER = "mgd43b"
PLATFORM = "linux/amd64"
ARM_PLATFORM = "linux/arm64"
HEX = r"[0-9a-f]{64}"
IMAGE_ID = rf"sha256:{HEX}"
LOCAL_REFERENCE = r"plotroom:release-candidate-[0-9a-f]{32}"
IMAGE_MEDIA = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
INDEX_MEDIA = "application/vnd.oci.image.index.v1+json"
REGISTRY_MEDIA = (
    *IMAGE_MEDIA,
    INDEX_MEDIA,
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
MANIFEST_LIMIT = 4 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


HTTP = build_opener(ProxyHandler({}), NoRedirect())


def owner_dispatch(sha: str, env: Mapping[str, str]) -> None:
    expected = {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": f"{REPOSITORY}/.github/workflows/release.yml@refs/heads/main",
        "GITHUB_ACTOR": OWNER,
        "GITHUB_TRIGGERING_ACTOR": OWNER,
        "GITHUB_SHA": sha,
    }
    if any(env.get(name) != value for name, value in expected.items()):
        raise ValueError("publishing requires an owner dispatch of the reviewed main workflow")


def dispatch_context(args: argparse.Namespace, env: Mapping[str, str]) -> None:
    owner_dispatch(args.sha, env)
    if (
        not re.fullmatch("[0-9a-f]{40}", args.sha)
        or not re.fullmatch("[1-9][0-9]*", args.ci_run)
        or not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", args.version)
        or len(args.version) > 127
        or args.version == "0.0.0"
        or args.tag != f"v{args.version}"
    ):
        raise ValueError("require a full SHA, CI run, non-seed stable version, and matching v-tag")


def approved(source: Path, args: argparse.Namespace, env: Mapping[str, str]) -> int:
    dispatch_context(args, env)
    if candidate.committed_verifier()[0] != args.sha:
        raise ValueError("the committed verifier differs from the reviewed source")
    candidate.check_version(source, args.version)
    tag = candidate.github(source, f"git/ref/tags/{args.tag}")
    if tag.get("ref") != f"refs/tags/{args.tag}":
        raise ValueError("the exact approved tag was not found")
    target = tag["object"]
    if target["type"] == "tag" and re.fullmatch("[0-9a-f]{40}", target["sha"]):
        annotation = candidate.github(source, f"git/tags/{target['sha']}")
        if annotation.get("sha") != target["sha"] or annotation.get("tag") != args.tag:
            raise ValueError("the annotated tag does not match the approved tag")
        target = annotation["object"]
    if target.get("type") != "commit" or target.get("sha") != args.sha:
        raise ValueError("the approved tag does not resolve to the reviewed commit")
    return candidate.prove(source, args.sha, args.ci_run)


def digest(path: Path) -> str:
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"expected a regular file for {path.name}")
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def package_names(version: str) -> tuple[str, str]:
    return f"plotroom-{version}-py3-none-any.whl", f"plotroom-{version}.tar.gz"


def verify_bundle(
    folder: Path,
    args: argparse.Namespace,
    attempt: int,
    *,
    packages_only: bool = False,
    image_only: bool = False,
    provenance_sha: str | None = None,
) -> dict[str, Any]:
    packages = set(package_names(args.version))
    expected = {f"plotroom-{args.version}-image.tar"}
    if not image_only:
        expected |= packages
    names = packages if packages_only else expected
    if folder.is_symlink() or {entry.name for entry in folder.iterdir()} != names | {
        "provenance.json",
        "SHA256SUMS",
    }:
        raise ValueError("the candidate bundle contains missing or unexpected files")
    provenance = folder / "provenance.json"
    if digest(provenance) != (args.provenance_sha if provenance_sha is None else provenance_sha):
        raise ValueError("candidate provenance checksum differs from the build output")
    proof = json.loads(provenance.read_text())
    metadata = {
        "repository": REPOSITORY,
        "source_sha": args.sha,
        "verifier_sha": args.sha,
        "version": args.version,
        "ci_run": int(args.ci_run),
        "ci_run_attempt": attempt,
    }
    if any(proof.get(key) != value for key, value in metadata.items()):
        raise ValueError("candidate provenance differs from the reviewed release evidence")
    checksums = proof["artifacts"]
    if set(checksums) != expected or any(
        not re.fullmatch(HEX, value) for value in checksums.values()
    ):
        raise ValueError("candidate provenance must bind the exact approved artifact set")
    sums = folder / "SHA256SUMS"
    digest(sums)
    if sums.read_text() != "".join(
        f"{value}  {name}\n" for name, value in sorted(checksums.items())
    ):
        raise ValueError("candidate checksum list does not match provenance")
    if any(digest(folder / name) != checksums[name] for name in sorted(names)):
        raise ValueError("candidate artifact checksums do not match")
    image = proof["image"]
    if (
        image["artifact"] != f"plotroom-{args.version}-image.tar"
        or image["platform"] != (ARM_PLATFORM if image_only else PLATFORM)
        or not re.fullmatch(IMAGE_ID, image["id"])
        or not re.fullmatch(LOCAL_REFERENCE, image["reference"])
    ):
        raise ValueError("candidate image provenance is unsupported")
    return proof


def pypi_files(version: str) -> list[dict[str, Any]]:
    request = Request(
        f"https://pypi.org/pypi/plotroom/{version}/json",
        headers={"Cache-Control": "no-cache"},
    )
    try:
        with HTTP.open(request, timeout=10) as response:
            data = json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            exc.close()
            return []
        raise
    if data["info"]["name"] != "plotroom" or data["info"]["version"] != version:
        raise ValueError("PyPI returned a different project version")
    return data["urls"]


def missing_packages(
    proof: dict[str, Any],
    existing: list[dict[str, Any]],
) -> list[str]:
    expected = {name: proof["artifacts"][name] for name in package_names(proof["version"])}
    checked: set[str] = set()
    for entry in existing:
        name = entry["filename"]
        if (
            name not in expected
            or name in checked
            or entry["yanked"]
            or entry["digests"]["sha256"] != expected[name]
        ):
            raise ValueError("PyPI already contains an unexpected, yanked, or different file")
        checked.add(name)
    return sorted(expected.keys() - checked)


def stage_packages(
    bundle: Path,
    destination: Path,
    proof: dict[str, Any],
    existing: list[dict[str, Any]],
) -> bool:
    missing = missing_packages(proof, existing)
    destination.mkdir(mode=0o700)
    for name in missing:
        shutil.copyfile(bundle / name, destination / name)
        if digest(destination / name) != proof["artifacts"][name]:
            raise ValueError("copied distribution failed checksum verification")
    return bool(missing)


# PyPI lists an upload some seconds to a couple of minutes after it succeeds (0.1.1 and 0.1.2 each
# lagged past the old 30-second window). Wait up to ten minutes, with a growing delay, inside the
# publish job's 20-minute timeout.
PYPI_WAIT_SECONDS = 600
PYPI_DELAYS = (5, 10, 20, 30)


def verify_pypi(proof: dict[str, Any]) -> None:
    started = time.monotonic()
    attempt = 0
    while True:
        try:
            missing = missing_packages(proof, pypi_files(proof["version"]))
            problem = "the verified distribution set is incomplete on PyPI"
        except HTTPError as exc:
            if exc.code < 500:
                raise
            exc.close()
            missing, problem = ["(PyPI could not be read)"], f"PyPI answered HTTP {exc.code}"
        except (URLError, TimeoutError) as exc:
            missing, problem = ["(PyPI could not be read)"], f"PyPI could not be read: {exc}"
        if not missing:
            print(f"PyPI version {proof['version']} matches the verified wheel and sdist.")
            return
        elapsed = time.monotonic() - started
        delay = PYPI_DELAYS[min(attempt, len(PYPI_DELAYS) - 1)]
        if elapsed + delay > PYPI_WAIT_SECONDS:
            raise ValueError(
                f"{problem}: still missing {', '.join(missing)} after {elapsed:.0f} seconds"
            )
        print(f"PyPI does not list {', '.join(missing)} yet; checking again in {delay} seconds.")
        time.sleep(delay)
        attempt += 1


def logged_output(key: str, value: str) -> None:
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as handle:
        handle.write(f"{key}={value}\n")


@dataclass(frozen=True)
class RegistryManifest:
    raw: bytes
    digest: str
    value: dict[str, Any]

    def descriptor(self, platform: str, config_id: str) -> dict[str, Any]:
        if (
            self.value["mediaType"] not in IMAGE_MEDIA
            or self.value["config"]["digest"] != config_id
        ):
            raise ValueError("registry child differs from the verified image config")
        os_name, architecture = platform.split("/")
        return {
            "digest": self.digest,
            "mediaType": self.value["mediaType"],
            "platform": {"os": os_name, "architecture": architecture},
            "size": len(self.raw),
        }


class ImageRegistry:
    def __init__(self, password: str) -> None:
        self.password = password

    def authorization(self) -> str:
        # A child upload can outlive the short-lived registry bearer.
        credentials = base64.b64encode(f"{OWNER}:{self.password}".encode()).decode("ascii")
        query = urlencode({"service": "ghcr.io", "scope": f"repository:{REPOSITORY}:pull,push"})
        auth = Request(
            f"https://ghcr.io/token?{query}", headers={"Authorization": f"Basic {credentials}"}
        )
        with HTTP.open(auth, timeout=15) as response:
            return f"Bearer {json.load(response)['token']}"

    def lookup(self, reference: str, types: tuple[str, ...]) -> RegistryManifest | None:
        request = Request(
            f"https://ghcr.io/v2/{REPOSITORY}/manifests/{reference}",
            headers={
                "Authorization": self.authorization(),
                "Accept": ", ".join(types),
                "Cache-Control": "no-cache",
            },
        )
        try:
            with HTTP.open(request, timeout=15) as response:
                raw = response.read(MANIFEST_LIMIT + 1)
                remote = response.headers["Docker-Content-Digest"]
        except HTTPError as exc:
            with exc:
                if exc.code == 404:
                    codes = {error["code"] for error in json.load(exc)["errors"]}
                    if codes and codes <= {"MANIFEST_UNKNOWN", "NAME_UNKNOWN"}:
                        return None
            raise ValueError(
                f"could not establish the current registry manifest (HTTP {exc.code})"
            ) from None
        body = json.loads(raw)
        description = "manifest" if INDEX_MEDIA in types else "single-image manifest"
        if (
            len(raw) > MANIFEST_LIMIT
            or not isinstance(body, dict)
            or remote != f"sha256:{hashlib.sha256(raw).hexdigest()}"
            or body.get("mediaType") not in types
            or body.get("schemaVersion") != 2
            or (reference.startswith("sha256:") and reference != remote)
        ):
            raise ValueError(f"the registry did not return a verified {description}")
        return RegistryManifest(raw, remote, body)

    def put_index(self, version: str, raw: bytes) -> None:
        request = Request(
            f"https://ghcr.io/v2/{REPOSITORY}/manifests/{version}",
            data=raw,
            method="PUT",
            headers={
                "Authorization": self.authorization(),
                "Content-Type": INDEX_MEDIA,
                "If-None-Match": "*",
            },
        )
        try:
            with HTTP.open(request, timeout=30) as response:
                if (
                    response.status != 201
                    or response.headers["Docker-Content-Digest"]
                    != f"sha256:{hashlib.sha256(raw).hexdigest()}"
                ):
                    raise ValueError("GHCR index push did not return the expected digest")
        except HTTPError as exc:
            exc.close()
            if exc.code not in {409, 412}:
                raise ValueError(f"GHCR refused the exact index (HTTP {exc.code})") from None
            # A conditional conflict is acceptable only if the subsequent read
            # returns the exact same verified index bytes.


def registry_manifest(version: str, password: str) -> tuple[str, str] | None:
    manifest = ImageRegistry(password).lookup(version, IMAGE_MEDIA)
    if manifest is None:
        return None
    return manifest.digest, manifest.value["config"]["digest"]


def archived_config(
    path: Path, reference: str, *, platform: str = PLATFORM, proof: dict[str, Any] | None = None
) -> tuple[str, list[str]]:
    # Docker's classic and containerd stores disagree about the inspect Id.
    # The saved config bytes define the config digest on either store.
    with tarfile.open(path, mode="r:") as archive:
        member = archive.getmember("manifest.json")
        manifest = archive.extractfile(member) if member.isfile() else None
        if manifest is None:
            raise ValueError("the saved image has no Docker manifest")
        with manifest:
            entries = json.load(manifest)
            (entry,) = [item for item in entries if reference in (item["RepoTags"] or [])]
            if proof is not None and (len(entries) != 1 or entry["RepoTags"] != [reference]):
                raise ValueError(
                    "the candidate archive does not contain exactly its declared image"
                )
        member = archive.getmember(entry["Config"])
        config = archive.extractfile(member) if member.isfile() else None
        if config is None:
            raise ValueError("the saved image has no regular config file")
        with config:
            raw = config.read()
    data = json.loads(raw)
    layers = data["rootfs"]["diff_ids"]
    if (
        f"{data['os']}/{data['architecture']}" != platform
        or not layers
        or any(not re.fullmatch(IMAGE_ID, layer) for layer in layers)
    ):
        raise ValueError("unsupported image platform or root filesystem")
    if proof is not None and not image_labels_match(data["config"]["Labels"], proof):
        raise ValueError("candidate archive labels do not match its reviewed provenance")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}", layers


def image_labels_match(labels: dict[str, str], proof: dict[str, Any]) -> bool:
    return all(
        labels.get(key) == value
        for key, value in {
            "org.opencontainers.image.source": f"https://github.com/{REPOSITORY}",
            "org.opencontainers.image.revision": proof["source_sha"],
            "org.opencontainers.image.version": proof["version"],
        }.items()
    )


def verify_image(
    docker: Callable[..., subprocess.CompletedProcess[str]],
    reference: str,
    proof: dict[str, Any],
    layers: list[str],
    accepted_ids: set[str] | None = None,
    *,
    platform: str = PLATFORM,
) -> None:
    (loaded,) = json.loads(docker("image", "inspect", reference).stdout)
    labels = loaded["Config"]["Labels"]
    if (
        (accepted_ids is not None and loaded["Id"] not in accepted_ids)
        or f"{loaded['Os']}/{loaded['Architecture']}" != platform
        or loaded["RootFS"]["Layers"] != layers
        or not image_labels_match(labels, proof)
    ):
        raise ValueError("loaded image does not match candidate identity and labels")


def promote_image(
    docker: Callable[..., subprocess.CompletedProcess[str]],
    bundle: Path,
    proof: dict[str, Any],
    before_write: Callable[[], None],
    lookup: Callable[[], tuple[str, str] | None],
) -> str:
    image = proof["image"]
    local_reference = image["reference"]
    reference = f"{REGISTRY}:{proof['version']}"
    archive = bundle / image["artifact"]
    config_id, layers = archived_config(archive, local_reference)
    docker("image", "load", "--platform", PLATFORM, "--input", str(archive))
    verify_image(docker, local_reference, proof, layers)

    current = lookup()
    if current is None:
        docker("image", "tag", local_reference, reference)
        current = lookup()
        if current is None:
            before_write()
            pushed = docker("image", "push", "--platform", PLATFORM, reference, timeout=600)
            digests = re.findall(rf"(?m)^\S+: digest: ({IMAGE_ID}) size: \d+\s*$", pushed.stdout)
            current = lookup()
            if current is None or digests != [current[0]]:
                raise ValueError("the registry manifest differs from the Docker push receipt")
    if current is None:
        raise ValueError("the registry does not expose the pushed version tag")
    value, remote_id = current
    if remote_id != config_id:
        raise ValueError("existing registry image differs from the verified candidate")
    published = f"{REGISTRY}@{value}"
    docker("image", "pull", "--platform", PLATFORM, published, timeout=600)
    verify_image(docker, published, proof, layers, {value, config_id})
    print(
        f"{REGISTRY}@{value} source=https://github.com/{REPOSITORY} "
        f"revision={proof['source_sha']} version={proof['version']}"
    )
    return value


@dataclass(frozen=True)
class ApprovedImage:
    platform: str
    reference: str
    archive: Path
    config_id: str
    layers: list[str]
    proof: dict[str, Any]

    @property
    def stage(self) -> str:
        return f"plotroom-{self.platform.split('/')[1]}-{self.config_id.removeprefix('sha256:')}"


def approved_image(bundle: Path, proof: dict[str, Any], platform: str) -> ApprovedImage:
    image = proof["image"]
    archive = bundle / image["artifact"]
    reference = image["reference"]
    config_id, layers = archived_config(archive, reference, platform=platform, proof=proof)
    return ApprovedImage(platform, reference, archive, config_id, layers, proof)


def confirmed_child(
    docker: Callable[..., subprocess.CompletedProcess[str]],
    image: ApprovedImage,
    child: RegistryManifest,
) -> dict[str, Any]:
    descriptor = child.descriptor(image.platform, image.config_id)
    reference = f"{REGISTRY}@{child.digest}"
    docker("image", "pull", "--platform", image.platform, reference, timeout=600)
    verify_image(
        docker,
        reference,
        image.proof,
        image.layers,
        {image.config_id, child.digest},
        platform=image.platform,
    )
    return descriptor


def index_bytes(descriptors: list[dict[str, Any]]) -> bytes:
    return json.dumps(
        {"schemaVersion": 2, "mediaType": INDEX_MEDIA, "manifests": descriptors},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def confirmed_index(
    docker: Callable[..., subprocess.CompletedProcess[str]],
    registry: ImageRegistry,
    images: tuple[ApprovedImage, ApprovedImage],
    current: RegistryManifest,
) -> list[dict[str, Any]]:
    if current.value["mediaType"] != INDEX_MEDIA or len(current.value["manifests"]) != len(images):
        raise ValueError("existing release is not the exact two-platform OCI index")
    descriptors = []
    for image, descriptor in zip(images, current.value["manifests"], strict=True):
        expected_platform = {"os": "linux", "architecture": image.platform.split("/")[1]}
        if descriptor["platform"] != expected_platform or not re.fullmatch(
            IMAGE_ID, descriptor["digest"]
        ):
            raise ValueError("existing index has an unexpected platform or child digest")
        child = registry.lookup(descriptor["digest"], REGISTRY_MEDIA)
        if child is None:
            raise ValueError("the existing index points to a missing registry child")
        descriptors.append(confirmed_child(docker, image, child))
    if current.raw != index_bytes(descriptors):
        raise ValueError("existing index differs from the verified candidate")
    return descriptors


def promote_index(
    docker: Callable[..., subprocess.CompletedProcess[str]],
    registry: ImageRegistry,
    bundle: Path,
    proof: dict[str, Any],
    arm_bundle: Path,
    arm_proof: dict[str, Any],
    before_write: Callable[[], None],
) -> tuple[str, str, str]:
    if any(
        arm_proof[key] != proof[key]
        for key in (
            "repository",
            "source_sha",
            "verifier_sha",
            "version",
            "ci_run",
            "ci_run_attempt",
        )
    ):
        raise ValueError("native bundles do not share the exact reviewed release evidence")
    images = (
        approved_image(bundle, proof, PLATFORM),
        approved_image(arm_bundle, arm_proof, ARM_PLATFORM),
    )
    if images[0].reference == images[1].reference:
        raise ValueError("native image bundles must use distinct local references")
    for image in images:
        docker(
            "image",
            "load",
            "--platform",
            image.platform,
            "--input",
            str(image.archive),
            timeout=120,
        )
        verify_image(
            docker,
            image.reference,
            image.proof,
            image.layers,
            {image.config_id, image.proof["image"]["id"]},
            platform=image.platform,
        )

    version = proof["version"]
    current = registry.lookup(version, REGISTRY_MEDIA)
    if current is not None:
        descriptors = confirmed_index(docker, registry, images, current)
        before_write()
        if registry.lookup(version, REGISTRY_MEDIA) != current:
            raise ValueError("the verified release index changed during readback")
        return current.digest, descriptors[0]["digest"], descriptors[1]["digest"]

    staged = [registry.lookup(image.stage, REGISTRY_MEDIA) for image in images]
    descriptors = [
        None if manifest is None else confirmed_child(docker, image, manifest)
        for image, manifest in zip(images, staged, strict=True)
    ]
    for index, image in enumerate(images):
        if descriptors[index] is not None:
            continue
        reference = f"{REGISTRY}:{image.stage}"
        docker("image", "tag", image.reference, reference)
        before_write()
        if registry.lookup(version, REGISTRY_MEDIA) is not None:
            raise ValueError("release index appeared during child staging")
        child = registry.lookup(image.stage, REGISTRY_MEDIA)
        if child is None:
            # The classic store holds one verified image per staging reference.
            result = docker("image", "push", reference, timeout=600)
            digests = re.findall(rf"(?m)^\S+: digest: ({IMAGE_ID}) size: \d+\s*$", result.stdout)
            child = registry.lookup(image.stage, REGISTRY_MEDIA)
            if child is None or digests != [child.digest]:
                raise ValueError("registry child differs from the Docker push receipt")
        descriptors[index] = confirmed_child(docker, image, child)

    # No command pushes the stable version as a single image.
    amd64, arm64 = descriptors
    if amd64 is None or arm64 is None:
        raise ValueError("both native registry children are required")
    raw = index_bytes([amd64, arm64])
    before_write()
    current = registry.lookup(version, REGISTRY_MEDIA)
    if current is None:
        registry.put_index(version, raw)
        current = registry.lookup(version, REGISTRY_MEDIA)
    if current is None or current.raw != raw:
        raise ValueError("registry version does not expose the exact verified OCI index")
    return current.digest, amd64["digest"], arm64["digest"]


def publish_ghcr(
    bundle: Path,
    proof: dict[str, Any],
    arm_bundle: Path,
    arm_proof: dict[str, Any],
    before_write: Callable[[], None],
) -> tuple[str, str, str]:
    password = os.environ.pop("GHCR_TOKEN")
    if not password:
        raise ValueError("the GHCR job did not receive its repository token")
    executable = shutil.which("docker")
    if executable is None:
        raise ValueError("the Docker CLI is required for GHCR promotion")
    with tempfile.TemporaryDirectory(prefix="plotroom-ghcr-") as scratch:
        env = {**candidate.BUILD_ENV, "HOME": scratch, "DOCKER_CONFIG": scratch}

        def docker(
            *command: str,
            check: bool = True,
            timeout: int = 60,
            data: str | None = None,
        ) -> subprocess.CompletedProcess[str]:
            # Use stdin for credentials and keep tool diagnostics out of workflow output.
            try:
                return subprocess.run(  # noqa: S603 - fixed Docker commands, no shell
                    (executable, *command),
                    capture_output=True,
                    text=True,
                    input=data,
                    env=env,
                    check=check,
                    timeout=timeout,
                )
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                raise RuntimeError(f"GHCR Docker operation failed: {command[0]}") from exc

        docker("login", "ghcr.io", "--username", OWNER, "--password-stdin", data=password + "\n")
        return promote_index(
            docker,
            ImageRegistry(password),
            bundle,
            proof,
            arm_bundle,
            arm_proof,
            before_write,
        )


def main() -> None:
    signal.signal(signal.SIGTERM, candidate.terminate)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=["build", "build-arm64", "prepare-pypi", "verify-pypi", "ghcr"]
    )
    parser.add_argument("--sha", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--ci-run", required=True)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--provenance-sha")
    parser.add_argument("--arm-bundle", type=Path)
    parser.add_argument("--arm-provenance-sha")
    parser.add_argument("--ci-attempt", type=int)
    parser.add_argument("--pending", type=Path)
    args = parser.parse_args()
    source = Path.cwd()
    try:
        if args.command == "verify-pypi":
            dispatch_context(args, os.environ)
            if args.ci_attempt is None or args.ci_attempt < 1:
                raise ValueError("the build CI attempt is required for receipt verification")
            verify_pypi(verify_bundle(args.bundle, args, args.ci_attempt, packages_only=True))
            return
        if args.command == "ghcr" and (
            args.arm_bundle is None
            or not args.arm_provenance_sha
            or not re.fullmatch(HEX, args.arm_provenance_sha)
        ):
            raise ValueError("the verified ARM64 bundle and its provenance checksum are required")
        attempt = approved(source, args, os.environ)
        if args.command in ("build", "build-arm64"):
            image_only = args.command == "build-arm64"
            if args.ci_attempt is not None and args.ci_attempt != attempt:
                raise ValueError("the finalized release CI attempt has changed")
            candidate.build(
                argparse.Namespace(
                    source=source,
                    sha=args.sha,
                    version=args.version,
                    ci_run=args.ci_run,
                    output=args.bundle,
                    preserve_image_reference=True,
                    platform=ARM_PLATFORM if image_only else PLATFORM,
                    image_only=image_only,
                    ci_attempt=attempt,
                )
            )
            args.provenance_sha = digest(args.bundle / "provenance.json")
            proof = verify_bundle(args.bundle, args, attempt, image_only=image_only)
            if not image_only:
                missing_packages(proof, pypi_files(args.version))
            if approved(source, args, os.environ) != attempt:
                raise ValueError("the reviewed CI attempt changed during the build")
            logged_output("provenance_sha", args.provenance_sha)
            logged_output("ci_attempt", str(attempt))
            logged_output("sha", args.sha)
            logged_output("tag_name", args.tag)
            logged_output("version", args.version)
        else:
            if not args.provenance_sha or not re.fullmatch(HEX, args.provenance_sha):
                raise ValueError("a build provenance checksum is required for promotion")
            if args.command == "prepare-pypi" and args.pending is None:
                raise ValueError("a staging directory is required for PyPI")
            proof = verify_bundle(
                args.bundle, args, attempt, packages_only=args.command == "prepare-pypi"
            )

            def recheck() -> None:
                if approved(source, args, os.environ) != attempt:
                    raise ValueError("the reviewed CI attempt changed before promotion")

            if args.command == "prepare-pypi":
                pending = stage_packages(args.bundle, args.pending, proof, pypi_files(args.version))
                recheck()
                logged_output("pending", str(pending).lower())
            else:
                arm_proof = verify_bundle(
                    args.arm_bundle,
                    args,
                    attempt,
                    image_only=True,
                    provenance_sha=args.arm_provenance_sha,
                )
                missing_packages(proof, pypi_files(args.version))
                index, amd64, arm64 = publish_ghcr(
                    args.bundle, proof, args.arm_bundle, arm_proof, recheck
                )
                print(
                    f"{REGISTRY}@{index} linux/amd64={amd64} linux/arm64={arm64} "
                    f"revision={args.sha} version={args.version}"
                )
                logged_output("index_digest", index)
                logged_output("amd64_digest", amd64)
                logged_output("arm64_digest", arm64)
    except (
        KeyError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        parser.exit(1, f"Release operation refused: {exc}\n")


if __name__ == "__main__":
    main()
