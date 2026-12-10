"""The setup documentation (#283): its examples parse, and each trial finding is in it."""

import re
import shlex
import tomllib
from pathlib import Path

import pytest

from plotroom.app.cli import _parser  # pyright: ignore[reportPrivateUsage]

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text()
DOCS = "\n".join(
    path.read_text() for path in [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
)
SERVER = (ROOT / "src/plotroom/adapters/mcp/server.py").read_text()


def blocks(language: str) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", README, re.DOTALL)


def test_the_connect_snippets_use_flags_the_parser_accepts() -> None:
    commands = [
        line[line.rindex("plotroom connect") + len("plotroom ") :]
        for block in blocks("sh")
        for line in block.splitlines()
        if "plotroom connect" in line
    ]
    assert commands
    for command in commands:
        arguments = [word.replace("ORCHESTRATOR_TOKEN_ID", "x") for word in shlex.split(command)]
        parsed = _parser().parse_args(arguments)
        assert parsed.existing_local is True


def test_every_toml_example_parses_and_the_watch_loop_uses_real_flags() -> None:
    for block in blocks("toml"):
        tomllib.loads(block)
    for block in re.findall(r"```toml\n(.*?)```", DOCS, re.DOTALL):
        if "[projects." in block:
            tomllib.loads(block)
    loops = [
        line for block in blocks("sh") for line in block.splitlines() if "plotroom watch" in line
    ]
    assert loops
    for line in loops:
        command = re.search(r"plotroom (watch[^;|]*)", line)
        assert command is not None
        assert _parser().parse_args(shlex.split(command.group(1))).existing_local is True


def test_the_goal_set_example_uses_the_tools_argument_names() -> None:
    signature = re.search(r"async def goal_set\(.*?\) -> dict", SERVER, re.DOTALL)
    assert signature is not None
    assert all(name in signature.group(0) for name in ("name:", "text:", "request_id:"))
    assert 'goal_set(name="milestone-1-owners", text=' in DOCS


def test_the_codex_snippets_are_valid_toml_and_name_real_tools() -> None:
    tools = set(re.findall(r"@server\.tool\(\)\s+async def (\w+)", SERVER))
    tools |= set(re.findall(r'server\.tool\(name="(\w+)"\)', SERVER))
    approved: set[str] = set()
    for block in blocks("toml"):
        if "mcp_servers" not in block:
            continue
        servers = tomllib.loads(block)["mcp_servers"]["plotroom"]
        assert servers["command"] == "plotroom"
        assert "--existing-local" in servers["args"]
        approved |= set(servers.get("tools", {}))
    assert {"claim", "lane_ready", "snapshot", "wait"} <= approved
    assert approved <= tools


def test_connect_help_lists_existing_local(capsys: pytest.CaptureFixture[str]) -> None:
    for command in ("connect", "watch"):
        with pytest.raises(SystemExit):
            _parser().parse_args([command, "--help"])
        out = capsys.readouterr().out
        assert "--existing-local" in out
        assert "daemon" in out


@pytest.mark.parametrize(
    "phrase",
    [
        "PLOTROOM_MYAPP_GITHUB_TOKEN",
        "Commit statuses",
        "tokens.json",
        "--no-local",
        "watcher_not_running",
        "plotroom watch",
        "Every role sees every tool",
        "request_id=",
        'goal_set(name="milestone-1-owners"',
        "default_tools_approval_mode",
        "approval_mode",
        "[projects.myapp.workers.codex-1]",
        "127.0.0.1:8765",
        "`port`",
        "--managed-python",
        "uvx --python 3.14",
        "One lane per worker",
        "lane_archive",
        "The first poll",
        "ignore_checks",
        "same_head_pass",
        "pr_unchanged_test",
        ".github/",
        "open at exactly",
        "PLOTROOM_MYAPP_GITHUB_WEBHOOK_SECRET",
        "webhook_secret_file",
        "webhook_secret_ref",
        "application/json",
        "Permissions & events",
        "last_webhook_poll_at",
        "webhookSecret",
        "webhookIngress",
        "allowed_hosts",
        "/webhooks/github",
    ],
)
def test_each_trial_finding_is_in_the_documentation(phrase: str) -> None:
    assert phrase in DOCS


def test_each_setup_document_covers_webhook_delivery_and_continued_polling() -> None:
    for name in ("README.md", "docs/running.md", "docs/features.md"):
        text = (ROOT / name).read_text()
        assert "/webhooks/github" in text, name
        assert "interval polling" in text.lower(), name
