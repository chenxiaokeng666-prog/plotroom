"""Check the immutable evidence required by the manual Release Please modes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, cast
from urllib.error import HTTPError
from urllib.request import Request

import release_candidate as candidate
import release_publish as publish


def optional_resource(resource: str, token: str) -> Any:
    request = Request(
        f"https://api.github.com/repos/{candidate.REPO}/{resource}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    try:
        with publish.HTTP.open(request, timeout=15) as response:
            return json.load(response)
    except HTTPError as exc:
        if exc.code == 404:
            exc.close()
            return None
        raise


def exact_release(tag: str, token: str) -> dict[str, Any] | None:
    # The release-by-tag endpoint only promises published releases. An
    # authenticated list also exposes drafts that could conflict with the write.
    match = None
    page = 1
    while True:
        releases = optional_resource(f"releases?per_page=100&page={page}", token)
        if not isinstance(releases, list):
            raise ValueError("could not list GitHub releases, including drafts")
        records = cast(list[dict[str, Any]], releases)
        for release in records:
            if release["tag_name"] != tag:
                continue
            if match is not None:
                raise ValueError("multiple GitHub releases claim the approved tag")
            match = release
        if len(records) < 100:
            return match
        page += 1


def release_state(
    source: Path, args: argparse.Namespace, token: str
) -> tuple[str, int | None, str | None]:
    tagged = optional_resource(f"git/ref/tags/{args.tag}", token)
    released = exact_release(args.tag, token)
    if tagged is None:
        if released is not None:
            raise ValueError("a release exists without its reviewed tag")
        return "missing", None, None
    if tagged.get("ref") != f"refs/tags/{args.tag}":
        raise ValueError("the exact release tag was not found")
    target = tagged["object"]
    if target["type"] == "tag" and re.fullmatch("[0-9a-f]{40}", target["sha"]):
        annotated = candidate.github(source, f"git/tags/{target['sha']}")
        if annotated.get("sha") != target["sha"] or annotated.get("tag") != args.tag:
            raise ValueError("the annotated release tag does not match")
        target = annotated["object"]
    if target.get("type") != "commit" or target.get("sha") != args.sha:
        raise ValueError("the existing release tag points to a different commit")
    if released is None:
        return "tag-only", None, None
    notes = released.get("body")
    if (
        released.get("tag_name") != args.tag
        or released.get("draft") is not False
        or released.get("prerelease") is not False
        or type(released.get("id")) is not int
        or released["id"] <= 0
        or not isinstance(notes, str)
    ):
        raise ValueError("the existing GitHub release does not match the reviewed stable release")
    return "released", released["id"], hashlib.sha256(notes.encode("utf-8")).hexdigest()


def reviewed_merge(source: Path, args: argparse.Namespace) -> set[str]:
    if not re.fullmatch("[1-9][0-9]*", args.release_pr or ""):
        raise ValueError("provide the reviewed merged release PR number")
    pull = candidate.github(source, f"pulls/{args.release_pr}")
    head = pull["head"]
    base = pull["base"]
    labels = {label["name"] for label in pull["labels"]}
    if (
        str(pull["number"]) != args.release_pr
        or not pull["merged"]
        or pull["merge_commit_sha"] != args.sha
        or base["ref"] != "main"
        or base["repo"]["full_name"] != candidate.REPO
        or head["repo"]["full_name"] != candidate.REPO
        or head["ref"] != "release-please--branches--main--components--plotroom"
    ):
        raise ValueError("the reviewed PR is not the Release Please merge at this SHA")
    return labels


def gate(args: argparse.Namespace, token: str) -> dict[str, Any]:
    source = Path.cwd()
    publish.owner_dispatch(args.sha, os.environ)
    if not re.fullmatch("[0-9a-f]{40}", args.sha) or not re.fullmatch("[1-9][0-9]*", args.ci_run):
        raise ValueError("provide a full reviewed SHA and main push CI run")
    configuration = json.loads((source / "release-please-config.json").read_text())
    if (
        set(configuration["packages"]) != {"."}
        or configuration.get("separate-pull-requests") is not True
    ):
        raise ValueError("release modes require one separate root package PR")
    if args.command == "propose":
        candidate.check_version(source, args.version)
        return {"attempt": candidate.prove(source, args.sha, args.ci_run)}
    publish.dispatch_context(args, os.environ)
    candidate.check_version(source, args.version)
    labels = reviewed_merge(source, args)
    state, release_id, release_body_sha256 = release_state(source, args, token)
    pending = "autorelease: pending" in labels
    tagged = "autorelease: tagged" in labels
    if state != "released" and not pending:
        raise ValueError("creating the release requires a pending reviewed Release Please PR")
    if args.command == "receipt" and state != "released":
        raise ValueError("GitHub has not verified a release and tag at the reviewed SHA")
    return {
        "state": state,
        "release_id": release_id,
        "release_body_sha256": release_body_sha256,
        "pending": pending,
        "tagged": tagged,
        "attempt": candidate.prove(source, args.sha, args.ci_run),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["propose", "finalize", "receipt"])
    parser.add_argument("--sha", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--ci-run", required=True)
    parser.add_argument("--tag")
    parser.add_argument("--release-pr")
    args = parser.parse_args()
    try:
        print(json.dumps(gate(args, os.environ["GH_TOKEN"])))
    except (
        KeyError,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        parser.exit(1, f"Release Please evidence refused: {exc}\n")


if __name__ == "__main__":
    main()
