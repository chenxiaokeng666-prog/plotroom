"""A GitHub credential named by a secret-manager reference, resolved by the daemon."""

import asyncio
import logging
import os
import stat
import sys
from pathlib import Path

import httpx
import pytest

from conftest import write_config
from fakes import FixedClock
from plotroom.adapters.github import GitHubPoller, GitHubUnavailable, PullRequestFetcher
from plotroom.adapters.github import ref_credential as ref_module
from plotroom.adapters.github.ref_credential import ReferencedGitHubCredential
from plotroom.adapters.onepassword import OnePasswordResolver
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.app.config import ConfigError, load_config
from plotroom.app.serve import Daemon
from plotroom.core.catalog import build_catalog
from plotroom.core.github import PULL_REQUESTS
from plotroom.core.ledger import Ledger
from plotroom.ports.secrets import SecretResolutionError, reference_scheme
from test_github import (  # noqa: F401 - the fixture is used by name
    REPO,
    TOKEN,
    FixtureGitHub,
    github_fixture,  # pyright: ignore[reportUnusedImport]
)

REFERENCE = "op://Fixture Vault/GitHub token/credential"


def files_holding(root: Path, secret: str) -> list[Path]:
    """The regular files under ``root`` whose bytes contain the secret."""
    return [
        path
        for path in root.rglob("*")
        if path.is_file() and not path.is_socket() and secret.encode() in path.read_bytes()
    ]


class FixtureResolver:
    """Stands in for a secret manager: counts resolutions and can fail."""

    def __init__(self, value: str = TOKEN) -> None:
        self.value = value
        self.calls: list[str] = []
        self.failure: str | None = None

    async def resolve(self, reference: str) -> str:
        self.calls.append(reference)
        await asyncio.sleep(0)
        if self.failure is not None:
            raise SecretResolutionError(self.failure)
        return self.value


async def test_one_resolution_serves_every_concurrent_reader_and_later_reads() -> None:
    resolver = FixtureResolver()
    credential = ReferencedGitHubCredential(REFERENCE, resolver)
    tokens = await asyncio.gather(*(credential.token() for _ in range(5)))
    assert tokens == [TOKEN] * 5
    assert await credential.token() == TOKEN
    assert resolver.calls == [REFERENCE]


async def test_a_rejected_token_is_resolved_again_after_the_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    monkeypatch.setattr(ref_module, "monotonic", lambda: now[0])
    resolver = FixtureResolver("first-token")
    credential = ReferencedGitHubCredential(REFERENCE, resolver)
    assert await credential.token() == "first-token"
    await credential.reject("some-other-token")  # not the cached token: no effect
    assert await credential.token() == "first-token"
    assert len(resolver.calls) == 1
    resolver.value = "second-token"
    await credential.reject("first-token")
    now[0] += ref_module.FAILURE_COOLDOWN_SECONDS + 1
    assert await credential.token() == "second-token"
    assert len(resolver.calls) == 2


async def test_a_failed_resolution_says_why_waits_out_a_cooldown_then_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    monkeypatch.setattr(ref_module, "monotonic", lambda: now[0])
    resolver = FixtureResolver()
    resolver.failure = "1Password did not answer in time"
    credential = ReferencedGitHubCredential(REFERENCE, resolver)
    with pytest.raises(GitHubUnavailable) as first:
        await credential.token()
    assert str(first.value) == (
        "GitHub token reference could not be resolved (1Password did not answer in time)"
    )
    with pytest.raises(GitHubUnavailable):
        await credential.token()
    assert len(resolver.calls) == 1  # inside the cooldown: no second prompt
    now[0] += ref_module.FAILURE_COOLDOWN_SECONDS + 1
    resolver.failure = None
    assert await credential.token() == TOKEN
    assert len(resolver.calls) == 2


@pytest.mark.parametrize("value", ["", "two words", "bad\x00token", "tökén"])
async def test_an_unusable_resolved_value_is_refused_without_echoing_it(value: str) -> None:
    credential = ReferencedGitHubCredential(REFERENCE, FixtureResolver(value))
    with pytest.raises(GitHubUnavailable) as failure:
        await credential.token()
    assert str(failure.value) == "GitHub token reference did not resolve to a usable token"
    assert value.strip() not in str(failure.value) or not value.strip()


