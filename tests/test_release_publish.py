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
from subprocess import CompletedProcess
from types import ModuleType
from typing import Any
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
    return argparse.Namespace(sha=SHA, version="0.1.0", tag="v0.1.0", ci_run="42", bundle=tmp_path)


@pytest.fixture
def dispatch() -> dict[str, str]:
    return {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/release.yml@refs/heads/main",
        "GITHUB_ACTOR": "mgd43b",
        "GITHUB_TRIGGERING_ACTOR": "mgd43b",
        "GITHUB_SHA": SHA,
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("GITHUB_EVENT_NAME", "push"),
        ("GITHUB_REPOSITORY", "example/plotroom"),
        ("GITHUB_REF", "refs/tags/v0.1.0"),
        ("GITHUB_WORKFLOW_REF", "unexpected"),
        ("GITHUB_TRIGGERING_ACTOR", "another-user"),
        ("GITHUB_SHA", TAG_SHA),
    ],
)
def test_rejects_invalid_dispatch_before_remote_reads(
    publisher: ModuleType,
    args: argparse.Namespace,
    dispatch: dict[str, str],
    field: str,
    value: str,
) -> None:
    dispatch[field] = value
    with pytest.raises(ValueError, match="owner dispatch"):
        publisher.approved(args.bundle, args, dispatch)


@pytest.mark.parametrize(
    ("version", "tag"),
    [("0.0.0", "v0.0.0"), ("0.1.0", "v0.1.1"), ("0.1.0rc1", "v0.1.0rc1"), ("0.1.0", "../main")],
)
def test_rejects_seed_or_unsafe_release_inputs(
    publisher: ModuleType,
    args: argparse.Namespace,
    dispatch: dict[str, str],
    version: str,
    tag: str,
) -> None:
    args.version, args.tag = version, tag
    with pytest.raises(ValueError, match="non-seed"):
        publisher.approved(args.bundle, args, dispatch)


