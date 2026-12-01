"""Fixture checks for the Merge gate script and its rerun helper."""

import contextlib
import importlib
import sys
import urllib.error
from collections.abc import Mapping
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
KODY = 5822892
OTHER_APP = 15368
A, B, C = "a" * 40, "b" * 40, "c" * 40
BASE = "0" * 40


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(sys, "path", [str(ROOT / "scripts"), *sys.path])
    return importlib.import_module("merge_gate")


@pytest.fixture
def rerun(monkeypatch: pytest.MonkeyPatch, gate: Any) -> Any:
    del gate
    return importlib.import_module("merge_gate_rerun")


def run(
    status: str = "COMPLETED",
    conclusion: str | None = "SUCCESS",
    name: str = "Kody Code Review",
) -> dict[str, Any]:
    return {"name": name, "status": status, "conclusion": conclusion}


def suite(runs: list[dict[str, Any]], app: int = KODY, more: bool = False) -> dict[str, Any]:
    return {
        "app": {"databaseId": app},
        "checkRuns": {"pageInfo": {"hasNextPage": more}, "nodes": runs},
    }


def commit(oid: str, suites: list[dict[str, Any]], more: bool = False) -> dict[str, Any]:
    return {
        "commit": {
            "oid": oid,
            "checkSuites": {"pageInfo": {"hasNextPage": more}, "nodes": suites},
        }
    }


def payload(
    nodes: list[dict[str, Any]], pr: int = 7, next_cursor: str | None = None, head: str = C
) -> Any:
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "number": pr,
                    "baseRefOid": BASE,
                    "headRefOid": head,
                    "commits": {
                        "pageInfo": {
                            "hasNextPage": next_cursor is not None,
                            "endCursor": next_cursor,
                        },
                        "nodes": nodes,
                    },
                }
            }
        }
    }


def files(*names: str) -> list[dict[str, str]]:
    return [{"filename": name} for name in names]


def hold_page(*pulls: dict[str, Any], more: bool = False) -> dict[str, Any]:
    return {
        "data": {
            "repository": {
                "pullRequests": {"pageInfo": {"hasNextPage": more}, "nodes": list(pulls)}
            }
        }
    }


class Fake:
    """GraphQL pages in order plus REST answers by path prefix; records calls."""

    def __init__(self, pages: list[Any], rest: Mapping[str, Any] | None = None) -> None:
        self.pages = list(pages)
        self.rest_answers = dict(rest or {})
        self.queries: list[Mapping[str, Any]] = []
        self.paths: list[str] = []
        self.head = C
        self.hold_queries: list[Mapping[str, Any]] = []
        self.hold: Any = hold_page()
        self.release_runs: list[dict[str, Any]] = []

    def graphql(self, query: str, variables: Mapping[str, Any]) -> Any:
        if "pullRequests(" in query:  # the release hold's read: no pending release by default
            self.hold_queries.append(variables)
            return self.hold
        self.queries.append(variables)
        page = self.pages.pop(0)
        with contextlib.suppress(KeyError, TypeError):
            self.head = page["data"]["repository"]["pullRequest"]["headRefOid"]
        return page

    def rest(self, path: str) -> Any:
        self.paths.append(path)
        route = path.split("?")[0]
        if route == RELEASE_RUNS and route not in self.rest_answers:
            status = path.split("status=")[1].split("&")[0]  # GitHub filters by status itself
            return {"workflow_runs": [r for r in self.release_runs if r["status"] == status]}
        if route == "/repos/o/r/pulls/7" and route not in self.rest_answers:
            return {"head": {"sha": self.head}, "base": {"sha": BASE}}
        answer = self.rest_answers[route]
        if isinstance(answer, Exception):
            raise answer
        return answer


PR_FILES = "/repos/o/r/pulls/7/files"
RELEASE_RUNS = "/repos/o/r/actions/workflows/release.yml/runs"


def judge(gate: Any, fake: Fake, pr: int = 7) -> list[str]:
    return gate.evaluate(fake.graphql, fake.rest, "o", "r", pr)


def compare(oid: str) -> str:
    return f"/repos/o/r/compare/{BASE}...{oid}"


