"""Deterministic prerequisite and GitHub release receipt checks."""

from __future__ import annotations

import argparse
import hashlib
import importlib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

SHA = "a" * 40
OTHER = "b" * 40
TAG = "v0.1.0"
REPO = "mgd43b/plotroom"


@pytest.fixture
def release_gate(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy"))  # pyright: ignore[reportUnknownMemberType]
    return importlib.import_module("release_please_gate")


@pytest.fixture
def options() -> argparse.Namespace:
    return argparse.Namespace(
        command="finalize", sha=SHA, version="0.1.0", ci_run="42", tag=TAG, release_pr="7"
    )


@pytest.fixture
def merged_pull() -> dict[str, Any]:
    return {
        "number": 7,
        "merged": True,
        "merge_commit_sha": SHA,
        "head": {
            "ref": "release-please--branches--main--components--plotroom",
            "repo": {"full_name": REPO},
        },
        "base": {"ref": "main", "repo": {"full_name": REPO}},
        "labels": [{"name": "autorelease: pending"}],
    }


@pytest.fixture
def authorized(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": SHA,
        "GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/release.yml@refs/heads/main",
        "GITHUB_ACTOR": "mgd43b",
        "GITHUB_TRIGGERING_ACTOR": "mgd43b",
    }.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(
    ("tagged", "release", "outcome"),
    [
        (None, None, "missing"),
        (SHA, None, "tag-only"),
        (SHA, "stable", "released"),
        (None, "stable", "without its reviewed tag"),
        (OTHER, None, "different commit"),
        (SHA, "draft", "reviewed stable release"),
        (SHA, "prerelease", "reviewed stable release"),
        (SHA, "boolean-id", "reviewed stable release"),
        (SHA, "missing-body", "reviewed stable release"),
        (SHA, "duplicate", "multiple GitHub releases"),
    ],
)
def test_exact_tag_and_release_receipt(
    release_gate: ModuleType,
    options: argparse.Namespace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tagged: str | None,
    release: str | None,
    outcome: str,
) -> None:
    notes = "## Fixture\n\nExact UTF-8 notes — unchanged."

    def resource(name: str, _token: str) -> Any:
        if name == f"git/ref/tags/{TAG}":
            return (
                {"ref": f"refs/tags/{TAG}", "object": {"type": "commit", "sha": tagged}}
                if tagged
                else None
            )
        assert name == "releases?per_page=100&page=1"
        if not release:
            return []
        record = {
            "tag_name": TAG,
            "draft": release == "draft",
            "prerelease": release == "prerelease",
            "id": True if release == "boolean-id" else 9,
            "body": None if release == "missing-body" else notes,
        }
        return [record, record] if release == "duplicate" else [record]

    monkeypatch.setattr(release_gate, "optional_resource", resource)
    if outcome in {"missing", "tag-only", "released"}:
        assert release_gate.release_state(tmp_path, options, "fixture") == (
            outcome,
            9 if outcome == "released" else None,
            hashlib.sha256(notes.encode("utf-8")).hexdigest() if outcome == "released" else None,
        )
    else:
        with pytest.raises(ValueError, match=outcome):
            release_gate.release_state(tmp_path, options, "fixture")


@pytest.mark.parametrize(
    "mutation",
    [
        "none",
        "wrong-pr",
        "wrong-merge",
        "wrong-head",
        "wrong-base",
        "fork-head",
        "foreign-base",
        "not-merged",
        "unlabeled",
    ],
)
def test_exact_release_please_merge_is_required(
    release_gate: ModuleType,
    options: argparse.Namespace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    merged_pull: dict[str, Any],
    mutation: str,
) -> None:
    if mutation == "wrong-pr":
        merged_pull["number"] = 8
    elif mutation == "wrong-merge":
        merged_pull["merge_commit_sha"] = OTHER
    elif mutation == "wrong-head":
        merged_pull["head"]["ref"] = "regular-feature"
    elif mutation == "wrong-base":
        merged_pull["base"]["ref"] = "test"
    elif mutation == "fork-head":
        merged_pull["head"]["repo"]["full_name"] = "fork/plotroom"
    elif mutation == "foreign-base":
        merged_pull["base"]["repo"]["full_name"] = "other/plotroom"
    elif mutation == "not-merged":
        merged_pull["merged"] = False
    elif mutation == "unlabeled":
        merged_pull["labels"] = []

    def github(_source: Path, endpoint: str) -> dict[str, Any]:
        assert endpoint == "pulls/7"
        return merged_pull

    monkeypatch.setattr(release_gate.candidate, "github", github)
    if mutation in {"none", "unlabeled"}:
        assert release_gate.reviewed_merge(tmp_path, options) == (
            set() if mutation == "unlabeled" else {"autorelease: pending"}
        )
    else:
        with pytest.raises(ValueError, match="Release Please merge"):
            release_gate.reviewed_merge(tmp_path, options)


def test_draft_conflict_found_on_later_page(
    release_gate: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def resource(name: str, _token: str) -> list[dict[str, Any]]:
        if name.endswith("page=1"):
            return [{"tag_name": f"v9.0.{i}"} for i in range(100)]
        assert name.endswith("page=2")
        return [{"tag_name": TAG, "draft": True}]

    monkeypatch.setattr(release_gate, "optional_resource", resource)
    assert release_gate.exact_release(TAG, "fixture") == {"tag_name": TAG, "draft": True}


def test_unlabeled_merge_can_recover_verified_release_only(
    release_gate: ModuleType,
    options: argparse.Namespace,
    authorized: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "release-please-config.json").write_text(
        '{"separate-pull-requests":true,"packages":{".":{}}}'
    )

    def version(_source: Path, _version: str) -> None:
        pass

    def merge(_source: Path, _args: argparse.Namespace) -> set[str]:
        return set()

    published = False

    def state(
        _source: Path, _args: argparse.Namespace, _token: str
    ) -> tuple[str, int | None, str | None]:
        return ("released", 9, "b" * 64) if published else ("tag-only", None, None)

    def ci(_source: Path, _sha: str, _run: str) -> int:
        return 1

    monkeypatch.setattr(release_gate.candidate, "check_version", version)
    monkeypatch.setattr(release_gate.candidate, "prove", ci)
    monkeypatch.setattr(release_gate, "reviewed_merge", merge)
    monkeypatch.setattr(release_gate, "release_state", state)
    with pytest.raises(ValueError, match="pending reviewed"):
        release_gate.gate(options, "fixture")
    published = True
    assert release_gate.gate(options, "fixture") == {
        "attempt": 1,
        "state": "released",
        "release_id": 9,
        "release_body_sha256": "b" * 64,
        "pending": False,
        "tagged": False,
    }


def test_proposal_accepts_seed_version_but_finalization_rejects_it(
    release_gate: ModuleType,
    options: argparse.Namespace,
    authorized: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "release-please-config.json").write_text(
        '{"separate-pull-requests":true,"packages":{".":{}}}'
    )

    def version(_source: Path, number: str) -> None:
        assert number == "0.0.0"

    def ci(_source: Path, sha: str, run: str) -> int:
        assert (sha, run) == (SHA, "42")
        return 1

    monkeypatch.setattr(release_gate.candidate, "check_version", version)
    monkeypatch.setattr(release_gate.candidate, "prove", ci)
    options.version, options.tag, options.command = "0.0.0", "v0.0.0", "propose"
    assert release_gate.gate(options, "fixture") == {"attempt": 1}
    options.command = "finalize"
    with pytest.raises(ValueError, match="non-seed"):
        release_gate.gate(options, "fixture")


def test_finalized_ci_attempt_must_match_before_artifact_build(
    release_gate: ModuleType,
    options: argparse.Namespace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import sys

    def approve(_source: Path, _args: argparse.Namespace, _env: object) -> int:
        return 2

    def unexpected(_args: argparse.Namespace) -> None:
        pytest.fail("build dispatched with a different CI attempt")

    def ignore_signal(_signum: int, _handler: object) -> None:
        pass

    monkeypatch.setattr(release_gate.publish, "approved", approve)
    monkeypatch.setattr(release_gate.candidate, "build", unexpected)
    monkeypatch.setattr(release_gate.publish.signal, "signal", ignore_signal)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "release_publish.py",
            "build",
            "--sha",
            SHA,
            "--version",
            options.version,
            "--tag",
            TAG,
            "--ci-run",
            "42",
            "--ci-attempt",
            "1",
            "--bundle",
            str(tmp_path / "bundle"),
        ],
    )
    with pytest.raises(SystemExit, match="1"):
        release_gate.publish.main()
    assert not (tmp_path / "bundle").exists()


def test_separate_modes_and_receipt_handoff() -> None:
    workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release.yml"
    data = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
    assert set(data["on"]) == {"workflow_dispatch"}
    assert all(
        data["on"]["workflow_dispatch"]["inputs"][key]["default"] == "false"
        for key in ("candidate", "publish", "propose_release", "finalize_release")
    )
    jobs = data["jobs"]
    assert data["permissions"] == {"contents": "read", "pull-requests": "read"}
    preview = [step.get("run", "") for step in jobs["preview"]["steps"]]
    assert any(
        "cp deploy/release-please/package*.json" in script and "npm ci --ignore-scripts" in script
        for script in preview
    )
    assert sum("release-pr --dry-run" in script for script in preview) == 1
    for name in ("preview", "candidate"):
        assert "!inputs.propose_release" in jobs[name]["if"]
        assert "!inputs.finalize_release" in jobs[name]["if"]
    assert (
        jobs["propose_release"]["steps"][-1]["run"] == "node deploy/release_please_ops.cjs propose"
    )
    assert jobs["reject_release_dispatch"]["permissions"] == {}
    for name in ("propose_release", "finalize_release"):
        assert "github.repository == 'mgd43b/plotroom'" in jobs[name]["if"]
        assert "github.ref == 'refs/heads/main'" in jobs[name]["if"]
        assert "github.triggering_actor == github.repository_owner" in jobs[name]["if"]
        assert "inputs.reviewed_sha == github.sha" in jobs[name]["if"]
    assert jobs["finalize_release"]["permissions"] == {
        "actions": "read",
        "contents": "write",
        "pull-requests": "read",
        "issues": "write",
    }
    assert "inputs.reviewed_sha == github.sha" in data["concurrency"]["group"]
    for name, prerequisites in (
        ("publish_ghcr", ("publish_candidate", "publish_arm64")),
        ("publish_pypi", ("publish_candidate", "publish_ghcr")),
    ):
        condition = jobs[name]["if"]
        assert "!cancelled()" in condition
        assert "finalize_release" not in condition
        for prerequisite in prerequisites:
            assert f"needs.{prerequisite}.result == 'success'" in condition
    assert jobs["publish_candidate"]["needs"] == "finalize_release"
    assert "needs.finalize_release.result == 'skipped'" in jobs["publish_candidate"]["if"]
    assert "needs.finalize_release.result == 'success'" in jobs["publish_candidate"]["if"]
    assert "release_verified" in jobs["publish_candidate"]["steps"][1]["if"]
    assert (
        jobs["publish_pypi"]["env"]["RELEASE_TAG"]
        == "${{ needs.publish_candidate.outputs.tag_name }}"
    )


def test_native_candidate_and_promotion_jobs_pin_both_architectures() -> None:
    workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release.yml"
    jobs = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)["jobs"]
    read_only = {"actions": "read", "contents": "read"}
    for name, runner in (
        ("candidate", "ubuntu-24.04"),
        ("candidate_arm64", "ubuntu-24.04-arm"),
        ("publish_candidate", "ubuntu-24.04"),
        ("publish_arm64", "ubuntu-24.04-arm"),
    ):
        job = jobs[name]
        assert job["runs-on"] == runner
        assert job["permissions"] == read_only
        if name.startswith("candidate"):
            assert not any("upload-artifact@" in step.get("uses", "") for step in job["steps"])
    arm = jobs["candidate_arm64"]
    assert arm["needs"] == "candidate"
    assert arm["steps"][-1]["env"]["CI_ATTEMPT"] == "${{ needs.candidate.outputs.ci_attempt }}"
    assert (
        '--ci-attempt "$CI_ATTEMPT" --platform linux/arm64 --image-only' in arm["steps"][-1]["run"]
    )
    assert jobs["publish_arm64"]["steps"][:2] == jobs["publish_candidate"]["steps"][:2]
    promotion = jobs["publish_ghcr"]
    assert promotion["runs-on"] == "ubuntu-24.04"
    assert promotion["needs"] == ["publish_candidate", "publish_arm64"]
    handoff = promotion["steps"][0]
    assert handoff["run"] == "exit 1"
    for field in ("ci_attempt", "sha", "version", "tag_name"):
        assert (
            f"needs.publish_candidate.outputs.{field} != needs.publish_arm64.outputs.{field}"
            in handoff["if"]
        )
    assert '--arm-provenance-sha "$ARM_PROVENANCE_SHA"' in promotion["steps"][-1]["run"]
    assert "io.containerd.snapshotter" in promotion["steps"][1]["run"]
    assert promotion["steps"][1] == jobs["candidate"]["steps"][1]
