"""Deterministic regression tests for the release candidate proof."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


@pytest.fixture
def candidate() -> ModuleType:
    script = Path(__file__).resolve().parents[1] / "deploy" / "release_candidate.py"
    spec = importlib.util.spec_from_file_location("release_candidate", script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_archive_ignores_checkout_edits_replace_refs_and_local_attributes(
    tmp_path: Path, candidate: ModuleType
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    environment = {
        **candidate.BUILD_ENV,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }

    def git(*args: str) -> str:
        return subprocess.check_output(
            ("git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org", *args),
            cwd=repo,
            env=environment,
            text=True,
        ).strip()

    git("init", "-q", "--template=")
    (repo / ".git" / "info").mkdir(exist_ok=True)
    (repo / "input.txt").write_text("reviewed")
    git("add", "input.txt")
    git("commit", "-qm", "Reviewed")
    reviewed = git("rev-parse", "HEAD")
    (repo / "input.txt").write_text("replacement")
    git("commit", "-qam", "Replacement")
    git("replace", reviewed, git("rev-parse", "HEAD"))
    (repo / ".git" / "info" / "attributes").write_text("input.txt export-ignore\n")
    (repo / "input.txt").write_text("working tree")
    (repo / "untracked.txt").write_text("local")

    output = tmp_path / "archived"
    candidate.archive(repo, reviewed, output)
    assert (output / "input.txt").read_text() == "reviewed"
    assert not (output / "untracked.txt").exists()


@pytest.mark.parametrize(
    ("expected_error", "arm64"),
    [
        (None, "success"),
        ("lacks successful jobs: image", "success"),
        ("lacks successful jobs: image-arm64", "skipped"),
        ("lacks successful jobs: image-arm64", None),
        ("no longer the current main tip", "success"),
        ("attempt changed during proof", "success"),
    ],
)
def test_proof_checks_exact_attempt_jobs_and_reads_main_last(
    candidate: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    expected_error: str | None,
    arm64: str | None,
) -> None:
    sha = "a" * 40
    calls: list[str] = []
    jobs_resource = "actions/runs/23/attempts/2/jobs?per_page=100"

    def github(_source: Path, resource: str) -> dict[str, Any]:
        calls.append(resource)
        if resource == "actions/workflows/ci.yml":
            return {"id": 7}
        if resource == "actions/runs/23":
            if expected_error == "attempt changed during proof" and calls.count(resource) == 2:
                return {"run_attempt": 3, "status": "in_progress", "conclusion": None}
            return {
                "workflow_id": 7,
                "path": ".github/workflows/ci.yml",
                "head_sha": sha,
                "head_branch": "main",
                "head_repository": {"full_name": "mgd43b/plotroom"},
                "event": "push",
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 2,
            }
        if resource == jobs_resource:
            return {
                "jobs": [
                    {
                        "name": name,
                        "conclusion": "skipped"
                        if expected_error == "lacks successful jobs: image" and name == "image"
                        else "success",
                    }
                    for name in ("check (python 3.14)", "check (python 3.15)", "image", "helm")
                ]
                + ([{"name": "image-arm64", "conclusion": arm64}] if arm64 is not None else [])
            }
        assert resource == "git/ref/heads/main"
        return {
            "object": {
                "sha": "b" * 40 if expected_error == "no longer the current main tip" else sha
            }
        }

    def revision(*_command: str, **_options: Any) -> str:
        return sha + "\n"

    monkeypatch.setattr(candidate, "run", revision)
    monkeypatch.setattr(candidate, "github", github)
    if expected_error is None:
        assert candidate.prove(tmp_path, sha, "23") == 2
    else:
        with pytest.raises(ValueError, match=rf"{re.escape(expected_error)}\Z"):
            candidate.prove(tmp_path, sha, "23")
    assert calls[2] == jobs_resource
    if expected_error in (None, "no longer the current main tip"):
        assert calls[-1] == "git/ref/heads/main"


def test_promotion_never_nests_into_an_existing_destination(
    tmp_path: Path, candidate: ModuleType
) -> None:
    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "proof").write_text("candidate")
    target = tmp_path / "target"
    target.mkdir()
    with pytest.raises(FileExistsError):
        candidate.promote(staged, target)
    assert not list(target.iterdir())
    target.rmdir()
    candidate.promote(staged, target)
    assert (target / "proof").read_text() == "candidate"
    assert not staged.exists()


def test_failed_promotion_leaves_no_destination(
    tmp_path: Path, candidate: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged = tmp_path / "staged"
    staged.mkdir()
    target = tmp_path / "target"

    def interrupted(_source: Path, _target: Path) -> None:
        raise OSError("rename failed")

    with monkeypatch.context() as patch:
        patch.setattr(candidate.os, "replace", interrupted)
        with pytest.raises(OSError, match="rename failed"):
            candidate.promote(staged, target)
    assert not target.exists()
    assert staged.is_dir()


def test_artifact_lookup_rejects_symlinks(tmp_path: Path, candidate: ModuleType) -> None:
    (tmp_path / "input").write_text("not an artifact")
    (tmp_path / "plotroom.whl").symlink_to("input")
    with pytest.raises(ValueError, match="one regular artifact"):
        candidate.artifact(tmp_path, "*.whl")


def test_container_cleanup_timeout_still_attempts_image_removal(
    tmp_path: Path, candidate: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[tuple[str, ...]] = []

    def docker(*command: str, **_options: Any) -> str:
        commands.append(command)
        operation = command[:3]
        if operation == ("docker", "image", "inspect"):
            return (
                '[{"Id":"sha256:test","Os":"linux","Architecture":"arm64","Config":{"Labels":'
                '{"org.opencontainers.image.source":"https://github.com/mgd43b/plotroom",'
                '"org.opencontainers.image.revision":"test-sha",'
                '"org.opencontainers.image.version":"0.0.0"}}}]'
            )
        if operation == ("docker", "container", "rm"):
            raise subprocess.TimeoutExpired(command, 15)
        return ""

    monkeypatch.setattr(candidate, "run", docker)
    with pytest.raises(RuntimeError, match="Docker cleanup failed"):
        candidate.image_artifact(tmp_path, tmp_path, "test-sha", "0.0.0")
    assert commands[-1][:3] == ("docker", "image", "rm")


@pytest.mark.parametrize(
    ("platform", "kernel", "daemon", "stored", "runtime", "failure"),
    [
        ("linux/amd64", "x86_64", "amd64", "amd64", "x86_64", None),
        ("linux/arm64", "aarch64", "aarch64", "arm64", "aarch64", None),
        ("linux/arm64", "x86_64", "arm64", "arm64", "aarch64", "runner is not native"),
        ("linux/arm64", "aarch64", "x86_64", "arm64", "aarch64", "Docker daemon is not native"),
        ("linux/arm64", "aarch64", "arm64", "amd64", "aarch64", "candidate image platform differs"),
        (
            "linux/arm64",
            "aarch64",
            "arm64",
            "arm64",
            "x86_64",
            "candidate container did not report",
        ),
    ],
)
def test_native_image_requires_matching_builder_and_runtime(
    candidate: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: str,
    kernel: str,
    daemon: str,
    stored: str,
    runtime: str,
    failure: str | None,
) -> None:
    commands: list[tuple[str, ...]] = []
    labels = {
        "org.opencontainers.image.source": "https://github.com/mgd43b/plotroom",
        "org.opencontainers.image.revision": "reviewed-sha",
        "org.opencontainers.image.version": "0.1.1",
    }

    def uname() -> os.uname_result:
        return os.uname_result(("Linux", "fixture", "release", "version", kernel))

    def docker(*command: str, **_options: Any) -> str:
        commands.append(command)
        if command[:2] == ("docker", "info"):
            return f"linux/{daemon}\n"
        if command[:3] == ("docker", "image", "inspect"):
            return json.dumps(
                [
                    {
                        "Id": "sha256:test",
                        "Os": "linux",
                        "Architecture": stored,
                        "Config": {"Labels": labels},
                    }
                ]
            )
        if command[-2:] == ("uname", "-m"):
            return f"{runtime}\n"
        return ""

    monkeypatch.setattr(candidate.os, "uname", uname)
    monkeypatch.setattr(candidate, "run", docker)
    kwargs = {"platform": platform, "preserve_reference": True}
    if failure is not None:
        with pytest.raises(ValueError, match=failure):
            candidate.image_artifact(tmp_path, tmp_path, "reviewed-sha", "0.1.1", **kwargs)
        assert not any(command[1:3] == ("image", "save") for command in commands)
        if failure in {"runner is not native", "Docker daemon is not native"}:
            assert not any(command[1] == "build" for command in commands)
        return

    proof = candidate.image_artifact(tmp_path, tmp_path, "reviewed-sha", "0.1.1", **kwargs)
    assert proof["platform"] == platform
    assert proof["artifact"] == "plotroom-0.1.1-image.tar"
    assert proof["id"] == "sha256:test"
    assert proof["reference"].startswith("plotroom:release-candidate-")
    assert commands[0] == ("docker", "info", "--format", "{{.OSType}}/{{.Architecture}}")
    assert any(command[1:4] == ("build", "--platform", platform) for command in commands)
    assert any(command[1:4] == ("run", "--platform", platform) for command in commands)
    assert any(command[1:5] == ("image", "save", "--platform", platform) for command in commands)
    assert any(command[-2:] == ("uname", "-m") for command in commands)


@pytest.mark.parametrize(
    ("options", "attempts", "expected_error"),
    [
        ({}, [2, 2], None),
        ({"platform": "linux/amd64", "ci_attempt": 2}, [2, 2], None),
        ({"platform": "linux/arm64", "image_only": True, "ci_attempt": 2}, [2, 2], None),
        (
            {"platform": "linux/arm64", "image_only": True, "ci_attempt": 2},
            [2, 3],
            "changed during the build",
        ),
        (
            {"platform": "linux/arm64", "image_only": True, "ci_attempt": 2},
            [3],
            "does not match the required build attempt",
        ),
        ({"image_only": True}, [], "require an explicit native platform"),
    ],
)
def test_candidate_bundle_binds_native_artifacts_to_exact_ci_attempt(
    candidate: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    options: dict[str, Any],
    attempts: list[int],
    expected_error: str | None,
) -> None:
    source = tmp_path / "checkout"
    source.mkdir()
    output = tmp_path / "bundle"
    version = "0.1.1"
    sha = "a" * 40
    pending_attempts = iter(attempts)
    builds: list[str] = []

    def prove(checkout: Path, reviewed_sha: str, run_id: str) -> int:
        assert (checkout, reviewed_sha, run_id) == (source, sha, "23")
        return next(pending_attempts)

    def committed() -> tuple[str, str]:
        return sha, "reviewed verifier"

    def archive(checkout: Path, reviewed_sha: str, destination: Path) -> None:
        assert (checkout, reviewed_sha) == (source, sha)
        destination.mkdir()

    def check_version(_reviewed: Path, reviewed_version: str) -> None:
        assert reviewed_version == version

    def distributions(
        _reviewed: Path, _work: Path, target: Path, reviewed_version: str, verifier: Path
    ) -> None:
        assert (reviewed_version, verifier.read_text()) == (version, "reviewed verifier")
        builds.append("distributions")
        for name in (f"plotroom-{version}-py3-none-any.whl", f"plotroom-{version}.tar.gz"):
            (target / name).write_text(name)

    def image(
        _reviewed: Path,
        target: Path,
        reviewed_sha: str,
        reviewed_version: str,
        *,
        platform: str | None,
        preserve_reference: bool,
    ) -> dict[str, str]:
        assert (reviewed_sha, reviewed_version, platform) == (sha, version, options.get("platform"))
        assert preserve_reference
        builds.append("image")
        name = f"plotroom-{version}-image.tar"
        (target / name).write_text(name)
        return {
            "artifact": name,
            "platform": platform or "linux/amd64",
            "id": "sha256:test",
            "reference": "plotroom:release-candidate-fixture",
        }

    for name, helper in {
        "prove": prove,
        "committed_verifier": committed,
        "archive": archive,
        "check_version": check_version,
        "python_artifacts": distributions,
        "image_artifact": image,
    }.items():
        monkeypatch.setattr(candidate, name, helper)
    args = argparse.Namespace(
        source=source,
        output=output,
        sha=sha,
        version=version,
        ci_run="23",
        preserve_image_reference=True,
        **options,
    )
    if expected_error is not None:
        with pytest.raises(ValueError, match=expected_error):
            candidate.build(args)
        assert not output.exists()
        assert builds == (["image"] if len(attempts) == 2 else [])
        return

    candidate.build(args)
    names = {f"plotroom-{version}-image.tar"}
    if not options.get("image_only"):
        names.update((f"plotroom-{version}-py3-none-any.whl", f"plotroom-{version}.tar.gz"))
    assert {file.name for file in output.iterdir()} == names | {"provenance.json", "SHA256SUMS"}
    proof = json.loads((output / "provenance.json").read_text())
    assert proof["ci_run"] == 23
    assert proof["ci_run_attempt"] == 2
    assert proof["source_sha"] == proof["verifier_sha"] == sha
    assert proof["repository"] == "mgd43b/plotroom"
    assert proof["version"] == version
    assert proof["image"]["platform"] == options.get("platform", "linux/amd64")
    assert proof["artifacts"] == {
        name: hashlib.sha256((output / name).read_bytes()).hexdigest() for name in sorted(names)
    }
    assert (output / "SHA256SUMS").read_text() == "".join(
        f"{digest}  {name}\n" for name, digest in proof["artifacts"].items()
    )
    assert builds == (["image"] if options.get("image_only") else ["distributions", "image"])