def test_reviewed_commit_among_later_unreviewed_ones_passes(gate: Any) -> None:
    fake = Fake(
        [
            payload(
                [
                    commit(A, [suite([run()])]),
                    commit(B, []),
                    commit(C, [suite([run(status="IN_PROGRESS", conclusion=None)])]),
                ]
            )
        ],
        {PR_FILES: files("src/x.py"), compare(A): {"files": files("src/x.py")}},
    )
    assert judge(gate, fake) == []
    assert fake.queries[0]["check"] == "Kody Code Review"


def test_neutral_conclusion_counts(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run(conclusion="NEUTRAL")])])], head=A)],
        {PR_FILES: files("docs/x.md")},
    )
    assert judge(gate, fake) == []


def test_no_reviewed_commit_fails_without_reading_files(gate: Any) -> None:
    fake = Fake([payload([commit(A, []), commit(B, [suite([])])])])
    reasons = judge(gate, fake)
    assert len(reasons) == 1
    assert "wait for Kody" in reasons[0]
    assert not [path for path in fake.paths if "/files" in path]


@pytest.mark.parametrize(
    "bad",
    [
        run(conclusion="SKIPPED"),
        run(conclusion="FAILURE"),
        run(conclusion="CANCELLED"),
        run(conclusion="ACTION_REQUIRED"),
        run(status="QUEUED", conclusion=None),
        run(name="Other review"),
    ],
)
def test_skipped_failed_or_unfinished_runs_do_not_count(gate: Any, bad: dict[str, Any]) -> None:
    assert judge(gate, Fake([payload([commit(A, [suite([bad])])])])) != []


def test_a_refusal_names_the_kody_runs_it_saw(gate: Any) -> None:
    fake = Fake([payload([commit(A, [suite([run(conclusion="SKIPPED")], app=OTHER_APP)])])])
    (reason,) = judge(gate, fake)
    assert f"aaaaaaa app={OTHER_APP} COMPLETED/SKIPPED" in reason


def test_a_run_whose_app_the_token_cannot_see_counts_by_name(gate: Any) -> None:
    hidden = {"app": None, "checkRuns": {"pageInfo": {"hasNextPage": False}, "nodes": [run()]}}
    assert (
        judge(gate, Fake([payload([commit(A, [hidden])], head=A)], {PR_FILES: files("docs/a.md")}))
        == []
    )


def test_check_run_from_another_app_does_not_count(gate: Any) -> None:
    fake = Fake([payload([commit(A, [suite([run()], app=OTHER_APP)])])])
    assert judge(gate, fake) != []


def test_ticket_tree_only_review_with_code_in_final_diff_fails(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])]), commit(B, [])])],
        {
            PR_FILES: files("_bmad-output/t.md", "src/x.py"),
            compare(A): {"files": files("_bmad-output/t.md", "_bmad-output/u.md")},
        },
    )
    reasons = judge(gate, fake)
    assert len(reasons) == 1
    assert "no changes outside _bmad-output/" in reasons[0]


def test_review_of_a_ticket_commit_covers_the_code_before_it(gate: Any) -> None:
    # The shape of the PR that motivated the gate: code commits, then a ticket-only commit that
    # carried Kody's one review (the opening head), then later pushes.
    fake = Fake(
        [payload([commit(A, []), commit(B, [suite([run()])]), commit(C, [])])],
        {
            PR_FILES: files("src/x.py", "_bmad-output/t.md"),
            compare(B): {"files": files("src/x.py", "_bmad-output/t.md")},
        },
    )
    assert judge(gate, fake) == []
    assert any(p.startswith(compare(B)) for p in fake.paths)


def test_newest_reviewed_commit_is_compared_first_and_any_with_code_passes(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])]), commit(B, [suite([run()])]), commit(C, [])])],
        {
            PR_FILES: files("src/x.py"),
            compare(A): {"files": files("_bmad-output/a.md")},
            compare(B): {"files": files("_bmad-output/a.md", "src/x.py")},
        },
    )
    assert judge(gate, fake) == []
    assert not any(p.startswith(compare(A)) for p in fake.paths)


def test_docs_outside_the_ticket_tree_count_as_code(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])]), commit(B, [])])],
        {PR_FILES: files("docs/a.md"), compare(A): {"files": files("_bmad-output/t.md")}},
    )
    assert judge(gate, fake) != []


def test_ticket_only_pr_needs_no_code_review(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])])], head=A)],
        {PR_FILES: files("_bmad-output/t.md", "_bmad-output/u.md")},
    )
    assert judge(gate, fake) == []
    assert not any("/compare/" in p for p in fake.paths)


