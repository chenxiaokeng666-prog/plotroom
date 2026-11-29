"""Prove chart promotion checks with fake Actions and registry boundaries."""

from __future__ import annotations

import argparse
import importlib
import io
import json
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
    "failure",
    [None, "path", "head_sha", "run_attempt", "conclusion", "job", "name", "digest", "association"],
)
def test_proves_exact_candidate_artifact(
    release: ModuleType,
    args: argparse.Namespace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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
    job = {"name": "Build chart candidate", "conclusion": "success"}
    if failure in {"path", "head_sha", "run_attempt", "conclusion"}:
        run[failure] = "wrong"
    if failure in {"name", "digest"}:
        artifact[failure] = "wrong"
    if failure == "association":
        artifact["workflow_run"]["id"] = 99
    if failure == "job":
        job["conclusion"] = "skipped"
    responses = {
        "actions/workflows/chart-release.yml": {"id": 1},
        "actions/runs/31": run,
        "actions/artifacts/41": artifact,
        "actions/runs/31/attempts/2/jobs?per_page=100": {"jobs": [job]},
    }

    def github(source: Path, resource: str) -> dict[str, Any]:
        assert source == tmp_path
        return responses[resource]

    monkeypatch.setattr(release.candidate, "github", github)
    if failure:
        with pytest.raises(ValueError, match="exact successful candidate"):
            release.artifact_proof(tmp_path, args)
    else:
        release.artifact_proof(tmp_path, args)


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

    def proof(_source: Path, args: argparse.Namespace) -> None:
        validated.append((args.sha, args.run, args.attempt, args.artifact))

    def unexpected(*_args: object) -> None:
        pytest.fail("metadata preflight entered the promotion path")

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
    package = tmp_path / release.PACKAGE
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

    def verify_package(actual: Path, work: Path) -> None:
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
    package = tmp_path / release.PACKAGE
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
                {**release.METADATA, "name": "other"} if failure == "config" else release.METADATA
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
            assert version == release.VERSION
            assert media == release.IMAGE_MEDIA
            return REMOTE if wrong == "manifest" else release.IMAGE_DIGEST, {"config": {}}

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
                        else release.IMAGE_REVISION,
                        "org.opencontainers.image.version": release.VERSION,
                    }
                },
            }

    def tag_proof(source: Path) -> None:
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
    package = tmp_path / release.PACKAGE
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
        tags = [release.VERSION] if registry_result == "listed" else []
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