@pytest.mark.parametrize("mode", ["lightweight", "annotated", "wrong-sha", "wrong-tag", "stale-ci"])
def test_approved_tag_and_ci_are_checked(
    publisher: ModuleType,
    args: argparse.Namespace,
    dispatch: dict[str, str],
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

    def prove(source: Path, sha: str, run: str) -> int:
        assert (source, sha, run) == (args.bundle, SHA, "42")
        if mode == "stale-ci":
            raise ValueError("stale CI")
        return 2

    monkeypatch.setattr(publisher.candidate, "github", github)
    monkeypatch.setattr(publisher.candidate, "committed_verifier", lambda: (SHA, ""))

    def check_version(_source: Path, _version: str) -> None:
        pass

    monkeypatch.setattr(publisher.candidate, "check_version", check_version)
    monkeypatch.setattr(publisher.candidate, "prove", prove)
    if mode in {"wrong-sha", "wrong-tag", "stale-ci"}:
        with pytest.raises(ValueError, match=r"tag|stale CI"):
            publisher.approved(args.bundle, args, dispatch)
    else:
        assert publisher.approved(args.bundle, args, dispatch) == 2
    assert calls[0] == "git/ref/tags/v0.1.0"


@pytest.fixture
def proof(args: argparse.Namespace) -> dict[str, Any]:
    result: dict[str, Any] = {
        "repository": REPO,
        "source_sha": SHA,
        "verifier_sha": SHA,
        "version": args.version,
        "ci_run": 42,
        "ci_run_attempt": 1,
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


@pytest.mark.parametrize("damage", ["bytes", "symlink", "extra", "manifest", "attempt"])
def test_only_original_bundle_promotes(
    publisher: ModuleType,
    args: argparse.Namespace,
    proof: dict[str, Any],
    damage: str,
) -> None:
    assert publisher.verify_bundle(args.bundle, args, 1) == proof
    if damage == "symlink":
        (args.bundle / WHEEL).unlink()
        (args.bundle / WHEEL).symlink_to(SDIST)
    elif damage != "attempt":
        (
            args.bundle / {"extra": "extra", "manifest": "provenance.json", "bytes": WHEEL}[damage]
        ).write_bytes(b"tamper")
    with pytest.raises(ValueError, match=r"candidate|regular file"):
        publisher.verify_bundle(args.bundle, args, 2 if damage == "attempt" else 1)


def test_pypi_receipt_uses_pinned_provenance_after_main_moves(
    publisher: ModuleType,
    args: argparse.Namespace,
    proof: dict[str, Any],
    dispatch: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (args.bundle / proof["image"]["artifact"]).unlink()
    assert publisher.verify_bundle(args.bundle, args, 1, packages_only=True) == proof
    with pytest.raises(ValueError, match="reviewed release evidence"):
        publisher.verify_bundle(args.bundle, args, 2, packages_only=True)
    with pytest.raises(ValueError, match="missing or unexpected files"):
        publisher.verify_bundle(args.bundle, args, 1)

    receipts: list[dict[str, Any]] = []

    def verify_pypi(receipt: dict[str, Any]) -> None:
        receipts.append(receipt)

    def stale(*_args: Any) -> None:
        pytest.fail("receipt must not consult changing approval evidence")

    for name, value in dispatch.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GH_TOKEN", raising=False)

    def ignore_signal(_signum: int, _handler: object) -> None:
        pass

    monkeypatch.setattr(publisher.signal, "signal", ignore_signal)
    monkeypatch.setattr(publisher, "approved", stale)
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
            "--ci-run",
            args.ci_run,
            "--ci-attempt",
            "1",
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
    "mode", ["absent", "existing", "different", "race", "bad-label", "broken-pull", "wrong-receipt"]
)
def test_image_promotion_binds_existing_and_new_digest(
    publisher: ModuleType,
    args: argparse.Namespace,
    proof: dict[str, Any],
    mode: str,
) -> None:
    calls: list[tuple[str, ...]] = []

    def docker(*command: str, **_options: Any) -> CompletedProcess[str]:
        calls.append(command)
        if command[:2] == ("image", "pull") and mode == "broken-pull":
            raise RuntimeError("digest pull failed")
        if command[:2] == ("image", "push"):
            reported = IMAGE if mode == "wrong-receipt" else REMOTE
            return CompletedProcess(command, 0, f"0.1.0: digest: {reported} size: 100\n", "")
        image = {
            "Id": REMOTE if command[-1].endswith(f"@{REMOTE}") else IMAGE,
            "Os": "linux",
            "Architecture": "amd64",
            "RootFS": {"Layers": [LAYER]},
            "Config": {
                "Labels": {
                    "org.opencontainers.image.source": f"https://github.com/{REPO}",
                    "org.opencontainers.image.revision": TAG_SHA if mode == "bad-label" else SHA,
                    "org.opencontainers.image.version": "0.1.0",
                }
            },
        }
        return CompletedProcess(command, 0, json.dumps([image]), "")

    reads = iter(
        {
            "absent": [None, None, (REMOTE, CONFIG_ID)],
            "existing": [(REMOTE, CONFIG_ID)],
            "broken-pull": [(REMOTE, CONFIG_ID)],
            "wrong-receipt": [None, None, (REMOTE, CONFIG_ID)],
            "different": [(REMOTE, TAG_SHA)],
            "race": [None, (REMOTE, TAG_SHA)],
            "bad-label": [],
        }[mode]
    )

    def before_write() -> None:
        calls.append(("approved",))

    if mode == "broken-pull":
        with pytest.raises(RuntimeError, match="digest pull failed"):
            publisher.promote_image(docker, args.bundle, proof, before_write, lambda: next(reads))
    elif mode in {"different", "race", "bad-label", "wrong-receipt"}:
        with pytest.raises(ValueError, match=r"differs|does not match"):
            publisher.promote_image(docker, args.bundle, proof, before_write, lambda: next(reads))
    else:
        assert (
            publisher.promote_image(docker, args.bundle, proof, before_write, lambda: next(reads))
            == REMOTE
        )
    pushes = [command for command in calls if command[:2] == ("image", "push")]
    assert len(pushes) == (1 if mode in {"absent", "wrong-receipt"} else 0)
    if pushes:
        assert ("image", "tag", LOCAL, "ghcr.io/mgd43b/plotroom:0.1.0") in calls
        assert calls.index(("approved",)) < calls.index(pushes[0])
        assert pushes[0][2:] == ("--platform", "linux/amd64", "ghcr.io/mgd43b/plotroom:0.1.0")
    if mode in {"absent", "existing"}:
        published = f"ghcr.io/mgd43b/plotroom@{REMOTE}"
        assert ("image", "pull", "--platform", "linux/amd64", published) in calls
        assert ("image", "inspect", published) in calls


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


def test_only_separate_manual_jobs_get_publish_permissions() -> None:
    workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "release.yml"
    spec = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
    assert set(spec["on"]) == {"workflow_dispatch"}
    assert spec["on"]["workflow_dispatch"]["inputs"]["publish"]["default"] == "false"
    jobs = spec["jobs"]
    assert spec["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert "!inputs.publish" in jobs["preview"]["if"]
    assert "!inputs.publish" in jobs["candidate"]["if"]
    assert "inputs.publish" in jobs["publish_candidate"]["if"]
    assert jobs["publish_ghcr"]["permissions"] == {
        "actions": "read",
        "contents": "read",
        "packages": "write",
    }
    assert jobs["publish_pypi"]["permissions"] == {
        "actions": "read",
        "contents": "read",
        "id-token": "write",
    }
    assert jobs["publish_pypi"]["needs"] == ["publish_candidate", "publish_ghcr"]
    pypi_steps = jobs["publish_pypi"]["steps"]
    assert (
        pypi_steps[1]["with"]["artifact-ids"]
        == "${{ needs.publish_candidate.outputs.distribution_id }}"
    )
    assert set(pypi_steps[-1]["env"]) == {"CI_ATTEMPT"}
    for gate in (
        "!inputs.candidate",
        "github.repository ==",
        "github.ref ==",
        "github.actor ==",
        "github.triggering_actor ==",
    ):
        assert gate in spec["concurrency"]["group"]
    for name in ("publish_candidate", "publish_ghcr", "publish_pypi"):
        assert "environment" not in jobs[name]
        for step in jobs[name]["steps"]:
            if "uses" in step:
                assert len(step["uses"].split("@")[1]) == 40
