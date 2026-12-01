"""Fixture checks for the Merge gate script and its rerun helper."""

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


def payload(nodes: list[dict[str, Any]], pr: int = 7, next_cursor: str | None = None) -> Any:
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "number": pr,
                    "baseRefOid": BASE,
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


class Fake:
    """GraphQL pages in order plus REST answers by path prefix; records calls."""

    def __init__(self, pages: list[Any], rest: Mapping[str, Any] | None = None) -> None:
        self.pages = list(pages)
        self.rest_answers = dict(rest or {})
        self.queries: list[Mapping[str, Any]] = []
        self.paths: list[str] = []

    def graphql(self, query: str, variables: Mapping[str, Any]) -> Any:
        del query
        self.queries.append(variables)
        return self.pages.pop(0)

    def rest(self, path: str) -> Any:
        self.paths.append(path)
        route = path.split("?")[0]
        answer = self.rest_answers[route]
        if isinstance(answer, Exception):
            raise answer
        return answer


PR_FILES = "/repos/o/r/pulls/7/files"


def judge(gate: Any, fake: Fake) -> Any:
    return gate.evaluate(fake.graphql, fake.rest, "o", "r", 7)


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
        {
            PR_FILES: files("src/x.py"),
            f"/repos/o/r/compare/{BASE}...{A}": {"files": files("src/x.py")},
        },
    )
    verdict = judge(gate, fake)
    assert verdict.passed
    assert "aaaaaaa" in verdict.reason
    assert fake.queries[0]["check"] == "Kody Code Review"


def test_neutral_conclusion_counts(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run(conclusion="NEUTRAL")])])])],
        {PR_FILES: files("docs/x.md")},
    )
    assert judge(gate, fake).passed


def test_no_reviewed_commit_fails_without_reading_files(gate: Any) -> None:
    fake = Fake([payload([commit(A, []), commit(B, [suite([])])])])
    verdict = judge(gate, fake)
    assert not verdict.passed
    assert "no commit" in verdict.reason
    assert fake.paths == []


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
    fake = Fake([payload([commit(A, [suite([bad])])])])
    assert not judge(gate, fake).passed


def test_check_run_from_another_app_does_not_count(gate: Any) -> None:
    fake = Fake([payload([commit(A, [suite([run()], app=OTHER_APP)])])])
    assert not judge(gate, fake).passed


def test_ticket_tree_only_review_with_code_in_final_diff_fails(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])]), commit(B, [])])],
        {
            PR_FILES: files("_bmad-output/t.md", "src/x.py"),
            f"/repos/o/r/compare/{BASE}...{A}": {
                "files": files("_bmad-output/t.md", "docs/a.md", "R.md")
            },
        },
    )
    verdict = judge(gate, fake)
    assert not verdict.passed
    assert "held only the ticket tree or docs" in verdict.reason


def test_review_of_a_docs_commit_covers_the_code_before_it(gate: Any) -> None:
    # The shape of the PR that motivated the gate: code commits, then a docs-only commit that
    # carried Kody's one review (the opening head), then later pushes.
    fake = Fake(
        [payload([commit(A, []), commit(B, [suite([run()])]), commit(C, [])])],
        {
            PR_FILES: files("src/x.py", "docs/a.md"),
            f"/repos/o/r/compare/{BASE}...{B}": {"files": files("src/x.py", "docs/a.md")},
        },
    )
    assert judge(gate, fake).passed
    assert fake.paths[-1].startswith(f"/repos/o/r/compare/{BASE}...{B}")


def test_any_reviewed_commit_touching_code_satisfies_the_guard(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])]), commit(B, [suite([run()])])])],
        {
            PR_FILES: files("src/x.py"),
            f"/repos/o/r/compare/{BASE}...{A}": {"files": files("docs/a.md")},
            f"/repos/o/r/compare/{BASE}...{B}": {"files": files("docs/a.md", "src/x.py")},
        },
    )
    assert judge(gate, fake).passed


def test_docs_only_pr_needs_no_code_review(gate: Any) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])])])],
        {PR_FILES: files("_bmad-output/t.md", "docs/a.md", "CHANGELOG.md")},
    )
    assert judge(gate, fake).passed
    assert not any("/commits/" in p for p in fake.paths)


def test_commit_pages_are_followed(gate: Any) -> None:
    fake = Fake(
        [
            payload([commit(A, [])], next_cursor="cur"),
            payload([commit(B, [suite([run()])])]),
        ],
        {PR_FILES: files("docs/a.md")},
    )
    assert judge(gate, fake).passed
    assert [q["after"] for q in fake.queries] == [None, "cur"]