def test_head_reviewed_with_code_needs_no_compare(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])])], head=A)],
        {PR_FILES: files("src/x.py")},
    )
    assert judge(gate, fake) == []
    assert not any("/compare/" in p for p in fake.paths)


def test_a_rename_out_of_code_into_the_ticket_tree_is_code(gate: Any) -> None:
    moved = [{"filename": "_bmad-output/x.py", "previous_filename": "src/x.py"}]
    fake = Fake(
        [payload([commit(A, [suite([run()])]), commit(B, [])])],
        {PR_FILES: moved, compare(A): {"files": moved}},
    )
    assert judge(gate, fake) == []


def test_a_300_file_comparison_without_code_fails_closed(gate: Any) -> None:
    ticket = files(*[f"_bmad-output/{i}.md" for i in range(300)])
    fake = Fake(
        [payload([commit(A, [suite([run()])]), commit(B, [])])],
        {PR_FILES: files("src/x.py"), compare(A): {"files": ticket}},
    )
    with pytest.raises(gate.GateError):
        judge(gate, fake)


@pytest.mark.parametrize("count", [100, 150, 299])
def test_a_comparison_of_100_to_299_files_is_read_once_from_the_first_page(
    gate: Any, count: int
) -> None:
    listed = files(*[f"_bmad-output/{i}.md" for i in range(count - 1)], "src/x.py")
    ticket_only = files(*[f"_bmad-output/{i}.md" for i in range(count)])
    base_pages = [payload([commit(A, [suite([run()])]), commit(B, [])])]
    fake = Fake(base_pages, {PR_FILES: files("src/x.py"), compare(A): {"files": listed}})
    assert judge(gate, fake) == []
    assert [p for p in fake.paths if "/compare/" in p] == [f"{compare(A)}?per_page=1"]
    refused = Fake(
        [payload([commit(A, [suite([run()])]), commit(B, [])])],
        {PR_FILES: files("src/x.py"), compare(A): {"files": ticket_only}},
    )
    reasons = judge(gate, refused)
    assert len(reasons) == 1
    assert "no changes outside _bmad-output/" in reasons[0]
    assert [p for p in refused.paths if "/compare/" in p] == [f"{compare(A)}?per_page=1"]


def test_unreadable_comparison_fails_closed_unless_another_shows_code(gate: Any) -> None:
    boom = {PR_FILES: files("src/x.py"), compare(A): {"nofiles": 1}}
    pages = [payload([commit(A, [suite([run()])]), commit(B, [suite([run()])]), commit(C, [])])]
    with pytest.raises(gate.GateError):
        judge(gate, Fake(pages, {**boom, compare(B): {"files": files("_bmad-output/t.md")}}))
    assert judge(gate, Fake(list(pages), {**boom, compare(B): {"files": files("src/x.py")}})) == []


def test_a_head_that_moved_while_reading_fails_closed(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])])], head=A)],
        {
            PR_FILES: files("src/x.py"),
            "/repos/o/r/pulls/7": {"head": {"sha": B}, "base": {"sha": BASE}},
        },
    )
    with pytest.raises(gate.GateError, match="moved"):
        judge(gate, fake)


def test_a_run_for_an_older_head_does_not_report_on_the_newer_one(gate: Any) -> None:
    fake = Fake([payload([commit(A, [suite([run()])])], head=A)], {PR_FILES: files("docs/a.md")})
    with pytest.raises(gate.GateError, match="not"):
        gate.evaluate(fake.graphql, fake.rest, "o", "r", 7, expected_head=B)
    again = Fake([payload([commit(A, [suite([run()])])], head=A)], {PR_FILES: files("docs/a.md")})
    assert gate.evaluate(again.graphql, again.rest, "o", "r", 7, expected_head=A) == []


def test_commit_pages_are_followed(gate: Any) -> None:
    fake = Fake(
        [
            payload([commit(A, [])], next_cursor="cur"),
            payload([commit(B, [suite([run()])])], head=B),
        ],
        {PR_FILES: files("docs/a.md")},
    )
    assert judge(gate, fake) == []
    assert [q["after"] for q in fake.queries] == [None, "cur"]


