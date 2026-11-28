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
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import release_candidate as candidate

REPOSITORY = candidate.REPO
REGISTRY = f"ghcr.io/{REPOSITORY}"
OWNER = "mgd43b"
PLATFORM = "linux/amd64"
HEX = r"[0-9a-f]{64}"
IMAGE_ID = rf"sha256:{HEX}"
LOCAL_REFERENCE = r"plotroom:release-candidate-[0-9a-f]{32}"
IMAGE_MEDIA = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)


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
) -> dict[str, Any]:
    packages = set(package_names(args.version))
    expected = packages | {f"plotroom-{args.version}-image.tar"}
    names = packages if packages_only else expected
    if folder.is_symlink() or {entry.name for entry in folder.iterdir()} != names | {
        "provenance.json",
        "SHA256SUMS",
    }:
        raise ValueError("the candidate bundle contains missing or unexpected files")
    provenance = folder / "provenance.json"
    if digest(provenance) != args.provenance_sha:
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
        raise ValueError("candidate provenance must bind exactly the wheel, sdist, and image")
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
        or image["platform"] != PLATFORM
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


def verify_pypi(proof: dict[str, Any]) -> None:
    for count in range(6):
        if not missing_packages(proof, pypi_files(proof["version"])):
            print(f"PyPI version {proof['version']} matches the verified wheel and sdist.")
            return
        if count < 5:
            time.sleep(5)
    raise ValueError("the verified distribution set is incomplete on PyPI")


def logged_output(key: str, value: str) -> None:
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as handle:
        handle.write(f"{key}={value}\n")


def registry_manifest(version: str, password: str) -> tuple[str, str] | None:
    # Docker manifest inspect can collapse a registry 401 into "no such manifest".
    # Check status and the registry error code before authorizing a first push.
    credentials = base64.b64encode(f"{OWNER}:{password}".encode()).decode("ascii")
    query = urlencode({"service": "ghcr.io", "scope": f"repository:{REPOSITORY}:pull,push"})
    auth = Request(
        f"https://ghcr.io/token?{query}", headers={"Authorization": f"Basic {credentials}"}
    )
    with HTTP.open(auth, timeout=15) as response:
        bearer = json.load(response)["token"]
    manifest = Request(
        f"https://ghcr.io/v2/{REPOSITORY}/manifests/{version}",
        headers={"Authorization": f"Bearer {bearer}", "Accept": ", ".join(IMAGE_MEDIA)},
    )
    try:
        with HTTP.open(manifest, timeout=15) as response:
            raw = response.read()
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
    if (
        remote != f"sha256:{hashlib.sha256(raw).hexdigest()}"
        or body.get("mediaType") not in IMAGE_MEDIA
        or body.get("schemaVersion") != 2
    ):
        raise ValueError("the registry did not return a verified single-image manifest")
    return remote, body["config"]["digest"]


def archived_config(path: Path, reference: str) -> tuple[str, list[str]]:
    # Docker's classic and containerd stores disagree about the inspect Id.
    # The saved config bytes define the config digest on either store.
    with tarfile.open(path, mode="r:") as archive:
        manifest = archive.extractfile("manifest.json")
        if manifest is None:
            raise ValueError("the saved image has no Docker manifest")
        with manifest:
            (entry,) = [
                item for item in json.load(manifest) if reference in (item["RepoTags"] or [])
            ]
        member = archive.getmember(entry["Config"])
        config = archive.extractfile(member) if member.isfile() else None
        if config is None:
            raise ValueError("the saved image has no regular config file")
        with config:
            raw = config.read()
    data = json.loads(raw)
    layers = data["rootfs"]["diff_ids"]
    if (
        f"{data['os']}/{data['architecture']}" != PLATFORM
        or not layers
        or any(not re.fullmatch(IMAGE_ID, layer) for layer in layers)
    ):
        raise ValueError("unsupported image platform or root filesystem")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}", layers


def verify_image(
    docker: Callable[..., subprocess.CompletedProcess[str]],
    reference: str,
    proof: dict[str, Any],
    layers: list[str],
    accepted_ids: set[str] | None = None,
) -> None:
    (loaded,) = json.loads(docker("image", "inspect", reference).stdout)
    labels = loaded["Config"]["Labels"]
    if (
        (accepted_ids is not None and loaded["Id"] not in accepted_ids)
        or f"{loaded['Os']}/{loaded['Architecture']}" != PLATFORM
        or loaded["RootFS"]["Layers"] != layers
        or labels["org.opencontainers.image.source"] != f"https://github.com/{REPOSITORY}"
        or labels["org.opencontainers.image.revision"] != proof["source_sha"]
        or labels["org.opencontainers.image.version"] != proof["version"]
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


def publish_ghcr(
    bundle: Path,
    proof: dict[str, Any],
    before_write: Callable[[], None],
) -> None:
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
        promote_image(
            docker,
            bundle,
            proof,
            before_write,
            lambda: registry_manifest(proof["version"], password),
        )


def main() -> None:
    signal.signal(signal.SIGTERM, candidate.terminate)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["build", "prepare-pypi", "verify-pypi", "ghcr"])
    parser.add_argument("--sha", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--ci-run", required=True)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--provenance-sha")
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
        attempt = approved(source, args, os.environ)
        if args.command == "build":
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
                )
            )
            args.provenance_sha = digest(args.bundle / "provenance.json")
            proof = verify_bundle(args.bundle, args, attempt)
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
                missing_packages(proof, pypi_files(args.version))
                publish_ghcr(args.bundle, proof, recheck)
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
