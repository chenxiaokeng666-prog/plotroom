"""Verify the guarded two-platform index through fake Docker and registry clients."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import io
import json
import sys
import tarfile
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from subprocess import CompletedProcess
from types import ModuleType
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request

import pytest

SHA = "1" * 40
REPO = "mgd43b/plotroom"
VERSION = "0.1.1"
ARTIFACT = f"plotroom-{VERSION}-image.tar"
LAYER = "sha256:" + "6" * 64
REFS = {
    "amd64": "plotroom:release-candidate-" + "a" * 32,
    "arm64": "plotroom:release-candidate-" + "b" * 32,
}
LABELS = {
    "org.opencontainers.image.source": f"https://github.com/{REPO}",
    "org.opencontainers.image.revision": SHA,
    "org.opencontainers.image.version": VERSION,
}


@pytest.fixture
def publisher(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "deploy"))  # pyright: ignore[reportUnknownMemberType]
    return importlib.import_module("release_publish")


def content_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@dataclass
class Bundle:
    folder: Path
    architecture: str
    proof: dict[str, Any]
    provenance_sha: str


def native_bundle(
    tmp_path: Path, architecture: str, *, wrong_label: bool = False, attempt: int = 2
) -> Bundle:
    folder = tmp_path / architecture
    folder.mkdir()
    labels = {**LABELS, "org.opencontainers.image.revision": "other"} if wrong_label else LABELS
    config = json.dumps(
        {
            "os": "linux",
            "architecture": architecture,
            "rootfs": {"diff_ids": [LAYER]},
            "config": {"Labels": labels},
        }
    ).encode()
    ref = REFS[architecture]
    manifest = json.dumps([{"Config": "config.json", "RepoTags": [ref]}]).encode()
    with tarfile.open(folder / ARTIFACT, mode="w:") as out:
        for name, data in (("manifest.json", manifest), ("config.json", config)):
            item = tarfile.TarInfo(name)
            item.size = len(data)
            out.addfile(item, io.BytesIO(data))
    if architecture == "amd64":
        for name in (f"plotroom-{VERSION}-py3-none-any.whl", f"plotroom-{VERSION}.tar.gz"):
            (folder / name).write_bytes(b"fixture package")
    artifacts = {p.name: content_digest(p.read_bytes()).split(":")[1] for p in folder.iterdir()}
    proof = {
        "repository": REPO,
        "source_sha": SHA,
        "verifier_sha": SHA,
        "version": VERSION,
        "ci_run": 42,
        "ci_run_attempt": attempt,
        "artifacts": artifacts,
        "image": {
            "artifact": ARTIFACT,
            "id": content_digest(config),
            "platform": f"linux/{architecture}",
            "reference": ref,
        },
    }
    (folder / "SHA256SUMS").write_text(
        "".join(f"{value}  {name}\n" for name, value in sorted(artifacts.items()))
    )
    provenance = json.dumps(proof).encode()
    (folder / "provenance.json").write_bytes(provenance)
    return Bundle(folder, architecture, proof, content_digest(provenance).split(":")[1])


class FakeOCI:
    def __init__(self, publisher: ModuleType, bundles: tuple[Bundle, Bundle]) -> None:
        self.publisher = publisher
        self.calls: list[tuple[str, ...]] = []
        self.tags: dict[str, Any] = {}
        self.records: dict[str, Any] = {}
        self.local_images: dict[str, str] = {}
        self.bundles = bundles
        self.images = {
            bundle.architecture: publisher.approved_image(
                bundle.folder, bundle.proof, f"linux/{bundle.architecture}"
            )
            for bundle in bundles
        }
        self.children = {
            arch: self.manifest(
                {
                    "schemaVersion": 2,
                    "mediaType": publisher.IMAGE_MEDIA[0],
                    "config": {"digest": image.config_id},
                    "layers": [{"digest": "sha256:" + "8" * 64}],
                }
            )
            for arch, image in self.images.items()
        }
        self.wrong_ack = False
        self.wrong_index = False
        self.approvals = 0
        self.reject_on_approval: int | None = None

    def manifest(self, value: dict[str, Any]) -> Any:
        raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        return self.publisher.RegistryManifest(raw, content_digest(raw), value)

    def complete_children(self) -> None:
        for arch, child in self.children.items():
            self.tags[self.images[arch].stage] = child
            self.records[child.digest] = child

    def lookup(self, reference: str, _types: tuple[str, ...]) -> Any:
        self.calls.append(("get", reference))
        return (
            self.records.get(reference)
            if reference.startswith("sha256:")
            else self.tags.get(reference)
        )

    def put_index(self, version: str, raw: bytes) -> None:
        assert version not in self.tags
        self.calls.append(("put", version))
        value = json.loads(raw)
        for entry in value["manifests"]:
            assert entry["digest"] in self.records
        if self.wrong_index:
            value["manifests"].reverse()
        self.tags[version] = self.manifest(value)

    def docker(self, *command: str, **options: Any) -> CompletedProcess[str]:
        self.calls.append(command)
        text = ""
        if command[:2] == ("image", "load"):
            arch = next(
                arch for arch, image in self.images.items() if command[-1] == str(image.archive)
            )
            image = self.images[arch]
            assert command == (
                "image",
                "load",
                "--platform",
                image.platform,
                "--input",
                str(image.archive),
            )
            self.local_images[image.reference] = arch
        elif command[:2] == ("image", "tag"):
            _, _, source, destination = command
            assert destination in {
                f"ghcr.io/{REPO}:{image.stage}" for image in self.images.values()
            }
            self.local_images[destination] = self.local_images[source]
        elif command[:2] == ("image", "push"):
            _, _, destination = command
            assert destination in {
                f"ghcr.io/{REPO}:{image.stage}" for image in self.images.values()
            }
            stage = destination.rpartition(":")[2]
            assert stage not in self.tags
            child = self.children[self.local_images[destination]]
            self.tags[stage] = self.records[child.digest] = child
            digest = "sha256:" + "9" * 64 if self.wrong_ack else child.digest
            text = f"{stage}: digest: {digest} size: {len(child.raw)}\n"
        elif command[:2] == ("image", "pull"):
            reference = command[-1]
            child = self.records[reference.partition("@")[2]]
            arch = next(arch for arch, candidate in self.children.items() if candidate == child)
            assert command == (
                "image",
                "pull",
                "--platform",
                self.images[arch].platform,
                f"ghcr.io/{REPO}@{child.digest}",
            )
            assert options["timeout"] == 600
            self.local_images[reference] = arch
        elif command[:2] == ("image", "inspect"):
            _, _, reference = command
            arch = self.local_images[reference]
            text = json.dumps(
                [
                    {
                        "Id": self.images[arch].config_id,
                        "Os": "linux",
                        "Architecture": arch,
                        "RootFS": {"Layers": [LAYER]},
                        "Config": {"Labels": LABELS},
                    }
                ]
            )
        else:
            pytest.fail(f"unexpected Docker fixture operation: {command[:2]}")
        return CompletedProcess(command, 0, text, "")

    def approval(self) -> None:
        self.approvals += 1
        self.calls.append(("approval",))
        if self.approvals == self.reject_on_approval:
            raise ValueError("approved main changed")

    def promote(self) -> tuple[str, str, str]:
        amd, arm = self.bundles
        return self.publisher.promote_index(
            self.docker, self, amd.folder, amd.proof, arm.folder, arm.proof, self.approval
        )

    @property
    def writes(self) -> list[tuple[str, ...]]:
        return [call for call in self.calls if call[:2] == ("image", "push") or call[0] == "put"]


@pytest.fixture
def registry(publisher: ModuleType, tmp_path: Path) -> FakeOCI:
    return FakeOCI(publisher, (native_bundle(tmp_path, "amd64"), native_bundle(tmp_path, "arm64")))


def test_only_oci_index_uses_stable_tag_and_same_artifacts_resume(registry: FakeOCI) -> None:
    index, amd, arm = registry.promote()
    expected = [registry.children[arch].digest for arch in ("amd64", "arm64")]
    assert [amd, arm] == expected
    current = registry.tags[VERSION]
    assert index == current.digest
    assert [entry["digest"] for entry in current.value["manifests"]] == expected
    assert [entry["platform"] for entry in current.value["manifests"]] == [
        {"os": "linux", "architecture": arch} for arch in ("amd64", "arm64")
    ]
    assert [call[:2] for call in registry.writes] == [
        ("image", "push"),
        ("image", "push"),
        ("put", VERSION),
    ]
    assert registry.approvals == 3
    assert registry.calls[:4] == [
        (
            "image",
            "load",
            "--platform",
            "linux/amd64",
            "--input",
            str(registry.bundles[0].folder / ARTIFACT),
        ),
        ("image", "inspect", REFS["amd64"]),
        (
            "image",
            "load",
            "--platform",
            "linux/arm64",
            "--input",
            str(registry.bundles[1].folder / ARTIFACT),
        ),
        ("image", "inspect", REFS["arm64"]),
    ]
    registry.calls.clear()
    assert registry.promote() == (index, amd, arm)
    assert not registry.writes


def test_tagging_wrong_image_cannot_publish_index(
    registry: FakeOCI, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker = registry.docker
    arm_stage = f"ghcr.io/{REPO}:{registry.images['arm64'].stage}"

    def tag_wrong_image(*command: str, **options: Any) -> CompletedProcess[str]:
        if command[:2] == ("image", "tag") and command[-1] == arm_stage:
            command = ("image", "tag", REFS["amd64"], arm_stage)
        return docker(*command, **options)

    monkeypatch.setattr(registry, "docker", tag_wrong_image)
    with pytest.raises(ValueError, match="registry child differs from the verified image config"):
        registry.promote()
    assert registry.tags[registry.images["arm64"].stage] == registry.children["amd64"]
    assert VERSION not in registry.tags


def test_partial_child_resumes_without_rewriting(registry: FakeOCI) -> None:
    registry.complete_children()
    del registry.tags[registry.images["arm64"].stage]
    del registry.records[registry.children["arm64"].digest]
    registry.promote()
    pushes = [call for call in registry.writes if call[:2] == ("image", "push")]
    assert len(pushes) == 1
    assert pushes[0] == ("image", "push", f"ghcr.io/{REPO}:{registry.images['arm64'].stage}")
    assert registry.writes[-1] == ("put", VERSION)


@pytest.mark.parametrize("conflict", ["stable single", "stage config", "index platform"])
def test_existing_conflicts_are_never_overwritten(registry: FakeOCI, conflict: str) -> None:
    if conflict == "stable single":
        registry.tags[VERSION] = registry.children["amd64"]
    elif conflict == "stage config":
        registry.tags[registry.images["arm64"].stage] = registry.children["amd64"]
    else:
        registry.complete_children()
        descriptor = registry.children["amd64"].descriptor(
            "linux/arm64", registry.images["amd64"].config_id
        )
        registry.tags[VERSION] = registry.manifest(
            {"mediaType": registry.publisher.INDEX_MEDIA, "manifests": [descriptor, descriptor]}
        )
    with pytest.raises(
        ValueError, match=r"exact two-platform|verified image config|unexpected platform"
    ):
        registry.promote()
    assert not registry.writes


@pytest.mark.parametrize("failure", ["receipt", "stale approval", "wrong published index"])
def test_failed_promotion_is_not_reported_as_success(registry: FakeOCI, failure: str) -> None:
    if failure == "receipt":
        registry.wrong_ack = True
    elif failure == "stale approval":
        registry.reject_on_approval = 3
    else:
        registry.wrong_index = True
    with pytest.raises(
        ValueError, match=r"Docker push receipt|approved main changed|exact verified OCI index"
    ):
        registry.promote()
    assert (
        len(registry.writes)
        == {"receipt": 1, "stale approval": 2, "wrong published index": 3}[failure]
    )
    if failure != "wrong published index":
        assert VERSION not in registry.tags


def test_arm_bundle_must_match_current_exact_attempt_and_digest(
    publisher: ModuleType, tmp_path: Path
) -> None:
    arm = native_bundle(tmp_path, "arm64")
    args = argparse.Namespace(version=VERSION, sha=SHA, ci_run="42", provenance_sha="0" * 64)
    with pytest.raises(ValueError, match="provenance checksum"):
        publisher.verify_bundle(arm.folder, args, 2, image_only=True)
    with pytest.raises(ValueError, match="reviewed release evidence"):
        publisher.verify_bundle(
            arm.folder, args, 3, image_only=True, provenance_sha=arm.provenance_sha
        )
    assert (
        publisher.verify_bundle(
            arm.folder, args, 2, image_only=True, provenance_sha=arm.provenance_sha
        )
        == arm.proof
    )
    (arm.folder / ARTIFACT).write_bytes(b"corrupt archive")
    with pytest.raises(ValueError, match="artifact checksums"):
        publisher.verify_bundle(
            arm.folder, args, 2, image_only=True, provenance_sha=arm.provenance_sha
        )


def test_arm_wrong_archive_label_refused_before_docker_load(
    publisher: ModuleType, tmp_path: Path
) -> None:
    arm = native_bundle(tmp_path, "arm64", wrong_label=True)
    with pytest.raises(ValueError, match="candidate archive labels"):
        publisher.approved_image(arm.folder, arm.proof, "linux/arm64")


def test_ghcr_cli_does_not_allow_amd64_only(
    publisher: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def no_approval(*_args: Any) -> None:
        pytest.fail("the AMD64-only command must stop before approval")

    monkeypatch.setattr(publisher, "approved", no_approval)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "release_publish.py",
            "ghcr",
            "--sha",
            SHA,
            "--version",
            VERSION,
            "--tag",
            f"v{VERSION}",
            "--ci-run",
            "42",
            "--bundle",
            str(tmp_path),
        ],
    )
    with pytest.raises(SystemExit, match="1"):
        publisher.main()
    assert "ARM64 bundle" in capsys.readouterr().err


@pytest.mark.parametrize("status", [201, 401, 412])
def test_oci_put_uses_scoped_conditional_request(
    publisher: ModuleType, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    payload = b'{"fixture":true}'

    class Part(io.BytesIO):
        status = 201
        headers = {"Docker-Content-Digest": content_digest(payload)}

    class Registry:
        def open(self, request: Request, *, timeout: int) -> io.BytesIO:
            if request.full_url.startswith("https://ghcr.io/token?"):
                assert timeout == 15
                return io.BytesIO(b'{"token":"fixture"}')
            assert request.full_url == f"https://ghcr.io/v2/{REPO}/manifests/{VERSION}"
            assert request.method == "PUT"
            assert request.get_header("Content-type") == publisher.INDEX_MEDIA
            assert request.get_header("If-none-match") == "*"
            assert request.get_header("Authorization") == "Bearer fixture"
            assert request.data == payload
            assert timeout == 30
            if status == 201:
                return Part()
            raise HTTPError(request.full_url, status, "fixture", Message(), io.BytesIO(b"{}"))

    monkeypatch.setattr(publisher, "HTTP", Registry())
    registry = publisher.ImageRegistry("fixture")
    if status == 401:
        with pytest.raises(ValueError, match="GHCR refused"):
            registry.put_index(VERSION, payload)
    else:
        registry.put_index(VERSION, payload)
