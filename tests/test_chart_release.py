"""Prove chart promotion checks with fake Actions and registry boundaries."""

from __future__ import annotations

import argparse
import importlib
import io
import json
import re
import sys
from contextlib import nullcontext
from email.message import Message
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request

import pytest

SHA = "1" * 40
REMOTE = "sha256:" + "2" * 64


@pytest.fixture
def release(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy"))  # pyright: ignore[reportUnknownMemberType]
    return importlib.import_module("chart_release")


@pytest.fixture
def args() -> argparse.Namespace:
    return argparse.Namespace(
        mode="promote",
        sha=SHA,
        version="0.1.0",
        run="31",
        attempt="2",
        artifact="41",
        ci_run="51",
        checksum="3" * 64,
    )


@pytest.fixture
def dispatch(release: ModuleType) -> dict[str, str]:
    return {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REPOSITORY": release.candidate.REPO,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": f"{release.candidate.REPO}/{release.WORKFLOW}@refs/heads/main",
        "GITHUB_WORKFLOW_SHA": SHA,
        "GITHUB_SHA": SHA,
        "GITHUB_ACTOR": release.OWNER,
        "GITHUB_TRIGGERING_ACTOR": release.OWNER,
    }


def test_dispatch_allows_exact_owner_promotion(
    release: ModuleType, args: argparse.Namespace, dispatch: dict[str, str]
) -> None:
    release.context(args, dispatch)


@pytest.mark.parametrize(
    "field",
    [
        "GITHUB_EVENT_NAME",
        "GITHUB_REPOSITORY",
        "GITHUB_REF",
        "GITHUB_WORKFLOW_REF",
        "GITHUB_WORKFLOW_SHA",
        "GITHUB_SHA",
        "GITHUB_ACTOR",
        "GITHUB_TRIGGERING_ACTOR",
    ],
)
def test_dispatch_rejects_wrong_context(
    release: ModuleType, args: argparse.Namespace, dispatch: dict[str, str], field: str
) -> None:
    dispatch[field] = "wrong"
    with pytest.raises(ValueError, match="eligible main dispatch"):
        release.context(args, dispatch)


@pytest.mark.parametrize("value", ["", "01", "-1", "1/2", "1\n"])
def test_rejects_unsafe_numeric_input(release: ModuleType, value: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        release.numeric(value)


def test_ci_attempt_must_match_candidate(
    release: ModuleType, args: argparse.Namespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def prove(source: Path, sha: str, run: str) -> int:
        assert (source, sha, run) == (tmp_path, args.sha, args.ci_run)
        return 2

    monkeypatch.setattr(release.candidate, "prove", prove)
    with pytest.raises(ValueError, match="CI attempt changed"):
        release.verify_main(tmp_path, args, 1)


@pytest.mark.parametrize(
    ("scenario", "failure"),
    [
        ("historical", failure)
        for failure in (
            None,
            "path",
            "head_sha",
            "run_attempt",
            "conclusion",
            "job",
            "name",
            "historical-older-builder",
            "digest",
            "association",
        )
    ]
    + [
        ("multiarch", failure)
        for failure in (
            None,
            "missing-arm",
            "wrong-arm",
            "skipped-arm",
            "duplicate-arm",
            "stale-arm",
        )
    ]
    + [("verify-candidate", None), ("verify-candidate", "run_attempt")],
)
def test_proves_exact_candidate_artifact(
    release: ModuleType,
    args: argparse.Namespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    failure: str | None,
) -> None:
    run: dict[str, Any] = {
        "id": 31,
        "workflow_id": 1,
        "path": release.WORKFLOW,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": SHA,
        "head_repository": {"full_name": release.candidate.REPO, "id": 90},
        "run_attempt": 2,
        "status": "completed",
        "conclusion": "success",
    }
    artifact: dict[str, Any] = {
        "id": 41,
        "name": "plotroom-chart-31-2",
        "expired": False,
        "digest": REMOTE,
        "workflow_run": {
            "id": 31,
            "head_sha": SHA,
            "head_branch": "main",
            "head_repository_id": 90,
            "repository_id": 90,
        },
    }
    identity = {"run_id": 31, "run_attempt": 2, "head_sha": SHA}
    job = {
        "name": "Build chart candidate",
        "status": "completed",
        "conclusion": "success",
        **identity,
    }
    if failure in {"path", "head_sha", "run_attempt", "conclusion"}:
        run[failure] = "wrong"
    if failure in {"name", "digest"}:
        artifact[failure] = "wrong"
    if failure == "historical-older-builder":
        artifact["name"] = "plotroom-chart-31-1"
    if failure == "association":
        artifact["workflow_run"]["id"] = 99
    if failure == "job":
        job["conclusion"] = "skipped"
    target = release.HISTORICAL
    jobs: list[dict[str, Any]] = [job]
    if scenario != "historical":
        target = synthetic_target(release)
        if scenario == "verify-candidate":
            args.mode = "verify-candidate"
            run.update(status="in_progress", conclusion=None)
        else:
            native_job = {
                "name": "Verify chart candidate (arm64)",
                "status": "completed",
                "conclusion": "success",
                **identity,
            }
            if failure == "wrong-arm":
                native_job["name"] = "Verify chart candidate (amd64)"
            if failure == "stale-arm":
                native_job["head_sha"] = "0" * 40
            if failure == "skipped-arm":
                native_job["conclusion"] = "skipped"
            if failure != "missing-arm":
                jobs.append(native_job)
            if failure == "duplicate-arm":
                jobs.append(native_job)
    responses = {
        "actions/workflows/chart-release.yml": {"id": 1},
        "actions/runs/31": run,
        "actions/artifacts/41": artifact,
        "actions/runs/31/attempts/2/jobs?per_page=100": {
            "total_count": len(jobs),
            "jobs": jobs,
        },
    }

    def github(source: Path, resource: str) -> dict[str, Any]:
        assert source == tmp_path
        return responses[resource]

    monkeypatch.setattr(release.candidate, "github", github)
    if failure:
        with pytest.raises(ValueError, match="exact successful candidate"):
            release.artifact_proof(tmp_path, args, target)
    else:
        assert release.artifact_proof(tmp_path, args, target) == "2"


@pytest.mark.parametrize(
    ("mode", "failure"),
    [
        ("verify-candidate", None),
        ("promote", None),
        ("verify-candidate", "builder-in-current"),
        ("promote", "builder-in-intervening"),
        ("promote", "wrong-builder-attempt"),
        ("promote", "wrong-builder-source"),
        ("promote", "failed-builder"),
        ("promote", "duplicate-builder"),
        ("promote", "truncated-history"),
        ("promote", "future-artifact"),
        ("promote", "wrong-artifact-run"),
        ("promote", "stale-run"),
        ("promote", "advanced-mid-proof"),
        ("promote", "arm-only-in-previous-attempt"),
        ("promote", "beyond-attempt-limit"),
    ],
)
def test_rerun_proves_the_latest_builder_and_current_arm_verification(
    release: ModuleType,
    args: argparse.Namespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    failure: str | None,
) -> None:
    args.mode = mode
    args.attempt = "3" if failure != "beyond-attempt-limit" else "52"
    verifying = mode == "verify-candidate"
    run = {
        "id": 31,
        "workflow_id": 1,
        "path": release.WORKFLOW,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": SHA,
        "head_repository": {"full_name": release.candidate.REPO, "id": 90},
        "run_attempt": int(args.attempt) if failure != "stale-run" else 4,
        "status": "in_progress" if verifying else "completed",
        "conclusion": None if verifying else "success",
    }
    artifact = {
        "id": 41,
        "name": {
            "future-artifact": "plotroom-chart-31-4",
            "wrong-artifact-run": "plotroom-chart-99-1",
        }.get(failure or "", "plotroom-chart-31-1"),
        "expired": False,
        "digest": REMOTE,
        "workflow_run": {
            "id": 31,
            "head_sha": SHA,
            "head_branch": "main",
            "head_repository_id": 90,
            "repository_id": 90,
        },
    }

    def job(name: str, attempt: int, conclusion: str | None = "success") -> dict[str, Any]:
        return {
            "name": name,
            "run_id": 31,
            "run_attempt": attempt,
            "head_sha": SHA,
            "status": "completed" if conclusion else "in_progress",
            "conclusion": conclusion,
        }

    builder = job(release.BUILDER_JOB, 1)
    if failure == "wrong-builder-attempt":
        builder["run_attempt"] = 2
    if failure == "wrong-builder-source":
        builder["head_sha"] = "0" * 40
    if failure == "failed-builder":
        builder["conclusion"] = "failure"
    jobs = {
        1: [builder],
        2: [job(release.ARM_JOB, 2, "failure")],
        3: [job(release.ARM_JOB, 3, None if verifying else "success")],
    }
    if failure == "builder-in-current":
        jobs[3].append(job(release.BUILDER_JOB, 3))
    if failure == "builder-in-intervening":
        jobs[2].append(job(release.BUILDER_JOB, 2, "failure"))
    if failure == "duplicate-builder":
        jobs[1].append(job(release.BUILDER_JOB, 1, None))
    if failure == "arm-only-in-previous-attempt":
        jobs[2] = [job(release.ARM_JOB, 2)]
        jobs[3] = []
    calls: list[int] = []
    run_reads = 0

    def github(source: Path, resource: str) -> dict[str, Any]:
        nonlocal run_reads
        assert source == tmp_path
        assert failure != "beyond-attempt-limit"
        if resource == "actions/workflows/chart-release.yml":
            return {"id": 1}
        if resource == "actions/runs/31":
            run_reads += 1
            return (
                {**run, "run_attempt": 4}
                if failure == "advanced-mid-proof" and run_reads > 1
                else run
            )
        if resource == "actions/artifacts/41":
            return artifact
        match = re.fullmatch(r"actions/runs/31/attempts/(\d+)/jobs\?per_page=100", resource)
        assert match is not None
        attempt = int(match[1])
        calls.append(attempt)
        count = len(jobs[attempt]) + (failure == "truncated-history" and attempt == 2)
        return {"total_count": count, "jobs": jobs[attempt]}

    monkeypatch.setattr(release.candidate, "github", github)
    target = synthetic_target(release)
    if failure is not None:
        with pytest.raises(ValueError, match="exact successful candidate"):
            release.artifact_proof(tmp_path, args, target)
    else:
        assert release.artifact_proof(tmp_path, args, target) == "1"
        assert calls == [1, 2, 3]


def test_promotion_preflight_checks_metadata_without_bundle_or_registry(
    release: ModuleType, dispatch: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in dispatch.items():
        monkeypatch.setenv(name, value)
    bundle = tmp_path / "missing"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chart_release.py",
            "promote",
            "--preflight",
            "--sha",
            SHA,
            "--version",
            "0.1.0",
            "--ci-run",
            "51",
            "--run",
            "31",
            "--attempt",
            "2",
            "--artifact",
            "41",
            "--checksum",
            "3" * 64,
            "--bundle",
            str(bundle),
        ],
    )

    def ignore_signal(*_args: object) -> None:
        pass

    monkeypatch.setattr(release.signal, "signal", ignore_signal)
    validated: list[tuple[str, str, str, str]] = []

    def proof(_source: Path, args: argparse.Namespace, target: Any) -> None:
        assert target == release.HISTORICAL
        validated.append((args.sha, args.run, args.attempt, args.artifact))

    def unexpected(*_args: object) -> None:
        pytest.fail("metadata preflight entered the promotion path")

    def committed_target(_source: Path, sha: str) -> Any:
        assert sha == SHA
        return release.HISTORICAL

    monkeypatch.setattr(release, "committed_target", committed_target)
    monkeypatch.setattr(release, "artifact_proof", proof)
    monkeypatch.setattr(release, "verify_main", unexpected)
    monkeypatch.setattr(release, "image_proof", unexpected)
    monkeypatch.setattr(release, "Registry", unexpected)
    release.main()
    assert validated == [(SHA, "31", "2", "41")]
    assert not bundle.exists()


@pytest.mark.parametrize("failure", [None, "bytes", "sha256sums", "provenance", "extra"])
def test_candidate_bundle_binds_reviewed_bytes(
    release: ModuleType,
    args: argparse.Namespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str | None,
) -> None:
    package = tmp_path / release.HISTORICAL.package
    package.write_bytes(b"packaged chart")
    proof = release.record(args, 1, args.run, args.attempt, release.digest(package))
    release.write_bundle(package, proof)
    if failure == "bytes":
        package.write_bytes(b"changed chart")
    if failure == "sha256sums":
        (tmp_path / "SHA256SUMS").write_text("changed")
    if failure == "provenance":
        (tmp_path / "provenance.json").write_text(json.dumps({**proof, "candidate_attempt": "3"}))
    if failure == "extra":
        (tmp_path / "unexpected").touch()

    def verify_package(actual: Path, work: Path, target: Any) -> None:
        assert target == release.HISTORICAL
        assert (actual, work) == (package, tmp_path)

    monkeypatch.setattr(release, "verify_package", verify_package)
    if failure:
        with pytest.raises(ValueError, match="candidate"):
            release.bundle_proof(tmp_path, proof, tmp_path)
    else:
        assert release.bundle_proof(tmp_path, proof, tmp_path) == package


@pytest.mark.parametrize(
    ("status", "code", "absent"),
    [
        (404, "MANIFEST_UNKNOWN", True),
        (404, "NAME_UNKNOWN", True),
        (404, "DENIED", False),
        (401, "UNAUTHORIZED", False),
        (503, "UNKNOWN", False),
    ],
)
def test_registry_requires_explicit_absence(
    release: ModuleType, monkeypatch: pytest.MonkeyPatch, status: int, code: str, absent: bool
) -> None:
    registry = object.__new__(release.Registry)
    registry.repository = release.CHART_REPOSITORY
    registry.base = "https://ghcr.io"
    registry.headers = {"Authorization": "Bearer fixture"}

    def open_request(request: Request, *, timeout: int) -> None:
        assert timeout == 15
        assert request.get_header("Authorization") == "Bearer fixture"
        if request.full_url.endswith("/tags/list"):
            assert absent
            raise HTTPError(
                request.full_url,
                404,
                "fixture",
                Message(),
                io.BytesIO(b'{"errors":[{"code":"NAME_UNKNOWN"}]}'),
            )
        raise HTTPError(
            request.full_url,
            status,
            "fixture",
            Message(),
            io.BytesIO(json.dumps({"errors": [{"code": code}]}).encode()),
        )

    monkeypatch.setattr(release.HTTP, "open", open_request)
    if absent:
        assert registry.manifest("0.1.0", (release.OCI_MANIFEST,), allow_missing=True) is None
    else:
        with pytest.raises(ValueError, match="could not establish"):
            registry.manifest("0.1.0", (release.OCI_MANIFEST,), allow_missing=True)


@pytest.mark.parametrize("failure", [None, "layer", "size", "media", "config"])
def test_existing_manifest_must_match_package_and_helm_config(
    release: ModuleType, tmp_path: Path, failure: str | None
) -> None:
    package = tmp_path / release.HISTORICAL.package
    package.write_bytes(b"reviewed chart")
    checksum = release.digest(package)
    layer = {
        "digest": f"sha256:{checksum}",
        "mediaType": release.HELM_LAYER,
        "size": package.stat().st_size,
    }
    if failure == "layer":
        layer["digest"] = REMOTE
    if failure == "size":
        layer["size"] = package.stat().st_size + 1
    if failure == "media":
        layer["mediaType"] = "unknown"

    class Registry:
        def manifest(
            self, version: str, media: tuple[str, ...], *, allow_missing: bool
        ) -> tuple[str, dict[str, Any]]:
            assert (version, media, allow_missing) == ("0.1.0", release.CHART_LOOKUP_MEDIA, True)
            return REMOTE, {
                "mediaType": release.OCI_MANIFEST,
                "layers": [layer],
                "config": {"mediaType": release.HELM_CONFIG},
            }

        def config(self, descriptor: dict[str, str], media: tuple[str, ...]) -> dict[str, Any]:
            assert descriptor["mediaType"] == release.HELM_CONFIG
            assert media == (release.HELM_CONFIG,)
            return (
                {**release.HISTORICAL.metadata, "name": "other"}
                if failure == "config"
                else release.HISTORICAL.metadata
            )

    if failure:
        with pytest.raises(ValueError, match="existing registry chart"):
            release.chart_manifest(Registry(), package, checksum)
    else:
        assert release.chart_manifest(Registry(), package, checksum) == REMOTE


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("exists", ["lookup"]),
        ("first", ["lookup", "prepare", "lookup", "tip", "push", "lookup"]),
        ("race", ["lookup", "prepare", "lookup"]),
        ("unavailable", ["lookup"]),
        ("stale", ["lookup", "prepare"]),
        ("tip-advanced", ["lookup", "prepare", "lookup", "tip"]),
        ("wrong-receipt", ["lookup", "prepare", "lookup", "tip", "push", "lookup"]),
    ],
)
def test_promotion_pushes_once_only_after_reproof(
    release: ModuleType,
    scenario: str,
    expected: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    current_sha = SHA

    def github(source: Path, resource: str) -> dict[str, Any]:
        assert (source, resource) == (tmp_path, "git/ref/heads/main")
        return {"object": {"sha": current_sha}}

    monkeypatch.setattr(release.candidate, "github", github)

    def lookup() -> str | None:
        nonlocal current_sha
        events.append("lookup")
        if scenario == "tip-advanced" and events.count("lookup") == 2:
            current_sha = "c" * 40
        if scenario == "unavailable":
            raise ValueError("unavailable")
        if scenario == "exists" or (scenario == "race" and "prepare" in events) or "push" in events:
            return REMOTE
        return None

    def prepare() -> None:
        events.append("prepare")
        if scenario == "stale":
            raise ValueError("stale main")

    def verify_tip() -> None:
        events.append("tip")
        release.verify_main_tip(tmp_path, SHA)

    def push() -> str:
        events.append("push")
        return "sha256:" + "5" * 64 if scenario == "wrong-receipt" else REMOTE

    if scenario in {"unavailable", "stale", "tip-advanced", "wrong-receipt"}:
        with pytest.raises(
            ValueError, match=r"unavailable|stale main|current main tip|Helm push receipt"
        ):
            release.promote(lookup, prepare, verify_tip, push)
    else:
        assert release.promote(lookup, prepare, verify_tip, push) == REMOTE
    assert events == expected


@pytest.mark.parametrize("wrong", [None, "manifest", "revision", "architecture"])
def test_image_is_bound_to_published_digest_and_runtime_identity(
    release: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: str | None
) -> None:
    calls: list[str] = []

    class Registry:
        def __init__(self, repository: str) -> None:
            assert repository == release.candidate.REPO
            calls.append("anonymous")

        def manifest(self, version: str, media: tuple[str, ...]) -> tuple[str, dict[str, Any]]:
            assert version == release.HISTORICAL.version
            assert media == release.IMAGE_MEDIA
            return REMOTE if wrong == "manifest" else release.HISTORICAL.image_digest, {
                "config": {}
            }

        def config(self, descriptor: dict[str, Any], media: tuple[str, ...]) -> dict[str, Any]:
            assert descriptor == {}
            assert "application/vnd.oci.image.config.v1+json" in media
            return {
                "os": "linux",
                "architecture": "arm64" if wrong == "architecture" else "amd64",
                "config": {
                    "Labels": {
                        "org.opencontainers.image.source": f"https://github.com/{release.candidate.REPO}",
                        "org.opencontainers.image.revision": SHA
                        if wrong == "revision"
                        else release.HISTORICAL.image_revision,
                        "org.opencontainers.image.version": release.HISTORICAL.version,
                    }
                },
            }

    def tag_proof(source: Path, target: Any) -> None:
        assert target == release.HISTORICAL
        assert source == tmp_path
        calls.append("tag")

    monkeypatch.setattr(release, "tag_proof", tag_proof)
    monkeypatch.setattr(release, "Registry", Registry)
    if wrong:
        with pytest.raises(ValueError, match=r"pinned manifest|platform or identity"):
            release.image_proof(tmp_path)
    else:
        release.image_proof(tmp_path)
    assert calls == ["tag", "anonymous"]


@pytest.mark.parametrize("authorized_redirect", [True, False])
def test_ghcr_config_redirect_keeps_the_bearer_on_ghcr(
    release: ModuleType, monkeypatch: pytest.MonkeyPatch, authorized_redirect: bool
) -> None:
    registry = object.__new__(release.Registry)
    registry.repository = release.candidate.REPO
    registry.base = "https://ghcr.io"
    registry.headers = {"Authorization": "Bearer fixture"}
    config = b'{"fixture":true}'
    url = (
        "https://pkg-containers.githubusercontent.com/fixture"
        if authorized_redirect
        else "https://example.com/fixture"
    )
    requests: list[Request] = []

    def open_request(request: Request, *, timeout: int) -> io.BytesIO:
        assert timeout == 15
        requests.append(request)
        if len(requests) == 1:
            headers = Message()
            headers["Location"] = url
            raise HTTPError(request.full_url, 307, "fixture", headers, None)
        return io.BytesIO(config)

    monkeypatch.setattr(release.HTTP, "open", open_request)
    descriptor = {
        "mediaType": release.HELM_CONFIG,
        "digest": release.hash_bytes(config),
        "size": len(config),
    }
    if authorized_redirect:
        assert registry.config(descriptor, (release.HELM_CONFIG,)) == {"fixture": True}
        assert len(requests) == 2
        assert requests[1].full_url == url
        assert not requests[1].has_header("Authorization")
    else:
        with pytest.raises(ValueError, match="redirected unexpectedly"):
            registry.config(descriptor, (release.HELM_CONFIG,))
        assert len(requests) == 1
    assert requests[0].get_header("Authorization") == "Bearer fixture"


@pytest.mark.parametrize(
    ("registry_result", "error"),
    [
        ("index", "existing registry chart differs"),
        ("listed", "lists the chart version"),
        ("partial", "complete tag list"),
        ("unavailable", "could not establish the registry tag list"),
    ],
)
def test_ambiguous_or_conflicting_registry_tag_never_pushes(
    release: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    registry_result: str,
    error: str,
) -> None:
    registry = object.__new__(release.Registry)
    registry.repository = release.CHART_REPOSITORY
    registry.base = "https://ghcr.io"
    registry.headers = {"Authorization": "Bearer fixture"}
    package = tmp_path / release.HISTORICAL.package
    package.write_bytes(b"reviewed chart")
    checksum = release.digest(package)
    calls: list[str] = []

    class Response(io.BytesIO):
        def __init__(self, data: bytes, content_type: str) -> None:
            super().__init__(data)
            self.status = 200
            self.headers = Message()
            self.headers["Content-Type"] = content_type

    def open_request(request: Request, *, timeout: int) -> Response:
        assert timeout == 15
        assert request.get_header("Authorization") == "Bearer fixture"
        if request.full_url.endswith("/manifests/0.1.0"):
            calls.append("manifest")
            index = "application/vnd.oci.image.index.v1+json"
            assert index in request.get_header("Accept", "")
            if registry_result == "index":
                raw = json.dumps({"schemaVersion": 2, "manifests": []}).encode()
                response = Response(raw, index)
                response.headers["Docker-Content-Digest"] = release.hash_bytes(raw)
                return response
            raise HTTPError(
                request.full_url,
                404,
                "fixture",
                Message(),
                io.BytesIO(b'{"errors":[{"code":"MANIFEST_UNKNOWN"}]}'),
            )

        assert request.full_url.endswith("/tags/list")
        calls.append("tags")
        if registry_result == "unavailable":
            raise HTTPError(request.full_url, 503, "fixture", Message(), None)
        tags = [release.HISTORICAL.version] if registry_result == "listed" else []
        response = Response(
            json.dumps({"name": registry.repository, "tags": tags}).encode(),
            "application/json",
        )
        if registry_result == "partial":
            response.headers["Link"] = '</v2/registry/tags/list?n=1>; rel="next"'
        return response

    def unexpected() -> str:
        pytest.fail("promotion continued after a conflicting or inconclusive registry response")

    monkeypatch.setattr(release.HTTP, "open", open_request)
    with pytest.raises(ValueError, match=error):
        release.promote(
            lambda: release.chart_manifest(registry, package, checksum),
            unexpected,
            unexpected,
            unexpected,
        )
    assert calls == (["manifest"] if registry_result == "index" else ["manifest", "tags"])


@pytest.mark.usefixtures("release")
@pytest.mark.parametrize("scenario", ["reset-then-ready", "never-ready", "unexpected-error"])
def test_loopback_registry_startup_retry(monkeypatch: pytest.MonkeyPatch, scenario: str) -> None:
    smoke = importlib.import_module("chart_oci_smoke")
    requests = 0
    waits: list[float] = []

    def probe(url: str, *, timeout: float) -> nullcontext[SimpleNamespace]:
        nonlocal requests
        assert (url, timeout) == ("http://127.0.0.1:5000/v2/", 1)
        requests += 1
        if scenario == "unexpected-error":
            raise PermissionError("fixture denial")
        if requests == 1 or scenario == "never-ready":
            raise ConnectionResetError("registry is starting")
        return nullcontext(SimpleNamespace(status=200))

    monkeypatch.setattr(smoke.HTTP, "open", probe)
    monkeypatch.setattr(smoke.time, "sleep", waits.append)
    if scenario == "reset-then-ready":
        smoke.wait_for_registry(5000)
        assert requests == 2
        assert waits == [0.2]
    elif scenario == "never-ready":
        with pytest.raises(ValueError, match="local registry never became ready"):
            smoke.wait_for_registry(5000)
        assert requests == 50
        assert waits == [0.2] * 50
    else:
        with pytest.raises(PermissionError, match="fixture denial"):
            smoke.wait_for_registry(5000)
        assert requests == 1
        assert not waits


def synthetic_target(release: ModuleType) -> Any:
    return release.parse_target(
        json.dumps(
            {
                "version": "9.8.7",
                "image_revision": SHA,
                "image_digest": REMOTE,
                "platforms": ["linux/arm64", "linux/amd64"],
            }
        )
    )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"image_revision": SHA}, "historical image release"),
        ({"image_digest": REMOTE}, "historical image release"),
        ({"platforms": ["linux/arm64"]}, "platform set"),
        ({"version": "9.8.7"}, "platform set"),
        ({"version": "9.8.7-rc.1"}, "target values"),
        ({"unexpected": True}, "target fields"),
    ],
)
def test_release_target_is_strict(release: ModuleType, change: dict[str, Any], reason: str) -> None:
    data = """{
        "version": "0.1.0",
        "image_revision": "c5033a8d84662954237b68d0394eef45e235dee4",
        "image_digest": "sha256:04b98397d15586fa37e7f77d5b15f35ad937282ec4cdb9fa090c4e3aa86540f3",
        "platforms": ["linux/amd64"]
    }"""
    assert release.parse_target(data) == release.HISTORICAL
    with pytest.raises(ValueError, match=reason):
        release.parse_target(json.dumps(json.loads(data) | change))
    with pytest.raises(ValueError, match="duplicate"):
        release.parse_target(data.replace('"version":', '"version": "0.0.0", "version":', 1))