@pytest.mark.parametrize(
    "pages",
    [
        [payload([commit(A, [suite([run()])], more=True)])],
        [payload([commit(A, [suite([run()], more=True)])])],
        [payload([])],
        [payload([commit(A, [suite([run()])])], pr=8)],
        [{"data": {"repository": None}}],
        [
            payload([commit(A, [suite([run()])])])
            | {"data": {"repository": {"pullRequest": {"number": 7}}}}
        ],
        [{"data": None}],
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


def test_client_failure_is_a_failing_exit(
    gate: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_: Any, **__: Any) -> Any:
        raise gate.GateError("API error")

    monkeypatch.setenv("GITHUB_TOKEN", "t")

    def stub(*_args: Any) -> tuple[Any, Any]:
        return boom, boom

    monkeypatch.setattr(gate, "client", stub)
    assert gate.main(["--repo", "o/r", "--pr", "7"]) == 1
    assert "failed closed" in capsys.readouterr().err


def test_main_without_token_fails(gate: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert gate.main(["--repo", "o/r", "--pr", "7"]) == 1


def test_main_passes_with_a_reviewed_commit(
    gate: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Fake(
        [payload([commit(A, [suite([run()])])])],
        {PR_FILES: files("docs/a.md")},
    )
    monkeypatch.setenv("GITHUB_TOKEN", "t")

    def stub(*_args: Any) -> tuple[Any, Any]:
        return fake.graphql, fake.rest

    monkeypatch.setattr(gate, "client", stub)
    assert gate.main(["--repo", "o/r", "--pr", "7"]) == 0
    assert "Kody reviewed" in capsys.readouterr().out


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


def jobs(gate_conclusion: str | None, check: str = "success") -> dict[str, Any]:
    return {
        "jobs": [
            {"id": 11, "name": "check (python 3.14)", "conclusion": check},
            {"id": 12, "name": "check (python 3.15)", "conclusion": "success"},
            {"id": 13, "name": "Merge gate", "conclusion": gate_conclusion},
        ]
    }


def ci(status: str = "completed", attempt: int = 1) -> dict[str, Any]:
    return {"workflow_runs": [{"id": 99, "status": status, "run_attempt": attempt}]}


PULL = {"number": 7, "state": "open", "head": {"sha": A}}
RUNS = "/repos/o/r/actions/workflows/ci.yml/runs"
JOBS = "/repos/o/r/actions/runs/99/jobs"


def decide(rerun: Any, runs: Any, job_list: Any) -> tuple[str, str | None]:
    fake = Fake([], {RUNS: runs, JOBS: job_list})
    return rerun.decide(fake.rest, "o/r", PULL)


def test_rerun_targets_the_failed_gate_job(rerun: Any) -> None:
    message, job = decide(rerun, ci(), jobs("failure"))
    assert job == "13"
    assert "re-running" in message


@pytest.mark.parametrize(
    ("runs", "job_list"),
    [
        (ci(status="in_progress"), jobs(None)),
        (ci(attempt=5), jobs("failure")),
        (ci(), jobs("success")),
        (ci(), jobs("failure", check="failure")),
        ({"workflow_runs": []}, jobs("failure")),
    ],
)
def test_rerun_leaves_other_states_alone(rerun: Any, runs: Any, job_list: Any) -> None:
    assert decide(rerun, runs, job_list)[1] is None


def test_rerun_finds_prs_by_commit_and_skips_closed_ones(rerun: Any) -> None:
    fake = Fake(
        [], {f"/repos/o/r/commits/{A}/pulls": [PULL, {**PULL, "number": 8, "state": "closed"}]}
    )
    assert [p["number"] for p in rerun.open_prs(fake.rest, "o/r", None, A)] == [7]


def test_ci_workflow_adds_a_last_merge_gate_job() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    names = list(workflow["jobs"])
    assert names[-1] == "merge-gate"
    job = workflow["jobs"]["merge-gate"]
    assert job["name"] == "Merge gate"
    assert job["needs"] == ["check"]
    assert "always()" in job["if"]
    assert job["permissions"] == {"contents": "read", "pull-requests": "read", "checks": "read"}


def test_rerun_workflow_runs_the_default_branch_script_without_pull_request_target() -> None:
    text = (ROOT / ".github/workflows/merge-gate-rerun.yml").read_text()
    workflow = yaml.safe_load(text)
    assert "pull_request_target" not in workflow[True]
    assert set(workflow[True]) == {"check_run", "pull_request_review", "workflow_run"}
    assert workflow["permissions"]["actions"] == "write"
    steps = workflow["jobs"]["rerun"]["steps"]
    assert steps[0]["with"]["ref"] == "${{ github.event.repository.default_branch }}"
