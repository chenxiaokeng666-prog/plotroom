"""Deterministic regression tests for the release candidate proof."""

from __future__ import annotations

import importlib.util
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