def test_final_file_pages_are_followed(gate: Any) -> None:
    pages = {1: files(*[f"_bmad-output/{i}.md" for i in range(100)]), 2: files("src/x.py")}

    class Paged(Fake):
        def rest(self, path: str) -> Any:
            if path.startswith(PR_FILES):
                self.paths.append(path)
                return pages[int(path.rsplit("page=", 1)[1])]
            return super().rest(path)

    fake = Paged(
        [payload([commit(A, [suite([run()])])], head=A)],
        {},
    )
    assert judge(gate, fake) == []
    assert len([p for p in fake.paths if p.startswith(PR_FILES)]) == 2


@pytest.mark.parametrize(
    "pages",
    [
        [payload([commit(A, [suite([run()])], more=True)])],
        [payload([commit(A, [suite([run()], more=True)])])],
        [payload([])],
        [payload([commit(A, [suite([run()])])], pr=8)],
        [{"data": {"repository": None}}],
        [{"data": None}],
        [{"data": {"repository": {"pullRequest": {"number": 7}}}}],
    ],
)
def test_truncated_or_malformed_answers_fail_closed(gate: Any, pages: list[Any]) -> None:
    with pytest.raises(gate.GateError):
        judge(gate, Fake(pages, {PR_FILES: files("docs/a.md")}))


def test_file_listing_errors_fail_closed(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])])])],
        {PR_FILES: gate.GateError("boom")},
    )
    with pytest.raises(gate.GateError):
        judge(gate, fake)


def stub_client(gate: Any, monkeypatch: pytest.MonkeyPatch, fake: Fake) -> None:
    def stub(*_args: Any) -> tuple[Any, Any]:
        return fake.graphql, fake.rest

    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(gate, "client", stub)


RP_BRANCH = "release-please--branches--main--components--plotroom"
MANIFEST_PATCH = '@@ -1 +1 @@\n-{".":"0.1.1"}\n+{".":"0.1.2"}'
PYPROJECT_PATCH = (
    '@@ -1,6 +1,6 @@\n [project]\n name = "plotroom"\n-version = "0.1.1"\n+version = "0.1.2"\n'
    ' description = "x"\n readme = "README.md"\n license = "MIT"'
)
LOCK_PATCH = (
    '@@ -532,7 +532,7 @@ wheels = [\n \n [[package]]\n name = "plotroom"\n-version = "0.1.1"\n'
    '+version = "0.1.2"\n source = { editable = "." }\n dependencies = ['
)
CHANGELOG_PATCH = (
    "@@ -1,3 +1,5 @@\n # Changelog\n \n+## [0.1.2] (2026-12-01)\n+\n ## [0.1.1]\n-old\n+new"
)


def release_files(**patches: Any) -> list[dict[str, Any]]:
    """The four files of release PR #295 with their real patches; a keyword replaces one patch."""
    given = {
        ".release-please-manifest.json": MANIFEST_PATCH,
        "CHANGELOG.md": CHANGELOG_PATCH,
        "pyproject.toml": PYPROJECT_PATCH,
        "uv.lock": LOCK_PATCH,
    } | {key.replace("__", ".").replace("_", "-"): value for key, value in patches.items()}
    return [{"filename": n, "status": "modified", "patch": given[n]} for n in sorted(given)]


def release_fake(
    gate_files: list[dict[str, Any]] | None = None,
    head_ref: str = RP_BRANCH,
    cross: bool = False,
    base_ref: str = "main",
) -> Fake:
    page = payload([commit(A, [suite([])])], head=A)
    pull = page["data"]["repository"]["pullRequest"]
    pull |= {"headRefName": head_ref, "baseRefName": base_ref, "isCrossRepository": cross}
    return Fake([page], {PR_FILES: release_files() if gate_files is None else gate_files})


def test_release_please_version_bump_passes_without_a_kody_review(gate: Any) -> None:
    # Release PR #295's real shape: four files, no Kody run on any commit.
    assert judge(gate, release_fake()) == []


def test_changelog_may_carry_any_edit(gate: Any) -> None:
    files = release_files(CHANGELOG__md="@@ -1 +1 @@\n-everything\n+rewritten by hand")
    assert judge(gate, release_fake(files)) == []


@pytest.mark.parametrize(
    "variant",
    [
        {"head_ref": "release-please--branches--main"},
        {"head_ref": "feature"},
        {"cross": True},
        {"base_ref": "other"},
    ],
)
def test_release_exemption_needs_the_exact_branch_in_this_repository(
    gate: Any, variant: dict[str, Any]
) -> None:
    reasons = judge(gate, release_fake(**variant))
    assert len(reasons) == 1
    assert "wait for Kody" in reasons[0]


