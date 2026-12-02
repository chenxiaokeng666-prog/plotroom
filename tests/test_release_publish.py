"""Exercise release gates and promotion with in-process publishers and registry fixtures."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import io
import json
import sys
import tarfile
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import Any, cast
from urllib.error import HTTPError

import pytest
import yaml

SHA = "1" * 40
TAG_SHA = "2" * 40
IMAGE = "sha256:" + "3" * 64
REMOTE = "sha256:" + "4" * 64
LOCAL = "plotroom:release-candidate-" + "5" * 32
LAYER = "sha256:" + "6" * 64
CONFIG = json.dumps(
    {
        "os": "linux",
        "architecture": "amd64",
        "rootfs": {"diff_ids": [LAYER]},
    }
).encode()
CONFIG_ID = "sha256:" + hashlib.sha256(CONFIG).hexdigest()
WHEEL = "plotroom-0.1.0-py3-none-any.whl"
SDIST = "plotroom-0.1.0.tar.gz"
REPO = "mgd43b/plotroom"


@pytest.fixture
def publisher(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy"))  # pyright: ignore[reportUnknownMemberType]
    return importlib.import_module("release_publish")


@pytest.fixture
def args(tmp_path: Path) -> argparse.Namespace:
    return argparse.Namespace(sha=SHA, version="0.1.0", tag="v0.1.0", bundle=tmp_path)


@pytest.mark.parametrize(
    ("version", "tag"),
    [("0.0.0", "v0.0.0"), ("0.1.0", "v0.1.1"), ("0.1.0rc1", "v0.1.0rc1"), ("0.1.0", "../main")],
)
def test_rejects_seed_or_unsafe_release_inputs(
    publisher: ModuleType, args: argparse.Namespace, version: str, tag: str
) -> None:
    args.version, args.tag = version, tag
    with pytest.raises(ValueError, match="non-seed"):
        publisher.check_release(args.bundle, args)


@pytest.mark.parametrize("mode", ["lightweight", "annotated", "wrong-sha", "wrong-tag"])
def test_the_release_tag_must_name_the_release_commit(
    publisher: ModuleType,
    args: argparse.Namespace,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    calls: list[str] = []

    def github(_source: Path, path: str) -> dict[str, Any]:
        calls.append(path)
        if path == "git/ref/tags/v0.1.0":
            obj = (
                {"type": "tag", "sha": TAG_SHA}
                if mode == "annotated"
                else {"type": "commit", "sha": TAG_SHA if mode == "wrong-sha" else SHA}
            )
            return {
                "ref": "refs/tags/v0.1.1" if mode == "wrong-tag" else "refs/tags/v0.1.0",
                "object": obj,
            }
        assert path == f"git/tags/{TAG_SHA}"
        return {"sha": TAG_SHA, "tag": "v0.1.0", "object": {"type": "commit", "sha": SHA}}

    def check_version(_source: Path, _version: str) -> None:
        pass

    monkeypatch.setattr(publisher.candidate, "github", github)
    monkeypatch.setattr(publisher.candidate, "committed_verifier", lambda: (SHA, ""))
    monkeypatch.setattr(publisher.candidate, "check_version", check_version)
    if mode in {"wrong-sha", "wrong-tag"}:
        with pytest.raises(ValueError, match="tag"):
            publisher.check_release(args.bundle, args)
    else:
        publisher.check_release(args.bundle, args)
    assert calls[0] == "git/ref/tags/v0.1.0"


def test_a_checkout_that_is_not_the_release_commit_is_refused(
    publisher: ModuleType, args: argparse.Namespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(publisher.candidate, "committed_verifier", lambda: (TAG_SHA, ""))
    with pytest.raises(ValueError, match="committed verifier"):
        publisher.check_release(args.bundle, args)


@pytest.fixture
def proof(args: argparse.Namespace) -> dict[str, Any]:
    result: dict[str, Any] = {
        "repository": REPO,
        "source_sha": SHA,
        "verifier_sha": SHA,
        "version": args.version,
        "image": {
            "artifact": "plotroom-0.1.0-image.tar",
            "id": IMAGE,
            "platform": "linux/amd64",
            "reference": LOCAL,
        },
    }
    names = sorted((WHEEL, SDIST, result["image"]["artifact"]))
    hashes: dict[str, str] = {}
    for name in names:
        artifact = args.bundle / name
        if name.endswith("-image.tar"):
            manifest = json.dumps([{"Config": "config.json", "RepoTags": [LOCAL]}]).encode()
            with tarfile.open(artifact, mode="w:") as output:
                for member, payload in (("manifest.json", manifest), ("config.json", CONFIG)):
                    info = tarfile.TarInfo(member)
                    info.size = len(payload)
                    output.addfile(info, io.BytesIO(payload))
        else:
            artifact.write_bytes(name.encode())
        hashes[name] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    result["artifacts"] = hashes
    (args.bundle / "SHA256SUMS").write_text(
        "".join(f"{value}  {name}\n" for name, value in hashes.items())
    )
    serialized = json.dumps(result).encode()
    (args.bundle / "provenance.json").write_bytes(serialized)
    args.provenance_sha = hashlib.sha256(serialized).hexdigest()
    return result


@pytest.mark.parametrize("damage", ["bytes", "symlink", "extra", "manifest"])
def test_only_original_bundle_promotes(
    publisher: ModuleType,
    args: argparse.Namespace,
    proof: dict[str, Any],
    damage: str,
) -> None:
    assert publisher.verify_bundle(args.bundle, args) == proof
    if damage == "symlink":
        (args.bundle / WHEEL).unlink()
        (args.bundle / WHEEL).symlink_to(SDIST)
    else:
        (
            args.bundle / {"extra": "extra", "manifest": "provenance.json", "bytes": WHEEL}[damage]
        ).write_bytes(b"tamper")
    with pytest.raises(ValueError, match=r"candidate|regular file"):
        publisher.verify_bundle(args.bundle, args)


def test_pypi_receipt_checks_the_pinned_provenance(
    publisher: ModuleType,
    args: argparse.Namespace,
    proof: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (args.bundle / proof["image"]["artifact"]).unlink()
    assert publisher.verify_bundle(args.bundle, args, packages_only=True) == proof
    with pytest.raises(ValueError, match="missing or unexpected files"):
        publisher.verify_bundle(args.bundle, args)

    receipts: list[dict[str, Any]] = []

    def verify_pypi(receipt: dict[str, Any]) -> None:
        receipts.append(receipt)

    def ignore_signal(_signum: int, _handler: object) -> None:
        pass

    def check_release(_source: Path, _args: argparse.Namespace) -> None:
        pass

    monkeypatch.setattr(publisher.signal, "signal", ignore_signal)
    monkeypatch.setattr(publisher, "check_release", check_release)
    monkeypatch.setattr(publisher, "verify_pypi", verify_pypi)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "release_publish.py",
            "verify-pypi",
            "--sha",
            SHA,
            "--version",
            args.version,
            "--tag",
            args.tag,
            "--bundle",
            str(args.bundle),
            "--provenance-sha",
            args.provenance_sha,
        ],
    )
    publisher.main()
    assert receipts == [proof]


def test_pypi_partial_resume_and_conflict(
    publisher: ModuleType,
    args: argparse.Namespace,
    proof: dict[str, Any],
) -> None:
    wheel = {"filename": WHEEL, "digests": {"sha256": proof["artifacts"][WHEEL]}, "yanked": False}
    assert publisher.missing_packages(proof, []) == sorted([WHEEL, SDIST])
    assert publisher.stage_packages(args.bundle, args.bundle / "partial", proof, [wheel])
    assert [path.name for path in (args.bundle / "partial").iterdir()] == [SDIST]
    sdist = {"filename": SDIST, "digests": {"sha256": proof["artifacts"][SDIST]}, "yanked": False}
    assert not publisher.stage_packages(args.bundle, args.bundle / "done", proof, [wheel, sdist])
    for bad in (
        {**wheel, "digests": {"sha256": "0" * 64}},
        {**wheel, "yanked": True},
        {**wheel, "filename": "extra.whl"},
    ):
        with pytest.raises(ValueError, match="unexpected, yanked, or different"):
            publisher.stage_packages(args.bundle, args.bundle / "refused", proof, [bad])
        assert not (args.bundle / "refused").exists()


class PypiClock:
    """A fake clock and sleep, and PyPI answers that arrive in order."""

    def __init__(self, answers: list[Any]) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        self.answers = answers

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def files(self, _version: str) -> list[dict[str, Any]]:
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def pypi_clock(
    monkeypatch: pytest.MonkeyPatch, publisher: ModuleType, answers: list[Any]
) -> PypiClock:
    clock = PypiClock(answers)
    monkeypatch.setattr(publisher.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(publisher.time, "sleep", clock.sleep)
    monkeypatch.setattr(publisher, "pypi_files", clock.files)
    return clock


def listed(proof: dict[str, Any], *names: str) -> list[dict[str, Any]]:
    return [
        {"filename": name, "digests": {"sha256": proof["artifacts"][name]}, "yanked": False}
        for name in names
    ]


def test_pypi_verify_waits_past_the_old_thirty_second_window(
    monkeypatch: pytest.MonkeyPatch, publisher: ModuleType, proof: dict[str, Any]
) -> None:
    # The old loop made six reads five seconds apart. PyPI listed the files after about 100 seconds.
    nothing: list[dict[str, Any]] = []
    answers: list[Any] = [nothing] * 7
    answers += [listed(proof, WHEEL), listed(proof, WHEEL, SDIST)]
    clock = pypi_clock(monkeypatch, publisher, answers)
    publisher.verify_pypi(proof)
    assert sum(clock.sleeps) > 30
    assert clock.sleeps[:4] == [5, 10, 20, 30]
    assert max(clock.sleeps) == 30


def test_pypi_verify_gives_up_at_the_deadline_naming_what_is_missing(
    monkeypatch: pytest.MonkeyPatch, publisher: ModuleType, proof: dict[str, Any]
) -> None:
    clock = pypi_clock(monkeypatch, publisher, [listed(proof, WHEEL)])
    with pytest.raises(ValueError, match=rf"incomplete on PyPI.*{SDIST}.*after \d+ seconds"):
        publisher.verify_pypi(proof)
    assert 500 < sum(clock.sleeps) <= publisher.PYPI_WAIT_SECONDS
    assert publisher.PYPI_WAIT_SECONDS < 20 * 60


@pytest.mark.parametrize("bad", ["hash", "yanked", "extra"])
def test_pypi_verify_fails_at_once_on_a_different_file(
    monkeypatch: pytest.MonkeyPatch, publisher: ModuleType, proof: dict[str, Any], bad: str
) -> None:
    entry = listed(proof, WHEEL)[0]
    entry = {
        "hash": {**entry, "digests": {"sha256": "0" * 64}},
        "yanked": {**entry, "yanked": True},
        "extra": {**entry, "filename": "extra.whl"},
    }[bad]
    clock = pypi_clock(monkeypatch, publisher, [[entry]])
    with pytest.raises(ValueError, match="unexpected, yanked, or different"):
        publisher.verify_pypi(proof)
    assert clock.sleeps == []


def test_pypi_verify_retries_a_transient_read_error(
    monkeypatch: pytest.MonkeyPatch, publisher: ModuleType, proof: dict[str, Any]
) -> None:
    unavailable = HTTPError("https://pypi.org", 503, "unavailable", Message(), None)
    answers: list[Any] = [unavailable, TimeoutError("slow"), listed(proof, WHEEL, SDIST)]
    clock = pypi_clock(monkeypatch, publisher, answers)
    publisher.verify_pypi(proof)
    assert clock.sleeps == [5, 10]
    client_error = HTTPError("https://pypi.org", 403, "forbidden", Message(), None)
    pypi_clock(monkeypatch, publisher, [client_error])
    with pytest.raises(HTTPError):
        publisher.verify_pypi(proof)


@pytest.mark.parametrize(
    ("status", "code"), [(401, "UNAUTHORIZED"), (404, "DENIED"), (404, "MANIFEST_UNKNOWN")]
)
def test_registry_404_requires_genuine_absence(
    publisher: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    code: str,
) -> None:
    class Registry:
        def open(self, request: Any, *, timeout: int) -> io.BytesIO:
            assert timeout == 15
            if request.full_url.startswith("https://ghcr.io/token?"):
                return io.BytesIO(b'{"token":"fixture"}')
            assert request.full_url == "https://ghcr.io/v2/mgd43b/plotroom/manifests/0.1.0"
            raise HTTPError(
                request.full_url,
                status,
                "fixture",
                Message(),
                io.BytesIO(json.dumps({"errors": [{"code": code}]}).encode()),
            )

    monkeypatch.setattr(publisher, "HTTP", Registry())
    if code == "MANIFEST_UNKNOWN":
        assert publisher.registry_manifest("0.1.0", "test-only") is None
    else:
        with pytest.raises(ValueError, match="current registry manifest"):
            publisher.registry_manifest("0.1.0", "test-only")


@pytest.mark.parametrize("valid", [True, False])
def test_registry_response_binds_raw_manifest_digest(
    publisher: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    valid: bool,
) -> None:
    media_type = "application/vnd.oci.image.manifest.v1+json"
    raw = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": media_type,
            "config": {"digest": CONFIG_ID},
        }
    ).encode()
    expected = "sha256:" + hashlib.sha256(raw).hexdigest()

    class Response(io.BytesIO):
        headers = {"Docker-Content-Digest": expected if valid else REMOTE}

    class Registry:
        def open(self, request: Any, *, timeout: int) -> io.BytesIO:
            assert timeout == 15
            if request.full_url.startswith("https://ghcr.io/token?"):
                assert request.get_header("Authorization").startswith("Basic ")
                return io.BytesIO(b'{"token":"fixture"}')
            assert request.get_header("Authorization") == "Bearer fixture"
            return Response(raw)

    monkeypatch.setattr(publisher, "HTTP", Registry())
    if valid:
        assert publisher.registry_manifest("0.1.0", "fixture-only") == (expected, CONFIG_ID)
    else:
        with pytest.raises(ValueError, match="verified single-image manifest"):
            publisher.registry_manifest("0.1.0", "fixture-only")


def test_release_please_starts_the_chain_and_only_publish_jobs_get_publish_permissions() -> None:
    workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release.yml"
    spec = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
    assert set(spec["on"]) == {"push", "workflow_dispatch"}
    assert spec["on"]["push"] == {"branches": ["main"]}
    assert set(spec["on"]["workflow_dispatch"]["inputs"]) == {"tag"}
    assert spec["permissions"] == {"contents": "read"}
    jobs = spec["jobs"]
    assert jobs["release_please"]["permissions"] == {
        "contents": "write",
        "pull-requests": "write",
        "issues": "write",
    }
    assert jobs["publish_ghcr"]["permissions"] == {"contents": "read", "packages": "write"}
    assert jobs["publish_pypi"]["permissions"] == {"contents": "read", "id-token": "write"}
    assert jobs["publish_pypi"]["needs"] == ["plan", "build", "publish_ghcr"]
    # Publishing starts from the release Release Please created, or from a dispatched tag.
    assert "release_created == 'true'" in jobs["plan"]["if"]
    assert "workflow_dispatch" in jobs["plan"]["if"]
    # `release_please` is skipped on a dispatch, and a skipped ancestor skips every job after it
    # unless the job's own `if` names each direct need.
    for name in ("build", "build_arm64", "publish_ghcr", "publish_pypi"):
        needs = cast(
            "list[str]", [jobs[name]["needs"]] if name.startswith("build") else jobs[name]["needs"]
        )
        assert "plan" in needs
        assert "!cancelled()" in jobs[name]["if"]
        for need in needs:
            assert f"needs.{need}.result == 'success'" in jobs[name]["if"], (name, need)
    # A dispatched tag must be a published release whose commit is on main before its code runs.
    gate = next(step for step in jobs["plan"]["steps"] if step.get("id") == "release")["run"]
    assert "releases/tags/$TAG" in gate
    assert "compare/$sha...main" in gate
    # A release in flight is never cancelled.
    assert "concurrency" not in spec
    assert jobs["release_please"]["concurrency"]["cancel-in-progress"] == "false"
    for name, job in jobs.items():
        assert "environment" not in job
        for step in job["steps"]:
            if "uses" in step:
                assert len(step["uses"].split("@")[1].split()[0]) == 40, (name, step["uses"])


def test_release_notes_come_from_github_so_footers_cannot_close_issues() -> None:
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "release-please-config.json").read_text())
    # The default notes render a `Refs #n` footer as "closes #n"; GitHub's notes ignore footers.
    assert config["packages"]["."]["changelog-type"] == "github"
    assert config["separate-pull-requests"] is True
