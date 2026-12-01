"""Read net file changes for a pinned pull head and default branch tip."""

from datetime import datetime
from urllib.parse import quote

import httpx

from plotroom.adapters.github.ci import comparison_paths
from plotroom.adapters.github.read import GitHubReadClient, Row, obj, rows, string
from plotroom.core.events import format_time
from plotroom.core.github import PullRequest
from plotroom.core.github_projection import UNREADABLE, GitHubResource
from plotroom.core.merge_overlap import full_sha

FILES_PER_PAGE = 300
MAX_FILE_PAGES = 10
# A comparison that fails the same way until the PR head or the main tip changes.
STANDING_CAUSES = frozenset({"files_cap", "not_ahead"})


class ComparisonUnreadable(Exception):
    """GitHub served the comparison but it cannot be read to a verdict."""

    def __init__(self, cause: str) -> None:
        super().__init__(cause)
        self.cause = cause


def _unreadable(cause: str, head_sha: str, main_tip: str) -> GitHubResource:
    return GitHubResource(
        (),
        complete=False,
        attributes={UNREADABLE: cause, "head_sha": head_sha, "main_tip": main_tip},
    )


async def _compare(
    api: GitHubReadClient,
    client: httpx.AsyncClient,
    token: str,
    base: str,
    head: str,
    page: int = 1,
) -> Row:
    # GitHub pages the file list in groups of 300 through `page`; `per_page` only sizes the
    # commit list, so it stays small.
    comparison = obj(
        await api.get(client, token, f"/compare/{base}...{head}", {"page": page, "per_page": 1})
    )
    # Later pages are held to the first page's identity by the caller.
    if page == 1 and obj(comparison["base_commit"])["sha"] != base:
        raise ValueError("GitHub returned a different comparison base")
    return comparison


def _identity(comparison: Row) -> tuple[str, str]:
    return (
        string(obj(comparison["merge_base_commit"])["sha"]),
        string(obj(comparison["base_commit"])["sha"]),
    )


async def _net_paths(
    api: GitHubReadClient, client: httpx.AsyncClient, token: str, base: str, head: str
) -> list[str]:
    first = await _compare(api, client, token, base, head)
    if first["status"] != "ahead":
        raise ComparisonUnreadable("not_ahead")
    identity = _identity(first)
    if identity[0] != base:
        raise ValueError("incomplete comparison files")
    files = rows(first["files"])
    last = len(files)
    page = 1
    # A full page may have more behind it; a short or empty one is the last.
    while last >= FILES_PER_PAGE:
        if page == MAX_FILE_PAGES:
            raise ComparisonUnreadable("files_cap")
        page += 1
        more = await _compare(api, client, token, base, head, page)
        if _identity(more) != identity:
            raise ComparisonUnreadable("moved")
        batch = rows(more["files"])
        files.extend(batch)
        last = len(batch)
    return sorted(comparison_paths(files))


async def fetch_pull_comparison(
    api: GitHubReadClient,
    client: httpx.AsyncClient,
    token: str,
    pr: PullRequest,
    main_branch: str,
    main_tip: str,
    previous: GitHubResource | None = None,
) -> GitHubResource:
    if (
        not full_sha(pr.head_sha)
        or not full_sha(main_tip)
        or pr.head_repository is None
        or pr.state != "open"
    ):
        return GitHubResource((), complete=False)
    pinned = previous.attributes if previous is not None and previous.complete else {}
    if previous is not None and not previous.complete:
        standing = previous.attributes.get(UNREADABLE)
        if (
            standing in STANDING_CAUSES
            and previous.attributes.get("head_sha") == pr.head_sha
            and previous.attributes.get("main_tip") == main_tip
        ):
            # Reading again cannot change the answer until the head or the main tip moves.
            return _unreadable(standing, pr.head_sha, main_tip)
    if pinned.get("head_sha") != pr.head_sha or pinned.get("main_tip") != main_tip:
        try:
            pinned = await _file_pair(api, client, token, pr.head_sha, main_tip)
        except ComparisonUnreadable as exc:
            return _unreadable(exc.cause, pr.head_sha, main_tip)
    # A comparison is immutable, but the refs that make it relevant can move
    # while GitHub serves it. Confirm both and the PR's current base target.
    current = obj(await api.get(client, token, f"/pulls/{pr.number}"))
    head, base = obj(current["head"]), obj(current["base"])
    branch = obj(await api.get(client, token, f"/branches/{quote(main_branch, safe='')}"))
    if (
        current["state"] != "open"
        or head["sha"] != pr.head_sha
        or head["ref"] != pr.branch
        or string(obj(head["repo"])["full_name"]).lower() != pr.head_repository.lower()
        or format_time(datetime.fromisoformat(string(current["updated_at"]))) != pr.updated_at
        or base["ref"] != main_branch
        or string(obj(base["repo"])["full_name"]).lower() != api.repository.lower()
        or obj(branch["commit"])["sha"] != main_tip
    ):
        return _unreadable("moved", pr.head_sha, main_tip)
    return GitHubResource(
        (),
        attributes={
            "merge_base": pinned["merge_base"],
            "pull_paths": pinned["pull_paths"],
            "main_paths": pinned["main_paths"],
            "pull_version": pr.version,
            "pull_updated_at": pr.updated_at,
            "head_sha": pr.head_sha,
            "main_tip": main_tip,
            "branch": main_branch,
        },
    )


async def _file_pair(
    api: GitHubReadClient, client: httpx.AsyncClient, token: str, pr_head: str, main_tip: str
) -> Row:
    if pr_head == main_tip:
        return {"merge_base": main_tip, "pull_paths": [], "main_paths": []}
    compared = await _compare(api, client, token, pr_head, main_tip)
    merge_base = string(obj(compared["merge_base_commit"])["sha"])
    if not full_sha(merge_base):
        raise ValueError("GitHub returned an invalid merge base")

    async def paths(head: str) -> list[str]:
        if head == merge_base:
            return []
        return await _net_paths(api, client, token, merge_base, head)

    return {
        "merge_base": merge_base,
        "pull_paths": await paths(pr_head),
        "main_paths": await paths(main_tip),
    }