def test_a_version_swap_across_hunks_is_not_a_replacement(gate: Any) -> None:
    split = (
        '@@ -1,3 +1,3 @@\n [project]\n name = "plotroom"\n-version = "0.1.1"\n description = "x"\n'
        '@@ -20,3 +20,3 @@\n [tool.x]\n+version = "0.1.2"\n other = 1'
    )
    reasons = judge(gate, release_fake(release_files(pyproject__toml=split)))
    assert len(reasons) == 1
    assert "wait for Kody" in reasons[0]


def test_release_exemption_needs_all_four_release_files(gate: Any) -> None:
    for kept in (["CHANGELOG.md"], ["CHANGELOG.md", "pyproject.toml"]):
        files = [f for f in release_files() if f["filename"] in kept]
        reasons = judge(gate, release_fake(files))
        assert len(reasons) == 1
        assert "wait for Kody" in reasons[0]


@pytest.mark.parametrize(
    "files",
    [
        [*release_files(), {"filename": "src/x.py", "status": "modified", "patch": "@@ -1 +1 @@"}],
        [*release_files()[:3], {"filename": "uv.lock", "status": "renamed", "patch": LOCK_PATCH}],
        [
            {**f, "previous_filename": "old.md"} if f["filename"] == "CHANGELOG.md" else f
            for f in release_files()
        ],
        [
            {**f, "status": "added"} if f["filename"] == "CHANGELOG.md" else f
            for f in release_files()
        ],
        release_files() + release_files()[:1],
        [],
        release_files(pyproject__toml=PYPROJECT_PATCH.replace("0.1.2", '0.1.2"\n+x = "1')),
        release_files(pyproject__toml=PYPROJECT_PATCH + '\n+evil-dependency = "1"'),
        release_files(pyproject__toml=PYPROJECT_PATCH.replace(' name = "plotroom"', ' name = "x"')),
        release_files(uv__lock=LOCK_PATCH.replace('name = "plotroom"', 'name = "aiosqlite"')),
        release_files(uv__lock=LOCK_PATCH + '\n-sdist = { hash = "sha256:1" }'),
        release_files(uv__lock=LOCK_PATCH.replace("-version", "-sversion")),
        release_files(uv__lock=None),
        release_files(
            **{".release-please-manifest__json": '@@ -1 +1 @@\n-{".":"0.1.1"}\n+{"x":"0.1.2"}'}
        ),
    ],
)
def test_release_exemption_refuses_anything_but_the_version_bump(
    gate: Any, files: list[dict[str, Any]]
) -> None:
    reasons = judge(gate, release_fake(files))
    assert len(reasons) == 1
    assert "wait for Kody" in reasons[0]


def test_release_exemption_fails_closed_on_an_unreadable_file_list(gate: Any) -> None:
    fake = release_fake()
    fake.rest_answers[PR_FILES] = urllib.error.URLError("down")
    with pytest.raises(urllib.error.URLError):
        judge(gate, fake)
    fake = release_fake()
    fake.rest_answers[PR_FILES] = {"message": "not a list"}
    with pytest.raises(gate.GateError):
        judge(gate, fake)


def test_a_long_file_list_is_refused_not_paged(gate: Any) -> None:
    many = [{"filename": f"docs/{i}.md", "status": "modified"} for i in range(150)]
    reasons = judge(gate, release_fake(many))
    assert len(reasons) == 1
    assert "wait for Kody" in reasons[0]


def test_release_exemption_still_checks_that_the_pr_did_not_move(gate: Any) -> None:
    fake = release_fake()
    fake.rest_answers["/repos/o/r/pulls/7"] = {"head": {"sha": B}, "base": {"sha": BASE}}
    with pytest.raises(gate.GateError, match="moved while"):
        judge(gate, fake)


def test_a_kody_reviewed_release_pr_takes_the_normal_path(gate: Any) -> None:
    page = payload([commit(A, [suite([run()])])], head=A)
    fake = Fake([page], {PR_FILES: files("src/x.py")})
    assert judge(gate, fake) == []


def pending_release(
    branch: str = RP_BRANCH, cross: bool = False, number: int = 295
) -> dict[str, Any]:
    return {"number": number, "headRefName": branch, "isCrossRepository": cross}


