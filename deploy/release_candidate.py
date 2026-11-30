"""Build and verify a local release candidate from the current green main commit."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import uuid
import zipfile
from collections.abc import Mapping
from contextlib import suppress
from email.parser import BytesParser
from functools import partial
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

REPO = "mgd43b/plotroom"
WORKFLOW = ".github/workflows/ci.yml"
REQUIRED_JOBS = {"check (python 3.14)", "check (python 3.15)", "image", "image-arm64", "helm"}
NATIVE_MACHINES = {
    "linux/amd64": ("x86_64", "amd64"),
    "linux/arm64": ("aarch64", "arm64"),
}
PROJECT = "release-candidate"
CHECKOUT = Path(__file__).resolve().parents[1]
# Build and smoke processes receive a clean environment. Only gh reads CI credentials.
BUILD_ENV = {
    key: os.environ[key]
    for key in ("HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "RUNNER_TEMP")
    if key in os.environ
}


def run(
    *command: str,
    cwd: Path,
    timeout: int = 600,
    capture: bool = False,
    environment: Mapping[str, str] = BUILD_ENV,
) -> str:
    if command[0] == "docker":
        environment = {
            **BUILD_ENV,
            "HOME": str(cwd.parent / "docker-home"),
            "DOCKER_CONFIG": str(cwd.parent / "docker-config"),
        }
    result = subprocess.run(  # noqa: S603 - command is an argv for a known local tool
        command,
        cwd=cwd,
        env=environment,
        check=True,
        text=True,
        timeout=timeout,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout or ""


def github(source: Path, resource: str) -> dict[str, Any]:
    executable = shutil.which("gh")
    if executable is None:
        raise ValueError("the GitHub CLI is required for read-only CI proof")
    return json.loads(
        subprocess.check_output(  # noqa: S603 - read-only gh API call
            [
                executable,
                "api",
                "--method",
                "GET",
                "--hostname",
                "github.com",
                f"repos/{REPO}/{resource}",
            ],
            cwd=source,
            timeout=30,
        )
    )


def prove(source: Path, sha: str, run_id: str) -> int:
    if run("git", "rev-parse", "HEAD", cwd=source, capture=True).strip() != sha:
        raise ValueError("checkout HEAD differs from the reviewed SHA")
    workflow_id = github(source, "actions/workflows/ci.yml")["id"]
    resource = f"actions/runs/{run_id}"
    ci = github(source, resource)
    if (
        ci.get("workflow_id") != workflow_id
        or ci.get("path") != WORKFLOW
        or ci.get("head_sha") != sha
        or ci.get("head_branch") != "main"
        or (ci.get("head_repository") or {}).get("full_name") != REPO
        or ci.get("event") != "push"
        or ci.get("status") != "completed"
        or ci.get("conclusion") != "success"
    ):
        raise ValueError("a successful push run of CI for the exact reviewed main SHA is required")
    attempt = int(ci["run_attempt"])
    jobs = github(source, f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    passed = {job["name"] for job in jobs if job["conclusion"] == "success"}
    if missing := REQUIRED_JOBS - passed:
        raise ValueError("CI attempt lacks successful jobs: " + ", ".join(sorted(missing)))
    latest = github(source, resource)
    if (
        latest.get("run_attempt") != attempt
        or latest.get("status") != "completed"
        or latest.get("conclusion") != "success"
    ):
        raise ValueError("the CI run attempt changed during proof")
    if github(source, "git/ref/heads/main").get("object", {}).get("sha") != sha:
        raise ValueError("the reviewed SHA is no longer the current main tip")
    return attempt


def archive(source: Path, sha: str, destination: Path) -> None:
    destination.mkdir()
    tar_path = destination.parent / "source.tar"
    # A scratch Git directory borrows only the objects. Local replacement refs,
    # config, and info/attributes do not participate in the archive.
    environment = {
        **BUILD_ENV,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
    }
    git = partial(run, "git", "--no-replace-objects", environment=environment)
    objects = git(
        "rev-parse", "--path-format=absolute", "--git-path", "objects", cwd=source, capture=True
    ).removesuffix("\n")
    if "\n" in objects:
        raise ValueError("Git object directory path may not contain a newline")
    metadata = destination.parent / "archive.git"
    git("init", "--bare", "--quiet", "--template=", str(metadata), cwd=destination.parent)
    (metadata / "objects" / "info" / "alternates").write_text(objects + "\n")
    git(
        f"--git-dir={metadata}",
        "-c",
        f"core.attributesFile={os.devnull}",
        "archive",
        "--format=tar",
        "-o",
        str(tar_path),
        sha,
        cwd=destination.parent,
    )
    with tarfile.open(tar_path) as tar:
        tar.extractall(destination, filter="data")
    tar_path.unlink()


def check_version(source: Path, version: str) -> None:
    project = tomllib.loads((source / "pyproject.toml").read_text())["project"]
    lock = tomllib.loads((source / "uv.lock").read_text())
    manifest = json.loads((source / ".release-please-manifest.json").read_text())
    config = json.loads((source / "release-please-config.json").read_text())["packages"]["."]
    (locked,) = (
        p for p in lock["package"] if p["name"] == "plotroom" and p["source"] == {"editable": "."}
    )
    if (
        project["name"] != "plotroom"
        or config["release-type"] != "python"
        or config["package-name"] != "plotroom"
        or not version == project["version"] == locked["version"] == manifest["."]
    ):
        raise ValueError(
            "the reviewed version, Python project, release manifest, and lockfile must agree"
        )


def metadata(data: bytes, version: str) -> None:
    headers = BytesParser().parsebytes(data)
    if (headers["Name"], headers["Version"], headers["Requires-Python"]) != (
        "plotroom",
        version,
        ">=3.14",
    ):
        raise ValueError("unexpected candidate package metadata")


def artifact(folder: Path, pattern: str) -> Path:
    files = list(folder.glob(pattern))
    if len(files) != 1 or files[0].is_symlink() or not files[0].is_file():
        raise ValueError(f"expected one regular artifact matching {pattern}")
    return files[0]


def committed_verifier() -> tuple[str, str]:
    git = partial(run, "git", "--no-replace-objects", cwd=CHECKOUT, capture=True)
    revision = git("rev-parse", "HEAD").strip()
    code = git("show", f"{revision}:deploy/release_candidate.py")
    if code != Path(__file__).read_text():
        raise ValueError("run the candidate verifier from its committed checkout")
    return revision, code


def python_artifacts(
    source: Path,
    work: Path,
    output: Path,
    version: str,
    verifier: Path,
) -> None:
    home = work / "build-home"
    home.mkdir()
    environment = {
        **BUILD_ENV,
        # This private home belongs only to build and smoke subprocesses.
        "HOME": str(home),
        "NETRC": os.devnull,
        "UV_NO_CONFIG": "1",
        "UV_KEYRING_PROVIDER": "disabled",
        "UV_PYTHON_PREFERENCE": "only-managed",
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
    }
    uv = partial(run, "uv", environment=environment)
    uv("lock", "--check", cwd=source)
    uv(
        "build",
        "--no-create-gitignore",
        "--sdist",
        "--wheel",
        "--python",
        "3.14",
        "--out-dir",
        str(output),
        cwd=source,
    )
    wheel = artifact(output, "*.whl")
    sdist = artifact(output, "*.tar.gz")
    with zipfile.ZipFile(wheel) as wheel_zip:
        (name,) = (n for n in wheel_zip.namelist() if n.endswith(".dist-info/METADATA"))
        if wheel_zip.testzip() is not None:
            raise ValueError("candidate wheel failed its ZIP integrity check")
        metadata(wheel_zip.read(name), version)
    with tarfile.open(sdist) as sdist_tar:
        package_info = sdist_tar.extractfile(f"plotroom-{version}/PKG-INFO")
        if package_info is None:
            raise ValueError("source distribution is missing PKG-INFO")
        with package_info:
            metadata(package_info.read(), version)
    rebuilt_output = work / "rebuilt"
    uv(
        "build",
        "--no-create-gitignore",
        "--wheel",
        "--python",
        "3.14",
        "--out-dir",
        str(rebuilt_output),
        str(sdist),
        cwd=work,
    )
    rebuilt = artifact(rebuilt_output, "*.whl")
    with zipfile.ZipFile(wheel) as original, zipfile.ZipFile(rebuilt) as from_sdist:
        if sorted(original.namelist()) != sorted(from_sdist.namelist()) or any(
            original.read(name) != from_sdist.read(name) for name in original.namelist()
        ):
            raise ValueError("the source distribution does not reproduce the wheel contents")

    requirements = work / "requirements.txt"
    uv(
        "export",
        "--locked",
        "--no-dev",
        "--no-emit-project",
        "--output-file",
        str(requirements),
        cwd=source,
        capture=True,
    )
    venv = work / "venv"
    uv("venv", "--python", "3.14", str(venv), cwd=work)
    python = str(venv / "bin" / "python")
    uv("pip", "sync", "--require-hashes", "--python", python, str(requirements), cwd=work)
    uv("pip", "install", "--no-deps", "--python", python, str(wheel), cwd=work)
    uv("pip", "check", "--python", python, cwd=work)
    outside = work / "installed-smoke"
    outside.mkdir()
    smoke = [python, "-I", str(verifier), "_installed_smoke", version]
    with subprocess.Popen(  # noqa: S603 - installed-wheel verifier, no shell
        smoke,
        cwd=outside,
        env=environment,
        start_new_session=True,
    ) as child:
        try:
            status = child.wait(timeout=60)
        except BaseException:
            child.terminate()
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
            raise
        if status:
            raise subprocess.CalledProcessError(status, smoke)


async def snapshot(cli: str, url: str, bearer: str, cwd: Path) -> None:
    from mcp.client.client import Client
    from mcp.client.stdio import StdioServerParameters

    params = StdioServerParameters(
        command=cli,
        args=["connect", "--stdio", "--url", url],
        env={**BUILD_ENV, "PLOTROOM_TOKEN": bearer},
        cwd=cwd,
    )
    async with asyncio.timeout(12), Client(params, mode="legacy") as client:
        response = await client.call_tool("snapshot", {})
        data = json.loads(response.content[0].text)
        if response.is_error or not data.get("ok") or data["data"]["project"] != PROJECT:
            raise ValueError("installed wheel did not return an authenticated project snapshot")


def ready(url: str) -> bool:
    # Both callers construct a fixed loopback URL with a numeric port.
    with urlopen(url, timeout=1) as response:  # noqa: S310 - loopback HTTP
        return response.status == 200 and json.load(response) == {
            "status": "ready",
            "projects": {PROJECT: "ready"},
        }


def installed_smoke(version: str) -> None:
    import plotroom

    installed = importlib.metadata.distribution("plotroom")
    if (
        installed.version != version
        or not Path(plotroom.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
        or json.loads(installed.read_text("direct_url.json") or "{}").get("dir_info")
    ):
        raise ValueError("smoke test must import the candidate wheel from its virtual environment")
    cwd = Path.cwd()
    config = cwd / "plotroom.toml"
    config.write_text(
        f'data_dir = "data"\nhost = "127.0.0.1"\nport = 0\n[projects.{PROJECT}]\nwatchers = []\n'
    )
    cli = str(Path(sys.prefix) / "bin" / "plotroom")
    token = json.loads(
        run(
            cli,
            "token",
            "issue",
            "--project",
            PROJECT,
            "--role",
            "orchestrator",
            "--config",
            str(config),
            "--no-local",
            cwd=cwd,
            capture=True,
            timeout=10,
        )
    )
    publication = cwd / "data" / "plotroom.port"
    try:
        with (
            (cwd / "serve.log").open("wb") as log,
            subprocess.Popen(  # noqa: S603 - installed CLI
                [cli, "serve", "--config", str(config)],
                stdout=log,
                stderr=subprocess.STDOUT,
                env=BUILD_ENV,
            ) as daemon,
        ):
            try:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline and daemon.poll() is None:
                    with suppress(FileNotFoundError, URLError):
                        listener = json.loads(publication.read_text())
                        url = f"http://127.0.0.1:{int(listener['port'])}"
                        if (
                            listener["pid"] == daemon.pid
                            and listener["host"] == "127.0.0.1"
                            and ready(f"{url}/readyz")
                        ):
                            break
                    time.sleep(0.1)
                else:
                    raise RuntimeError((cwd / "serve.log").read_text())
                asyncio.run(snapshot(cli, f"{url}/mcp", token["token"], cwd))
            finally:
                daemon.terminate()
                try:
                    daemon.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    daemon.kill()
                    raise
    finally:
        run(
            cli,
            "token",
            "revoke",
            token["token_id"],
            "--config",
            str(config),
            "--no-local",
            cwd=cwd,
            timeout=5,
        )
    print("Installed wheel passed loopback readiness and authenticated stdio snapshot.")


def require_native_image_builder(source: Path, platform: str) -> None:
    machines = NATIVE_MACHINES[platform]
    host = os.uname()
    if host.sysname != "Linux" or host.machine not in machines:
        raise ValueError(f"candidate runner is not native to {platform}")
    daemon = run(
        "docker",
        "info",
        "--format",
        "{{.OSType}}/{{.Architecture}}",
        cwd=source,
        capture=True,
        timeout=15,
    ).strip()
    if daemon not in {f"linux/{machine}" for machine in machines}:
        raise ValueError(f"candidate Docker daemon is not native to {platform}")


def image_artifact(
    source: Path,
    output: Path,
    sha: str,
    version: str,
    *,
    preserve_reference: bool = False,
    platform: str | None = None,
) -> dict[str, str]:
    platform_option = ("--platform", platform) if platform else ()
    if platform:
        require_native_image_builder(source, platform)
    tag = f"plotroom:release-candidate-{uuid.uuid4().hex}"
    container = f"plotroom-rc-{uuid.uuid4().hex}"
    labels = {
        "org.opencontainers.image.source": f"https://github.com/{REPO}",
        "org.opencontainers.image.revision": sha,
        "org.opencontainers.image.version": version,
    }
    try:
        run(
            "docker",
            "build",
            *platform_option,
            "--tag",
            tag,
            *(word for key, value in labels.items() for word in ("--label", f"{key}={value}")),
            ".",
            cwd=source,
        )
        (info,) = json.loads(run("docker", "image", "inspect", tag, cwd=source, capture=True))
        if any(info["Config"]["Labels"].get(key) != value for key, value in labels.items()):
            raise ValueError("candidate image labels do not match the reviewed source and version")
        actual_platform = f"{info['Os']}/{info['Architecture']}"
        if platform and actual_platform != platform:
            raise ValueError("candidate image platform differs from the requested native platform")
        image_id = info["Id"]
        run(
            "docker",
            "run",
            *platform_option,
            "--pull",
            "never",
            "--detach",
            "--network",
            "none",
            "--name",
            container,
            "--tmpfs",
            "/data:uid=10001,gid=10001,mode=0700",
            "--env",
            f"PLOTROOM_PROJECTS={PROJECT}",
            "--env",
            "PLOTROOM_DATA_DIR=/data",
            "--env",
            "PLOTROOM_HOST=127.0.0.1",
            "--env",
            "PLOTROOM_PORT=8765",
            image_id,
            cwd=source,
        )
        if platform:
            machine = run(
                "docker", "exec", container, "uname", "-m", cwd=source, capture=True, timeout=10
            ).strip()
            if machine not in NATIVE_MACHINES[platform]:
                raise ValueError("candidate container did not report the requested native platform")
        run(
            "docker",
            "exec",
            container,
            "python",
            "-c",
            "from importlib.metadata import version; "
            f"raise SystemExit(version('plotroom') != {version!r})",
            cwd=source,
            timeout=10,
        )
        deadline = time.monotonic() + 25
        probe = f"""import json
