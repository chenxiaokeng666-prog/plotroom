"""``plotroom gate`` reads the merge gate once and exits by its verdict."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from conftest import child_env, write_config
from fakes import FixedClock
from patience import HANG_GUARD, start_daemon, stop_daemon
from plotroom.app.cli import EXIT_FAILURE, EXIT_REFUSE, gate_exit, gate_request
from plotroom.app.config import load_config
from plotroom.app.portfile import read_port
from plotroom.app.serve import Daemon
from plotroom.app.tokens import TokenRegistry
from test_daemon_start import stop_owner

HEAD = "a" * 40


async def gate(config: Path, token_id: str, *extra: str) -> subprocess.CompletedProcess[str]:
    return await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            "-m",
            "plotroom",
            "gate",
            "7",
            "--head",
            HEAD,
            "--config",
            str(config),
            "--token-id",
            token_id,
            *extra,
        ],
        env=child_env(),
        capture_output=True,
        text=True,
        timeout=HANG_GUARD,
        check=False,
    )


@pytest.mark.parametrize(
    ("result", "status"),
    [
        ({"ok": True, "data": {"verdict": "MERGE", "reasons": []}}, 0),
        ({"ok": True, "data": {"verdict": "REFUSE", "reasons": [{"code": "x"}]}}, EXIT_REFUSE),
        ({"ok": False, "error": {"code": "forbidden", "message": "no"}}, EXIT_FAILURE),
        ({"ok": True, "data": None}, EXIT_FAILURE),  # no verdict is no answer
        ({"ok": True, "data": {"verdict": "MAYBE"}}, EXIT_FAILURE),
    ],
)
def test_the_exit_status_tells_merge_refuse_and_failure_apart(
    result: dict[str, Any], status: int
) -> None:
    assert gate_exit(result) == status
    assert (EXIT_REFUSE, EXIT_FAILURE) == (3, 1)  # the documented codes; 2 stays argparse's


def test_the_request_is_pinned_to_the_head_and_the_main_sha() -> None:
    assert gate_request(7, HEAD, None) == {"pr": 7, "expected_head_sha": HEAD}
    assert gate_request(7, HEAD, "b" * 40) == {
        "pr": 7,
        "expected_head_sha": HEAD,
        "expected_main_sha": "b" * 40,
    }


async def test_gate_prints_the_verdict_for_the_head_and_enforces_roles(
    tmp_path: Path, token_home: Path
) -> None:
    config = write_config(tmp_path)
    with config.open("a", encoding="utf-8") as file:
        file.write("\n[projects.demo.workers.fixture]\n")
    settings = load_config(config, {})
    registry = TokenRegistry(settings.data_dir)
    orchestrator = registry.issue("demo", "orchestrator", local=True)
    clerk = registry.issue("demo", "clerk", local=True)
    worker = registry.issue("demo", "worker:fixture", local=True)
    try:
        # No daemon: the call fails, and gate starts none.
        absent = await gate(config, orchestrator.token_id)
        assert absent.returncode == EXIT_FAILURE, absent.stderr
        assert absent.stdout == ""
        assert read_port(settings.data_dir) is None
    finally:
        await asyncio.to_thread(stop_owner, settings.data_dir)

    daemon = Daemon(settings, clock=FixedClock())
    serving, _ = await start_daemon(daemon)
    try:
        expected = await daemon.ledgers["demo"].merge_gate(
            "orchestrator", 7, expected_head_sha=HEAD
        )
        assert expected.verdict == "REFUSE"  # no GitHub reads are configured here
        for token in (orchestrator, clerk):
            read = await gate(config, token.token_id)
            assert read.returncode == EXIT_REFUSE, read.stderr
            verdict = json.loads(read.stdout)
            assert verdict["verdict"] == "REFUSE"
            assert [reason["code"] for reason in verdict["reasons"]] == [
                reason.code for reason in expected.reasons
            ]
        refused = await gate(config, worker.token_id)
        assert refused.returncode == EXIT_FAILURE, refused.stderr
        assert json.loads(refused.stdout)["error"]["code"] == "forbidden"
        usage = await gate(config, orchestrator.token_id, "--head")
        assert usage.returncode == 2
        both = await gate(config, orchestrator.token_id, "--url", "http://127.0.0.1:9/mcp")
        assert both.returncode == 2  # --token-id and --url exclude each other
    finally:
        await stop_daemon(daemon, serving)