def reviewed_fake() -> Fake:
    return Fake([payload([commit(A, [suite([run()])])], head=A)], {PR_FILES: files("docs/a.md")})


def test_a_merged_pending_release_holds_every_pr(gate: Any) -> None:
    fake = reviewed_fake()
    fake.hold = hold_page(pending_release())
    reasons = judge(gate, fake)
    assert len(reasons) == 1
    assert "release PR #295" in reasons[0]
    assert fake.hold_queries[0]["labels"] == ["autorelease: pending"]


def test_the_hold_also_stops_an_exempt_release_pr_and_adds_to_kody_refusals(gate: Any) -> None:
    fake = release_fake()
    fake.hold = hold_page(pending_release())
    assert [r for r in judge(gate, fake) if "held" in r]
    unreviewed = Fake([payload([commit(A, [suite([])])])])
    unreviewed.hold = hold_page(pending_release())
    assert len(judge(gate, unreviewed)) == 2


@pytest.mark.parametrize("pull", [pending_release("feature"), pending_release(cross=True)])
def test_only_this_repositorys_release_branch_holds(gate: Any, pull: dict[str, Any]) -> None:
    fake = reviewed_fake()
    fake.hold = hold_page(pull)
    assert judge(gate, fake) == []


def run_row(title: str, status: str, run_id: int = 9) -> dict[str, Any]:
    return {"id": run_id, "status": status, "display_title": title}


@pytest.mark.parametrize("title", ["Release finalize", "Release publish"])
@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting"])
def test_a_live_finalize_or_publish_run_holds_main(gate: Any, title: str, status: str) -> None:
    fake = reviewed_fake()
    fake.release_runs = [run_row(title, status)]
    reasons = judge(gate, fake)
    assert len(reasons) == 1
    assert title in reasons[0]
    assert "event=workflow_dispatch" in next(p for p in fake.paths if "release.yml" in p)


@pytest.mark.parametrize(
    "row",
    [
        run_row("Release finalize", "completed"),
        run_row("Release publish", "completed"),
        run_row("Release preview", "in_progress"),
        run_row("Release propose", "queued"),
        run_row("Release candidate", "in_progress"),
        run_row("Release finalized notes", "in_progress"),
    ],
)
def test_other_or_finished_release_runs_do_not_hold(gate: Any, row: dict[str, Any]) -> None:
    fake = reviewed_fake()
    fake.release_runs = [row]
    assert judge(gate, fake) == []


def test_the_hold_lifts_once_the_release_is_tagged_and_the_run_is_done(gate: Any) -> None:
    fake = reviewed_fake()
    fake.hold = hold_page()  # the label is `tagged`, so the pending query finds nothing
    fake.release_runs = [run_row("Release publish", "completed")]
    assert judge(gate, fake) == []


@pytest.mark.parametrize(
    "bad",
    [
        hold_page(pending_release(), more=True),
        {"data": {"repository": None}},
        {"data": {}},
    ],
)
def test_an_unreadable_hold_fails_closed(gate: Any, bad: Any) -> None:
    fake = reviewed_fake()
    fake.hold = bad
    with pytest.raises(gate.GateError):
        judge(gate, fake)


def test_every_live_status_is_read_and_a_long_listing_fails_closed(gate: Any) -> None:
    fake = reviewed_fake()
    fake.release_runs = [run_row("Release publish", "queued")]
    assert len(judge(gate, fake)) == 1  # the same run seen under every status counts once
    statuses = [p.split("status=")[1].split("&")[0] for p in fake.paths if "release.yml" in p]
    assert statuses == list(gate.LIVE_STATUSES)
    assert statuses[-1] == "in_progress"  # earlier states first: a run moving on is still seen
    fake = reviewed_fake()
    fake.rest_answers[RELEASE_RUNS] = {
        "total_count": 101,
        "workflow_runs": [run_row("x", "queued")],
    }
    with pytest.raises(gate.GateError, match="refusing to guess"):
        judge(gate, fake)


def test_a_bad_release_run_listing_fails_closed(gate: Any) -> None:
    fake = reviewed_fake()
    fake.rest_answers[RELEASE_RUNS] = {"workflow_runs": "nope"}
    with pytest.raises(gate.GateError):
        judge(gate, fake)
    fake = reviewed_fake()
    fake.rest_answers[RELEASE_RUNS] = urllib.error.URLError("down")
    with pytest.raises(urllib.error.URLError):
        judge(gate, fake)