from urllib.request import urlopen

try:
    with urlopen("http://127.0.0.1:8765/readyz", timeout=1) as response:
        expected = {{{PROJECT!r}: "ready"}}
        ready = response.status == 200 and json.load(response)["projects"] == expected
except OSError:
    ready = False
raise SystemExit(0 if ready else 1)
"""
        while time.monotonic() < deadline:
            try:
                run(
                    "docker",
                    "exec",
                    container,
                    "python",
                    "-c",
                    probe,
                    cwd=source,
                    timeout=5,
                    capture=True,
                )
                break
            except subprocess.CalledProcessError:
                time.sleep(0.5)
        else:
            run("docker", "logs", container, cwd=source)
            raise RuntimeError("candidate image did not become ready")
        name = f"plotroom-{version}-image.tar"
        reference = tag if preserve_reference else image_id
        run(
            "docker",
            "image",
            "save",
            *platform_option,
            "--output",
            str(output / name),
            reference,
            cwd=source,
        )
        print(f"Local {actual_platform} candidate image passed loopback readiness.")
        proof = {
            "artifact": name,
            "id": image_id,
            "platform": actual_platform,
        }
        if preserve_reference:
            proof["reference"] = reference
        return proof
    finally:
        original_error = sys.exception()
        cleanup_failed = False
        for command in (
            ("docker", "container", "rm", "--force", container),
            ("docker", "image", "rm", tag),
        ):
            try:
                run(*command, cwd=source, timeout=15, capture=True)
            except (OSError, subprocess.SubprocessError) as exc:
                cleanup_failed = True
                print(f"Candidate Docker cleanup: {exc}", file=sys.stderr)
        if cleanup_failed and original_error is None:
            raise RuntimeError("candidate Docker cleanup failed")


def promote(output: Path, target: Path) -> None:
    # Reserve the name without clobbering a directory or following a leaf symlink.
    # A same-filesystem rename makes the complete set visible in one operation.
    target.mkdir(mode=0o700)
    try:
        os.replace(output, target)
    except BaseException:
        with suppress(OSError):
            target.rmdir()
        raise


def build(args: argparse.Namespace) -> None:
    platform = getattr(args, "platform", None)
    image_only = getattr(args, "image_only", False)
    if platform is not None and platform not in NATIVE_MACHINES:
        raise ValueError("provide a supported native image platform")
    if image_only and platform is None:
        raise ValueError("image-only candidate builds require an explicit native platform")
    source = args.source.resolve()
    target = args.output.parent.resolve(strict=True) / args.output.name
    if (
        target.exists()
        or target.is_symlink()
        or target.is_relative_to(source)
        or target.is_relative_to(CHECKOUT)
    ):
        raise ValueError("choose a new output directory outside the source checkout")
    attempt = prove(source, args.sha, args.ci_run)
    expected_attempt = getattr(args, "ci_attempt", None)
    if expected_attempt is not None and expected_attempt != attempt:
        raise ValueError("the reviewed CI run attempt does not match the required build attempt")
    verifier_sha, verifier_code = committed_verifier()
    with tempfile.TemporaryDirectory(prefix=".plotroom-release-", dir=target.parent) as temporary:
        work = Path(temporary)
        reviewed = work / "source"
        output = work / "candidate"
        output.mkdir(mode=0o700)
        verifier = work / "verifier.py"
        archive(source, args.sha, reviewed)
        check_version(reviewed, args.version)
        files = set()
        if not image_only:
            verifier.write_text(verifier_code)
            python_artifacts(reviewed, work, output, args.version, verifier)
            files.update((artifact(output, "*.whl"), artifact(output, "*.tar.gz")))
        image = image_artifact(
            reviewed,
            output,
            args.sha,
            args.version,
            preserve_reference=getattr(args, "preserve_image_reference", False),
            platform=platform,
        )
        files.add(artifact(output, image["artifact"]))
        if set(output.iterdir()) != files:
            raise ValueError("candidate output contains unexpected files")
        artifacts = {}
        for file in sorted(files):
            with file.open("rb") as handle:
                artifacts[file.name] = hashlib.file_digest(handle, "sha256").hexdigest()
        manifest = {
            "artifacts": artifacts,
            "ci_run": int(args.ci_run),
            "ci_run_attempt": attempt,
            "image": image,
            "repository": REPO,
            "source_sha": args.sha,
            "version": args.version,
            "verifier_sha": verifier_sha,
        }
        provenance = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
        (output / "provenance.json").write_text(provenance)
        (output / "SHA256SUMS").write_text(
            "".join(f"{digest}  {name}\n" for name, digest in artifacts.items()),
        )
        if prove(source, args.sha, args.ci_run) != attempt:
            raise ValueError("the CI run attempt changed during the build")
        promote(output, target)
        print(provenance, end="")


def terminate(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


def main() -> None:
    signal.signal(signal.SIGTERM, terminate)
    if len(sys.argv) == 3 and sys.argv[1] == "_installed_smoke":
        installed_smoke(sys.argv[2])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=CHECKOUT)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--ci-run", required=True)
    parser.add_argument("--ci-attempt", type=int)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--platform", choices=NATIVE_MACHINES)
    parser.add_argument("--image-only", action="store_true")
    args = parser.parse_args()
    if not (
        re.fullmatch("[0-9a-f]{40}", args.sha)
        and re.fullmatch(r"[0-9]+", args.ci_run)
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+([a-z0-9.]+)?", args.version)
    ):
        parser.error("provide a full lowercase SHA, numeric CI run ID, and Python release version")
    try:
        build(args)
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Candidate check failed: {exc}\n")


if __name__ == "__main__":
    main()