def test_committed_release_target_is_valid(release: ModuleType) -> None:
    data = (Path(__file__).resolve().parents[1] / "deploy/chart_release_target.json").read_text()
    release.parse_target(data)


@pytest.mark.parametrize("multiarch", [False, True])
def test_package_chart_uses_reviewed_versions_for_multiarch_only(
    release: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multiarch: bool
) -> None:
    target = synthetic_target(release) if multiarch else release.HISTORICAL
    bundle = tmp_path / "bundle"
    chart = tmp_path / "source/deploy/helm"
    package = bundle / f"plotroom-{target.version}.tgz"
    commands: list[tuple[str, ...]] = []

    def archive(source: Path, sha: str, archived: Path) -> None:
        assert (source, sha, archived) == (tmp_path, SHA, tmp_path / "source")
        chart.mkdir(parents=True)
        (chart / "values.yaml").write_text("image: {}\n")
        (chart / "Chart.yaml").write_text('version: 0.1.0\nappVersion: "0.1.0"\n')

    def helm(work: Path, *command: str) -> str:
        assert work == tmp_path
        commands.append(command)
        return ""

    def verify_package(actual: Path, work: Path, actual_target: Any) -> None:
        assert (actual, work, actual_target) == (package, tmp_path, target)
        assert (chart / "Chart.yaml").read_text() == 'version: 0.1.0\nappVersion: "0.1.0"\n'

    monkeypatch.setattr(release.candidate, "archive", archive)
    monkeypatch.setattr(release, "helm", helm)
    monkeypatch.setattr(release, "verify_package", verify_package)

    assert release.package_chart(tmp_path, SHA, bundle, tmp_path, target) == package
    version_args = ("--version", "9.8.7", "--app-version", "9.8.7") if multiarch else ()
    assert commands == [
        ("lint", str(chart), "--strict"),
        ("package", str(chart), "--destination", str(bundle), *version_args),
    ]


