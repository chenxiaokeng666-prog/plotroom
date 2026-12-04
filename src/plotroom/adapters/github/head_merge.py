"""Decide whether a new pull request head only merges the default branch into the old one."""

from urllib.parse import quote

import httpx

from plotroom.adapters.github.pull_comparison import FILE_LIMIT, compare_commits
from plotroom.adapters.github.read import GitHubReadClient, Row, obj, rows, string
from plotroom.core.github import valid_git_sha


async def only_merges_default_branch(
    api: GitHubReadClient, client: httpx.AsyncClient, token: str, before: str, after: str
) -> bool:
    """True when ``after`` is a merge of a default branch commit on ``before`` and adds nothing.

    False covers both any other change and a comparison that cannot show there is none. Read
    failures raise. In a file both sides touched, changed lines are compared, not their places,
    and file modes are not compared.
    """
    if not valid_git_sha(before) or not valid_git_sha(after):
        return False
    commit = obj(await api.get(client, token, f"/git/commits/{after}"))
    parents = [string(parent["sha"]) for parent in rows(commit["parents"])]
    # An update-behind merge has the old head as first parent and the main commit as second.
    if len(parents) != 2 or parents[0] != before or not valid_git_sha(parents[1]):
        return False
    merged = parents[1]
    metadata = obj(await api.get(client, token, ""))
    default_branch = quote(string(metadata["default_branch"]), safe="")
    contained = await compare_commits(api, client, token, merged, default_branch)
    if (
        contained["status"] not in ("ahead", "identical")
        or obj(contained["merge_base_commit"])["sha"] != merged
    ):
        return False
    pull_files = await _files(api, client, token, merged, before)
    main_files = await _files(api, client, token, before, merged)
    new_files = await _files(api, client, token, merged, after)
    if pull_files is None or main_files is None or new_files is None:
        return False
    return _adds_nothing(pull_files, main_files, new_files)


async def _files(
    api: GitHubReadClient, client: httpx.AsyncClient, token: str, base: str, head: str
) -> dict[str, Row] | None:
    """The files ``head`` changes since its merge base with ``base``; None when capped."""
    files = rows((await compare_commits(api, client, token, base, head))["files"])
    # A full list may be truncated, and exactly 300 cannot be told from more.
    if len(files) >= FILE_LIMIT:
        return None
    return {string(row["filename"]): row for row in files}


def _adds_nothing(
    pull_files: dict[str, Row], main_files: dict[str, Row], new_files: dict[str, Row]
) -> bool:
    # A change both sides made alike is already in the merged commit, so the new head shows none.
    pull_files = {
        name: row for name, row in pull_files.items() if not _same_change(row, main_files.get(name))
    }
    if new_files.keys() != pull_files.keys():
        return False
    renamed_by_main = {
        string(row["previous_filename"])
        for row in main_files.values()
        if row["status"] == "renamed"
    }
    main_paths = main_files.keys() | renamed_by_main
    for name, old in pull_files.items():
        new = new_files[name]
        paths = {name, old.get("previous_filename")} - {None}
        if paths & renamed_by_main:
            return False
        if new["status"] != old["status"] or new.get("previous_filename") != old.get(
            "previous_filename"
        ):
            return False
        if not paths & main_paths:
            if string(new["sha"]) != string(old["sha"]):
                return False
        elif (lines := _changed_lines(old)) is None or lines != _changed_lines(new):
            return False
    return True


def _same_change(ours: Row, theirs: Row | None) -> bool:
    """Whether both sides added, modified or removed a file to the same blob."""
    return (
        theirs is not None
        and ours["status"] in ("added", "modified", "removed")
        and (ours["status"], string(ours["sha"])) == (theirs["status"], string(theirs["sha"]))
    )


def _changed_lines(row: Row) -> list[str] | None:
    """A file's added and removed lines, in order; None when GitHub sent no patch."""
    patch = row.get("patch")
    if patch is None:
        return None
    return [line for line in string(patch).split("\n") if line.startswith(("+", "-", "\\"))]