def test_main_prints_an_error_line_per_refusal(
    gate: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub_client(gate, monkeypatch, Fake([payload([commit(A, [])])]))
    assert gate.main(["--repo", "o/r", "--pr", "7"]) == 1
    assert "::error title=Merge gate::no 'Kody Code Review' run" in capsys.readouterr().out


def test_main_fails_closed_on_any_error(
    gate: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Boom(Fake):
        def graphql(self, query: str, variables: Mapping[str, Any]) -> Any:
            raise RuntimeError("API error")

    stub_client(gate, monkeypatch, Boom([]))
    assert gate.main(["--repo", "o/r", "--pr", "7"]) == 1
    assert "could not read the pull request" in capsys.readouterr().out


def test_main_without_token_fails(gate: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert gate.main(["--repo", "o/r", "--pr", "7"]) == 1


def test_main_prints_ok_with_a_reviewed_commit(
    gate: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Fake([payload([commit(A, [suite([run()])])], head=A)], {PR_FILES: files("docs/a.md")})
    stub_client(gate, monkeypatch, fake)
    assert gate.main(["--repo", "o/r", "--pr", "7"]) == 0
    assert capsys.readouterr().out.strip() == "ok"


class Response:
    def __init__(self, body: str) -> None:
        self.body = body

    def __enter__(self) -> Response:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self, *_size: int) -> bytes:
        return self.body.encode()


def test_client_turns_http_errors_into_gate_errors(
    gate: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise urllib.error.HTTPError("u", 502, "bad gateway", Message(), None)

    monkeypatch.setattr(gate.urllib.request, "urlopen", refuse)
    graphql, rest = gate.client("t", "https://api.example.test")
    with pytest.raises(gate.GateError):
        graphql("query", {})
    with pytest.raises(gate.GateError):
        rest("/repos/o/r/pulls/7/files")


@pytest.mark.parametrize(
    "body", ['{"errors": [{"message": "x"}], "data": null}', '{"nodata": 1}', "not json", "[]"]
)
def test_client_rejects_graphql_errors_and_bad_bodies(
    gate: Any, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    def answer(*_args: Any, **_kwargs: Any) -> Response:
        return Response(body)

    monkeypatch.setattr(gate.urllib.request, "urlopen", answer)
    graphql, _rest = gate.client("t", "https://api.example.test")
    with pytest.raises(gate.GateError):
        graphql("query", {})


# The rerun helper -----------------------------------------------------------------------------


def jobs(gate_conclusion: str | None) -> dict[str, Any]:
    return {
        "jobs": [
            {"id": 11, "name": "check (python 3.14)", "conclusion": "failure"},
            {"id": 12, "name": "check (python 3.15)", "conclusion": "success"},
            {"id": 13, "name": "Merge gate", "conclusion": gate_conclusion},
        ]
    }


def ci(status: str = "completed", attempt: int = 1) -> dict[str, Any]:
    return {
        "workflow_runs": [
            {"id": 98, "status": status, "run_attempt": 1, "pull_requests": [{"number": 8}]},
            {"id": 99, "status": status, "run_attempt": attempt, "pull_requests": [{"number": 7}]},
        ]
    }


PULL = {"number": 7, "state": "open", "head": {"sha": A}}
RUNS = "/repos/o/r/actions/workflows/ci.yml/runs"
JOBS = "/repos/o/r/actions/runs/99/jobs"


def decide(rerun: Any, runs: Any, job_list: Any) -> tuple[str, str | None]:
    fake = Fake([], {RUNS: runs, JOBS: job_list})
    return rerun.decide(fake.rest, "o/r", PULL)


def test_rerun_targets_the_failed_gate_job(rerun: Any) -> None:
    message, job = decide(rerun, ci(), jobs("failure"))
    assert job == "13"
    assert "did not pass" in message


@pytest.mark.parametrize(
    ("runs", "job_list"),
    [
        (ci(status="in_progress"), jobs(None)),
        (ci(attempt=5), jobs("failure")),
        (ci(), jobs("success")),
        ({"workflow_runs": []}, jobs("failure")),
    ],
)
def test_rerun_leaves_other_states_alone(rerun: Any, runs: Any, job_list: Any) -> None:
    assert decide(rerun, runs, job_list)[1] is None


def test_rerun_finds_prs_by_commit_and_skips_closed_ones(rerun: Any) -> None:
    fake = Fake(
        [], {f"/repos/o/r/commits/{A}/pulls": [PULL, {**PULL, "number": 8, "state": "closed"}]}
    )
    assert [p["number"] for p in rerun.open_prs(fake.rest, "o/r", None, A, False)] == [7]


def test_rerun_only_posts_when_the_rule_now_passes(
    rerun: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    posted: list[str] = []
    answers = {
        "/repos/o/r/pulls": [PULL],
        RUNS: ci(),
        JOBS: jobs("failure"),
        PR_FILES: files("docs/a.md"),
    }
    fake = Fake([payload([commit(A, [suite([run()])])], head=A)], answers)
    refused = Fake([payload([commit(A, [])], head=A)], answers)

    def wire(chosen: Fake) -> None:
        def stub(*_args: Any) -> tuple[Any, Any]:
            return chosen.graphql, chosen.rest

        monkeypatch.setenv("GITHUB_TOKEN", "t")
        monkeypatch.setattr(rerun, "client", stub)

        def record(_token: str, _url: str, _repo: str, job: str) -> None:
            posted.append(job)

        monkeypatch.setattr(rerun, "post", record)

    wire(refused)
    assert rerun.main(["--repo", "o/r", "--all-open"]) == 0
    assert posted == []
    assert "still refused" in capsys.readouterr().out
    wire(fake)
    assert rerun.main(["--repo", "o/r", "--all-open"]) == 0
    assert posted == ["13"]


def test_rerun_ignores_another_pull_requests_run_with_the_same_head(rerun: Any) -> None:
    only_other = {
        "workflow_runs": [
            {"id": 98, "status": "completed", "run_attempt": 1, "pull_requests": [{"number": 8}]}
        ]
    }
    message, job = decide(rerun, only_other, jobs("failure"))
    assert job is None
    assert "no ci.yml run of this pull request" in message


def test_rerun_all_open_lists_open_prs(rerun: Any) -> None:
    fake = Fake([], {"/repos/o/r/pulls": [PULL, {**PULL, "number": 9, "state": "closed"}]})
    assert [p["number"] for p in rerun.open_prs(fake.rest, "o/r", None, None, True)] == [7]


def test_ci_workflow_adds_a_last_merge_gate_job() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    names = list(workflow["jobs"])
    assert names[-1] == "merge-gate"
    job = workflow["jobs"]["merge-gate"]
    assert job["name"] == "Merge gate"
    assert job["needs"] == ["check"]
    assert "!cancelled()" in job["if"]
    assert job["permissions"] == {
        "actions": "read",
        "contents": "read",
        "pull-requests": "read",
        "checks": "read",
    }
    base, head = job["steps"][0], job["steps"][1]
    assert base["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert head["with"]["path"] == "head"
    run_step = job["steps"][-1]["run"]
    assert "python3 -I" in run_step
    assert "base/scripts/merge_gate.py" in run_step


def test_rerun_workflow_runs_the_default_branch_script_without_pull_request_target() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/merge-gate-rerun.yml").read_text())
    assert set(workflow[True]) == {
        "pull_request",
        "pull_request_review",
        "check_run",
        "workflow_run",
    }
    assert workflow["permissions"]["actions"] == "write"
    # The release run's end lifts the hold, so it re-evaluates open PRs like main's CI does.
    assert workflow[True]["workflow_run"]["workflows"] == ["CI", "Release preview"]
    steps = workflow["jobs"]["rerun"]["steps"]
    assert steps[0]["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert "Kody Code Review" in workflow["jobs"]["rerun"]["if"]


def test_release_run_titles_name_the_modes_the_gate_holds_on(gate: Any) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    assert workflow["name"] == "Release preview"
    title = workflow["run-name"]
    for mode in ("finalize", "publish"):
        assert f"'{mode}'" in title
        assert gate.RELEASE_TITLE.match(f"Release {mode}")
    for mode in ("propose", "candidate", "preview"):
        assert f"'{mode}'" in title
        assert not gate.RELEASE_TITLE.match(f"Release {mode}")
    # finalize is checked before publish: a finalize dispatch also runs the publish jobs.
    assert title.index("'finalize'") < title.index("'publish'")
    assert workflow[True]["workflow_dispatch"]
    assert gate.RELEASE_WORKFLOW == "release.yml"