@pytest.mark.parametrize(
    "scenario",
    [
        "variant-absent",
        "variant-v8",
        "variant-null",
        "variant-foreign",
        "single-image",
        "dropped-child",
        "attestation",
        "duplicate-platform",
        "duplicate-digest",
        "foreign",
        "wrong-manifest-media",
        "wrong-manifest-size",
        "wrong-manifest-digest",
        "artifact-child",
        "missing-layer-digest",
        "invalid-layer-digest",
        "missing-layer-size",
        "zero-layer-size",
        "boolean-layer-size",
        "wrong-layer-media",
        "wrong-config-size",
        "wrong-config-digest",
        "wrong-config-platform",
        "wrong-config-label",
    ],
)
def test_public_index_binds_both_native_images(
    release: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    target = synthetic_target(release)
    contents: dict[str, tuple[str, bytes]] = {}

    def identifier(value: tuple[str, bytes]) -> str:
        return release.hash_bytes(value[1])

    descriptors: list[dict[str, Any]] = []
    for architecture in ("amd64", "arm64"):
        mutate = architecture == "arm64"
        platform: dict[str, Any] = {"os": "linux", "architecture": architecture}
        if mutate and scenario.startswith("variant-") and scenario != "variant-absent":
            platform["variant"] = {
                "variant-v8": "v8",
                "variant-null": None,
                "variant-foreign": "v7",
            }[scenario]
        config = (
            release.IMAGE_CONFIG_MEDIA[0],
            json.dumps(
                {
                    "os": "linux",
                    "architecture": "amd64"
                    if mutate and scenario == "wrong-config-platform"
                    else architecture,
                    "config": {
                        "Labels": {
                            "org.opencontainers.image.source": f"https://github.com/{release.candidate.REPO}",
                            "org.opencontainers.image.revision": "0" * 40
                            if mutate and scenario == "wrong-config-label"
                            else SHA,
                            "org.opencontainers.image.version": target.version,
                        }
                    },
                }
            ).encode(),
        )
        contents[f"blobs/{identifier(config)}"] = config
        layer: dict[str, object] = {
            "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
            "digest": REMOTE,
            "size": 42,
        }
        layers = [layer.copy()]
        if mutate:
            if scenario == "missing-layer-digest":
                del layer["digest"]
            elif scenario == "invalid-layer-digest":
                layer["digest"] = "unknown"
            elif scenario == "missing-layer-size":
                del layer["size"]
            elif scenario == "zero-layer-size":
                layer["size"] = 0
            elif scenario == "boolean-layer-size":
                layer["size"] = True
            elif scenario == "wrong-layer-media":
                layer["mediaType"] = "application/vnd.oci.empty.v1+json"
            layers.append(layer)
        manifest = (
            release.OCI_MANIFEST,
            json.dumps(
                {
                    "schemaVersion": 2,
                    "mediaType": release.OCI_MANIFEST,
                    "config": {
                        "mediaType": config[0],
                        "size": len(config[1]) + (mutate and scenario == "wrong-config-size"),
                        "digest": identifier(config)
                        if not (mutate and scenario == "wrong-config-digest")
                        else REMOTE,
                    },
                    "layers": layers,
                    **(
                        {"artifactType": "fixture"}
                        if mutate and scenario == "artifact-child"
                        else {}
                    ),
                }
            ).encode(),
        )
        value = identifier(manifest)
        # Wrong content at the referenced digest still has a valid digest response header.
        contents[f"manifests/{value}"] = (
            (manifest[0], manifest[1] + b" ")
            if mutate and scenario == "wrong-manifest-digest"
            else (release.IMAGE_MEDIA[1], manifest[1])
            if mutate and scenario == "wrong-manifest-media"
            else manifest
        )
        if mutate and scenario == "wrong-config-digest":
            contents[f"blobs/{REMOTE}"] = config
        descriptors.append(
            {
                "mediaType": manifest[0],
                "size": len(manifest[1])
                + (mutate and scenario in {"wrong-manifest-size", "wrong-manifest-digest"}),
                "digest": value,
                "platform": platform,
            }
        )
    if scenario == "dropped-child":
        descriptors.pop()
    elif scenario == "attestation":
        descriptors.append({"platform": {"os": "unknown", "architecture": "unknown"}})
    elif scenario == "duplicate-platform":
        descriptors[1]["platform"]["architecture"] = "amd64"
    elif scenario == "duplicate-digest":
        descriptors[1]["digest"] = descriptors[0]["digest"]
    elif scenario == "foreign":
        descriptors[1]["platform"]["os"] = "windows"
    single_image = contents[f"manifests/{descriptors[0]['digest']}"]
    version = (
        release.OCI_INDEX,
        json.dumps({"schemaVersion": 2, "manifests": descriptors}).encode(),
    )
    if scenario == "single-image":
        version = single_image
    contents[f"manifests/{target.version}"] = version
    target = release.Target(target.version, SHA, identifier(version), target.platforms)

    class Response(io.BytesIO):
        def __init__(self, media: str, payload: bytes) -> None:
            super().__init__(payload)
            self.headers = Message()
            self.headers["Content-Type"] = media
            self.headers["Docker-Content-Digest"] = release.hash_bytes(payload)

    def open_request(request: Request, *, timeout: int) -> Response:
        assert timeout == 15
        if request.full_url.startswith("https://ghcr.io/token?"):
            assert request.get_header("Authorization") is None
            return Response("application/json", b'{"token":"fixture"}')
        media, payload = contents[request.full_url.split(f"/{release.candidate.REPO}/", 1)[1]]
        return Response(media, payload)

    def tag_proof(source: Path, expected: Any) -> None:
        assert source == tmp_path
        assert target == expected

    monkeypatch.setattr(release.HTTP, "open", open_request)
    monkeypatch.setattr(release, "tag_proof", tag_proof)
    if scenario in {"variant-absent", "variant-v8"}:
        release.image_proof(tmp_path, target)
    else:
        with pytest.raises(ValueError, match=r"OCI |public image|indexed child|registry returned"):
            release.image_proof(tmp_path, target)


@pytest.mark.usefixtures("release")
@pytest.mark.parametrize(
    ("runner", "engine", "valid"),
    [
        ("linux/arm64", "linux/aarch64", True),
        ("linux/arm64", "linux/amd64", False),
        ("linux/amd64", "linux/aarch64", False),
        ("darwin/arm64", "linux/aarch64", True),
        ("linux/arm64", "malformed", False),
    ],
)
def test_native_smoke_rejects_wrong_runner_or_engine(runner: str, engine: str, valid: bool) -> None:
    smoke = importlib.import_module("chart_oci_smoke")
    if valid:
        smoke.verify_native("linux/arm64", runner, engine)
    else:
        with pytest.raises(ValueError, match="requires a native"):
            smoke.verify_native("linux/arm64", runner, engine)


@pytest.mark.parametrize("tamper", [None, "package", "provenance"])
def test_dual_native_jobs_use_the_builder_archive(
    release: ModuleType,
    args: argparse.Namespace,
    dispatch: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tamper: str | None,
) -> None:
    target = synthetic_target(release)
    package = tmp_path / target.package
    package.write_bytes(b"archive produced on linux/amd64")
    checksum = release.digest(package)
    proof = release.record(args, 1, args.run, "1", checksum, target)
    release.write_bundle(package, proof)
    assert proof["platforms"] == ["linux/amd64", "linux/arm64"]
    assert set(proof) - set(release.record(args, 1, args.run, args.attempt, checksum)) == {
        "platforms"
    }
    if tamper == "package":
        package.write_bytes(b"rebuilt on linux/arm64")
    if tamper == "provenance":
        proof["candidate_attempt"] = args.attempt
        release.write_bundle(package, proof)

    dispatch.update(
        GITHUB_RUN_ID=args.run,
        GITHUB_RUN_ATTEMPT=args.attempt,
        GITHUB_ACTOR="ordinary-user",
        GITHUB_TRIGGERING_ACTOR="ordinary-user",
    )
    for name, value in dispatch.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "chart_release.py",
            "verify-candidate",
            "--sha",
            SHA,
            "--version",
            target.version,
            "--ci-run",
            args.ci_run,
            "--run",
            args.run,
            "--attempt",
            args.attempt,
            "--artifact",
            args.artifact,
            "--checksum",
            checksum,
            "--bundle",
            str(tmp_path),
        ],
    )
    stage: list[str] = []

    def committed_target(_source: Path, sha: str) -> Any:
        assert sha == SHA
        return target

    def artifact_proof(_source: Path, config: argparse.Namespace, expected: Any) -> str:
        assert config.artifact == args.artifact
        assert config.run == args.run
        assert config.attempt == args.attempt
        assert config.checksum == checksum
        assert expected == target
        stage.append("artifact")
        return "1"

    def verify_main(_source: Path, _args: argparse.Namespace, attempt: int | None = None) -> int:
        assert attempt is None or attempt == 1
        stage.append("main")
        return 1

    def image_proof(_source: Path, expected: Any) -> None:
        assert expected == target
        stage.append("image")

    def verify_package(actual: Path, _work: Path, expected: Any) -> None:
        assert (actual, expected) == (package, target)
        stage.append("package")

    def smoke(
        actual: Path,
        actual_checksum: str,
        _work: Path,
        *,
        install: bool,
        target: Any,
        platform: str,
    ) -> None:
        assert (actual, actual_checksum, target.version) == (package, checksum, "9.8.7")
        assert install
        assert platform == "linux/arm64"
        stage.append("arm64")

    def unexpected(*_args: object) -> None:
        pytest.fail("the read-only verifier entered a write path")

    monkeypatch.setattr(release, "committed_target", committed_target)
    monkeypatch.setattr(release, "artifact_proof", artifact_proof)
    monkeypatch.setattr(release, "verify_main", verify_main)
    monkeypatch.setattr(release, "image_proof", image_proof)
    monkeypatch.setattr(release, "verify_package", verify_package)
    monkeypatch.setattr(release, "package_chart", unexpected)
    monkeypatch.setattr(release, "Registry", unexpected)
    monkeypatch.setattr(importlib.import_module("chart_oci_smoke"), "smoke", smoke)

    if tamper:
        with pytest.raises(ValueError, match="checksum"):
            release.main()
        assert stage == ["artifact", "main", "image"]
    else:
        release.main()
        assert stage == ["artifact", "main", "image", "package", "arm64", "main", "artifact"]


@pytest.mark.parametrize(
    ("probe", "accepted"),
    [
        ({"httpGet": {"path": "/healthz", "port": "http"}}, True),
        ({"httpGet": {"path": "/readyz", "port": "http"}}, True),  # charts packaged earlier
        ({"httpGet": {"path": "/metrics", "port": "http"}}, False),
        (None, False),
    ],
    ids=["healthz", "readyz", "other-path", "none"],
)
def test_release_check_accepts_current_and_earlier_readiness_probes(
    release: ModuleType, probe: dict[str, Any] | None, accepted: bool
) -> None:
    server: dict[str, Any] = {"name": "plotroom"}
    if probe is not None:
        server["readinessProbe"] = probe
    assert release.probes_readiness(server) is accepted
