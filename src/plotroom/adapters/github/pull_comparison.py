"""Read net file changes for a pinned pull head and default branch tip."""

from datetime import datetime
from urllib.parse import quote

import httpx

from plotroom.adapters.github.ci import comparison_paths
from plotroom.adapters.github.read import GitHubReadClient, GitHubShapeError, Row, obj, rows, string
from plotroom.core.events import format_time
from plotroom.core.github import PullRequest
from plotroom.core.github_projection import UNREADABLE, GitHubResource
from plotroom.core.merge_overlap import full_sha

# GitHub's compare lists at most 300 changed files, on its first page only.
FILE_LIMIT = 300
# GitHub's pull request file list shows at most 3,000 files, 100 a page.
PULL_FILE_LIMIT = 3000
# A comparison that fails the same way until the PR head or the main tip changes.
STANDING_CAUSES = frozenset({"files_cap", "not_ahead", "pull_files_cap"})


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


async def compare_commits(
    api: GitHubReadClient, client: httpx.AsyncClient, token: str, base: str, head: str
) -> Row:
    # `page` and `per_page` page the commits; the file list rides on the first page only.
    comparison = obj(
        await api.get(client, token, f"/compare/{base}...{head}", {"page": 1, "per_page": 1})
    )
    if obj(comparison["base_commit"])["sha"] != base:
        raise ValueError("GitHub returned a different comparison base")
    return comparison


async def _net_comparison(
    api: GitHubReadClient, client: httpx.AsyncClient, token: str, base: str, head: str
) -> tuple[Row, list[str] | None]:
    """The compare from ``base`` to ``head``, and its net paths, or None at the file cap."""
    comparison = await compare_commits(api, client, token, base, head)
    if comparison["status"] != "ahead":
        raise ComparisonUnreadable("not_ahead")
    if obj(comparison["merge_base_commit"])["sha"] != base:
        raise ValueError("incomplete comparison files")
    files = rows(comparison["files"])
    # A full list may be truncated, and exactly 300 cannot be told from more.
    if len(files) >= FILE_LIMIT:
        return comparison, None
    return comparison, sorted(comparison_paths(files))


async def _pull_file_paths(
    api: GitHubReadClient,
    client: httpx.AsyncClient,
    token: str,
    pr: PullRequest,
    capped: Row,
) -> list[str]:
    """A PR's own net changes past the compare's 300 files, from its file list.

    GitHub lists a pull request's files from its own merge base with the base branch. The list
    stands in for the capped compare only when it is the same change: the same head, as many
    commits as the compare from this merge base counts, every path the capped compare listed, and
    as many files as the pull request says it changes. Anything else reads again next time.
    """
    current = obj(await api.get(client, token, f"/pulls/{pr.number}"))
    count, commits = current["changed_files"], current["commits"]
    if type(count) is not int or count < 0 or type(commits) is not int:
        raise GitHubShapeError("invalid PR file or commit count")
    if string(obj(current["head"])["sha"]) != pr.head_sha:
        raise ComparisonUnreadable("moved")
    if commits != capped["total_commits"]:
        raise ComparisonUnreadable("moved")
    if count > PULL_FILE_LIMIT:
        raise ComparisonUnreadable("pull_files_cap")
    listed = [
        row
        async for row in api.pages(
            client, token, f"/pulls/{pr.number}/files", verify_boundaries=True
        )
    ]
    if len(listed) != count or len({string(row["filename"]) for row in listed}) != count:
        raise GitHubShapeError("incomplete PR file list")
    paths = comparison_paths(listed)
    if not comparison_paths(capped["files"]) <= paths:
        raise ComparisonUnreadable("moved")
    return sorted(paths)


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
            pinned = await _file_pair(api, client, token, pr, main_tip)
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
    api: GitHubReadClient, client: httpx.AsyncClient, token: str, pr: PullRequest, main_tip: str
) -> Row:
    pr_head = pr.head_sha
    if pr_head == main_tip:
        return {"merge_base": main_tip, "pull_paths": [], "main_paths": []}
    compared = await compare_commits(api, client, token, pr_head, main_tip)
    merge_base = string(obj(compared["merge_base_commit"])["sha"])
    if not full_sha(merge_base):
        raise ValueError("GitHub returned an invalid merge base")
    # The default branch's side first: at its cap, updating the branch is the remedy whatever the
    # PR's own size, and no PR file list is read for nothing.
    main_paths: list[str] = []
    if main_tip != merge_base:
        _, listed = await _net_comparison(api, client, token, merge_base, main_tip)
        if listed is None:
            raise ComparisonUnreadable("files_cap")
        main_paths = listed
    pull_paths: list[str] = []
    if pr_head != merge_base:
        capped, listed = await _net_comparison(api, client, token, merge_base, pr_head)
        pull_paths = (
            listed if listed is not None else await _pull_file_paths(api, client, token, pr, capped)
        )
    return {"merge_base": merge_base, "pull_paths": pull_paths, "main_paths": main_paths}