async def test_a_polled_project_uses_the_resolved_token_and_leaks_it_nowhere(
    tmp_path: Path,
    github_fixture: FixtureGitHub,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    clock = FixedClock()
    ledger = Ledger(store, build_catalog(frozenset()), clock, github_repository=REPO)
    ledger.start()
    resolver = FixtureResolver()
    poller = GitHubPoller(
        ledger,
        clock,
        REPO,
        ReferencedGitHubCredential(REFERENCE, resolver),
        PullRequestFetcher(github_fixture.url, REPO),
        1,
    )
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            assert await poller.poll(client)
        assert ledger.github_error is None
        assert set(github_fixture.callers) == {f"Bearer {TOKEN}"}
        assert (await ledger.snapshot_board("orchestrator"))[1].open_prs == 1  # pyright: ignore[reportOptionalMemberAccess]
        events = await ledger.events_after(0, limit=250)
        assert TOKEN not in repr(events)
    finally:
        await ledger.stop()
        await store.close()
    assert TOKEN not in caplog.text
    assert files_holding(tmp_path, TOKEN) == []


async def test_a_failed_resolution_leaves_the_project_unavailable_with_the_reason(
    tmp_path: Path,
    github_fixture: FixtureGitHub,  # noqa: F811
) -> None:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    clock = FixedClock()
    ledger = Ledger(store, build_catalog(frozenset()), clock, github_repository=REPO)
    ledger.start()
    resolver = FixtureResolver()
    resolver.failure = "1Password could not read the reference"
    poller = GitHubPoller(
        ledger,
        clock,
        REPO,
        ReferencedGitHubCredential(REFERENCE, resolver),
        PullRequestFetcher(github_fixture.url, REPO),
        1,
    )
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            assert not await poller.poll(client)
        assert ledger.github_error == (
            "GitHub token reference could not be resolved (1Password could not read the reference)"
        )
        assert await ledger.fetch_cursor(REPO, PULL_REQUESTS) is None
        assert not github_fixture.callers
        summary = (await ledger.snapshot_board("orchestrator"))[1]
        assert summary is not None
        assert summary.open_prs == 0
    finally:
        await ledger.stop()
        await store.close()


async def test_the_daemon_resolves_the_reference_once_and_polls_with_it(
    tmp_path: Path,
    github_fixture: FixtureGitHub,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    config = write_config(tmp_path)
    config.write_text(
        config.read_text()
        + f'\n[projects.demo.github]\nrepository = "{REPO}"\n'
        + f'api_url = "{github_fixture.url}"\npoll_seconds = 1\ntoken_ref = "{REFERENCE}"\n'
    )
    settings = load_config(config, {"PLOTROOM_DEMO_GITHUB_TOKEN": "wrong-environment-token"})
    resolver = FixtureResolver()
    daemon = Daemon(settings, secret_resolvers={"op": resolver})
    serving = asyncio.create_task(daemon.run())
    try:
        async with asyncio.timeout(20):
            await daemon.wait_started()
            ledger = daemon.ledgers["demo"]
            while len(github_fixture.callers) < 3 or ledger.github_error is not None:  # noqa: ASYNC110
                await asyncio.sleep(0.05)
        assert set(github_fixture.callers) == {f"Bearer {TOKEN}"}
        assert resolver.calls == [REFERENCE]
    finally:
        daemon.stop()
        await asyncio.gather(serving, return_exceptions=True)
    assert TOKEN not in caplog.text
    assert files_holding(tmp_path / "data", TOKEN) == []


def config_text(tmp_path: Path, extra: str) -> Path:
    config = write_config(tmp_path)
    config.write_text(
        config.read_text() + f'\n[projects.demo.github]\nrepository = "{REPO}"\n{extra}\n'
    )
    return config


def test_config_accepts_a_reference_and_keeps_the_environment_out_of_it(tmp_path: Path) -> None:
    settings = load_config(config_text(tmp_path, f'token_ref = "{REFERENCE}"'), {})
    github = settings.github["demo"]
    assert github.token_ref == REFERENCE
    assert github.token_file is None
    assert github.app is None


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ('token_ref = "plain-token"', "secret-manager reference"),
        ('token_ref = "vault://x/y"', "secret-manager reference"),
        ('token_ref = "op://"', "secret-manager reference"),
        ("token_ref = 7", "token_ref"),
        ('token_ref = "op://a/b/c"\ntoken_file = "secret"', "token_file"),
        (
            'token_ref = "op://a/b/c"\n[projects.demo.github.app]\nclient_id = "x"\n'
            'installation_id = 1\nprivate_key_file = "k.pem"',
            "app",
        ),
    ],
)
def test_config_refuses_a_bad_or_conflicting_reference(
    tmp_path: Path, extra: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(config_text(tmp_path, extra), {})


def test_reference_scheme_reads_only_well_formed_references() -> None:
    assert reference_scheme("op://Vault/Item/field") == "op"
    assert reference_scheme("OP://Vault/Item/field") == "op"
    assert reference_scheme("op://") is None
    assert reference_scheme("no scheme") is None
    assert reference_scheme("op://a\nb") is None
    assert reference_scheme("op://" + "a" * 600) is None


def stub_op(directory: Path, body: str) -> tuple[str, ...]:
    script = directory / "op_stub.py"
    script.write_text(body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return (sys.executable, str(script))


async def test_the_one_password_resolver_reads_through_the_cli(tmp_path: Path) -> None:
    command = stub_op(
        tmp_path,
        "import sys\n"
        "assert sys.argv[1:] == ['read', '--no-newline', 'op://Fixture Vault/GitHub token/credential']\n"
        "sys.stdout.write('  stub-token  ')\n",
    )
    assert await OnePasswordResolver(command).resolve(REFERENCE) == "stub-token"


@pytest.mark.parametrize(
    ("body", "expected", "deadline"),
    [
        # A generous deadline: interpreter start-up on a loaded runner must not look like a hang.
        ("import sys\nsys.stderr.write('secret-in-stderr')\nsys.exit(1)\n", "could not read", 30.0),
        ("import time\ntime.sleep(60)\n", "did not answer", 0.3),
    ],
)
async def test_the_one_password_resolver_reports_a_cause_not_the_cli_output(
    tmp_path: Path, body: str, expected: str, deadline: float
) -> None:
    resolver = OnePasswordResolver(stub_op(tmp_path, body), timeout=deadline)
    with pytest.raises(SecretResolutionError, match=expected) as failure:
        await resolver.resolve(REFERENCE)
    assert "secret-in-stderr" not in str(failure.value)


async def test_the_one_password_resolver_reports_a_missing_cli(tmp_path: Path) -> None:
    resolver = OnePasswordResolver((str(tmp_path / "no-such-op"),))
    with pytest.raises(SecretResolutionError, match="could not be started"):
        await resolver.resolve(REFERENCE)
    with pytest.raises(SecretResolutionError, match="not a 1Password reference"):
        await OnePasswordResolver().resolve("vault://a/b")


async def test_a_cancelled_resolution_leaves_no_child_process(tmp_path: Path) -> None:
    marker = tmp_path / "child.pid"
    command = stub_op(
        tmp_path,
        f"import os, time\nopen({str(marker)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n",
    )
    task = asyncio.create_task(OnePasswordResolver(command, timeout=60).resolve(REFERENCE))
    async with asyncio.timeout(20):
        while not marker.exists() or not marker.read_text():  # noqa: ASYNC110
            await asyncio.sleep(0.02)
    pid = int(marker.read_text())
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_a_token_github_keeps_rejecting_is_not_resolved_on_every_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    monkeypatch.setattr(ref_module, "monotonic", lambda: now[0])
    resolver = FixtureResolver("revoked-token")
    credential = ReferencedGitHubCredential(REFERENCE, resolver)
    assert await credential.token() == "revoked-token"
    await credential.reject("revoked-token")
    for _ in range(3):
        with pytest.raises(GitHubUnavailable, match="rejected the resolved token"):
            await credential.token()
    assert len(resolver.calls) == 1
    now[0] += ref_module.FAILURE_COOLDOWN_SECONDS + 1
    resolver.value = "rotated-token"
    assert await credential.token() == "rotated-token"
    assert len(resolver.calls) == 2
