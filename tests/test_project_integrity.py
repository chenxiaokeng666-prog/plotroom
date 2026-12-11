"""A project file damaged outside the tables startup reads is withdrawn once the full check runs."""

import asyncio
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import httpx
import pytest

import plotroom.app.serve as serve
from conftest import authenticated_client, tool_json
from patience import hang_guard
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.adapters.store_sqlite.migrate import full_integrity_check
from test_daemon import bearer, make_config, run_daemon, stop


def _damage_table_root_page(path: Path, table: str) -> None:
    """Overwrite the b-tree page-type byte of ``table``'s root page with an invalid value."""
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        [(root,)] = db.execute(
            "SELECT rootpage FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchall()
        [(page_size,)] = db.execute("PRAGMA page_size").fetchall()
    wal = path.with_name(path.name + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    with path.open("r+b") as handle:
        handle.seek((root - 1) * page_size)
        handle.write(b"\x00")


async def test_a_current_schema_ledger_with_a_corrupt_table_is_not_ready(tmp_path: Path) -> None:
    config = make_config(tmp_path, "problem", "healthy")
    config.data_dir.mkdir()
    store = SqliteStore("problem", config.data_dir)
    try:
        await store.migrate()
    finally:
        await store.close()
    _damage_table_root_page(store.path, "decisions")

    with closing(sqlite3.connect(f"{store.path.absolute().as_uri()}?mode=ro", uri=True)) as db:
        # The check startup runs at head passes; a whole-file check and a real read do not.
        assert db.execute("PRAGMA quick_check('alembic_version')").fetchall() == [("ok",)]
        assert db.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]
        with pytest.raises(sqlite3.DatabaseError):
            db.execute("SELECT * FROM decisions").fetchall()

    daemon = serve.Daemon(config)
    task, port = await run_daemon(daemon)
    try:
        base = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(trust_env=False) as http:
            # The full check runs after the project opens; wait for it to finish.
            integrity = daemon._projects["problem"].integrity  # pyright: ignore[reportPrivateUsage]
            assert integrity is not None
            async with hang_guard():
                await integrity
            problem = await http.get(f"{base}/readyz/problem")
            runtime = daemon._projects["problem"].runtime  # pyright: ignore[reportPrivateUsage]
            assert runtime is not None
            assert not runtime._tasks  # pyright: ignore[reportPrivateUsage]
            assert problem.status_code == 503, problem.text
            assert (await http.get(f"{base}/readyz/healthy")).status_code == 200
            async with authenticated_client(f"{base}/mcp", bearer(config, "problem")) as client:
                failed = tool_json(await client.call_tool("snapshot", {}))
            assert failed["error"]["code"] == "unavailable"
    finally:
        await stop(daemon, task)


async def test_a_check_that_cannot_finish_leaves_the_project_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a verdict of damage withdraws a project; a busy file is not one."""

    def busy(_path: Path, _stop: object) -> bool:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(serve, "full_integrity_check", busy)
    config = make_config(tmp_path, "demo")
    daemon = serve.Daemon(config)
    task, port = await run_daemon(daemon)
    try:
        integrity = daemon._projects["demo"].integrity  # pyright: ignore[reportPrivateUsage]
        assert integrity is not None
        async with hang_guard():
            await integrity
        async with httpx.AsyncClient(trust_env=False) as http:
            assert (await http.get(f"http://127.0.0.1:{port}/readyz/demo")).status_code == 200
    finally:
        await stop(daemon, task)


async def test_a_stop_interrupts_the_check_before_the_store_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The project serves while its check runs, and a stop ends the check before the close."""
    started = threading.Event()
    order: list[str] = []

    def slow(_path: Path, stop: threading.Event) -> bool | None:
        started.set()
        order.append("stopped" if stop.wait(timeout=30) else "timed out")
        return None

    real_close = SqliteStore.close

    async def close(store: SqliteStore) -> None:
        order.append("store closed")
        await real_close(store)

    monkeypatch.setattr(serve, "full_integrity_check", slow)
    monkeypatch.setattr(SqliteStore, "close", close)
    daemon = serve.Daemon(make_config(tmp_path, "demo"))
    task, port = await run_daemon(daemon)
    try:
        assert await asyncio.to_thread(started.wait, 30)
        async with httpx.AsyncClient(trust_env=False) as http:
            assert (await http.get(f"http://127.0.0.1:{port}/readyz/demo")).status_code == 200
    finally:
        await stop(daemon, task)
    assert order == ["stopped", "store closed"]


def _ledger_file(tmp_path: Path, rows: int = 0) -> Path:
    path = tmp_path / "ledger.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE filler (value TEXT)")
        db.executemany("INSERT INTO filler VALUES (?)", (("x" * 64,) for _ in range(rows)))
    return path


def test_the_full_check_passes_a_sound_file(tmp_path: Path) -> None:
    assert full_integrity_check(_ledger_file(tmp_path), threading.Event()) is True


def test_the_full_check_reports_a_damaged_file(tmp_path: Path) -> None:
    path = _ledger_file(tmp_path)
    _damage_table_root_page(path, "filler")
    assert full_integrity_check(path, threading.Event()) is False


def test_the_full_check_stops_when_asked(tmp_path: Path) -> None:
    stop = threading.Event()
    stop.set()
    assert full_integrity_check(_ledger_file(tmp_path, rows=50_000), stop) is None


def test_a_file_the_full_check_cannot_open_is_not_a_verdict(tmp_path: Path) -> None:
    with pytest.raises(sqlite3.OperationalError):
        full_integrity_check(tmp_path / "missing.db", threading.Event())
