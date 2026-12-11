"""Alembic wiring: one linear history, run on the store's own connection."""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import tempfile
import threading
from contextlib import closing
from pathlib import Path
from time import monotonic, time_ns

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_BACKUP_TIMEOUT_SECONDS = 60
_BACKUP_LOCK_WAIT_SECONDS = 5


def alembic_config(script_location: Path = MIGRATIONS_DIR) -> Config:
    cfg = Config()
    # Alembic reads options through ConfigParser, where a literal "%" must be written "%%"
    cfg.set_main_option("script_location", str(script_location).replace("%", "%%"))
    return cfg


def script_heads(cfg: Config | None = None) -> list[str]:
    """Every head in the history; CI fails when there is more than one."""
    return list(ScriptDirectory.from_config(cfg or alembic_config()).get_heads())


def head_revision(cfg: Config | None = None) -> str:
    heads = script_heads(cfg)
    if len(heads) != 1:
        raise RuntimeError(f"migration history must have exactly one head, found {heads}")
    return heads[0]


def _upgrade(connection: Connection, cfg: Config) -> None:
    cfg.attributes["connection"] = connection
    command.upgrade(cfg, "head")


async def upgrade_to_head(engine: AsyncEngine, cfg: Config | None = None) -> None:
    """Bring the project file the engine points at to the head revision."""
    cfg = cfg or alembic_config()
    head_revision(cfg)
    async with engine.begin() as connection:
        await connection.run_sync(_upgrade, cfg)


class ProjectMigrationError(RuntimeError):
    """A project file cannot be safely opened or migrated."""


def _current_revision(source: sqlite3.Connection) -> str | None:
    table = source.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'alembic_version'"
    ).fetchone()
    if table is None:
        return None
    rows = source.execute("SELECT version_num FROM alembic_version LIMIT 2").fetchall()
    if not rows:
        return None
    revision = rows[0][0]
    if len(rows) != 1 or not isinstance(revision, str):
        raise ProjectMigrationError("invalid project schema revision record")
    return revision


def _backup(source: sqlite3.Connection, path: Path) -> None:
    _copy_backup(source, path.parent / "migration-backups", f"{path.name}.pre-migration-")


def _copy_backup(source: sqlite3.Connection, directory: Path, prefix: str) -> Path:
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise ProjectMigrationError(
            "migration backup directory must be private and owned by the daemon"
        )

    fd, name = tempfile.mkstemp(prefix=f".{prefix}", suffix=".tmp", dir=directory)
    staging = Path(name)
    try:
        started = monotonic()
        busy_until = started + _BACKUP_LOCK_WAIT_SECONDS
        finish_by = started + _BACKUP_TIMEOUT_SECONDS

        def progress(status: int, _remaining: int, _total: int) -> None:
            nonlocal busy_until
            now = monotonic()
            if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and now >= busy_until:
                raise ProjectMigrationError("SQLite backup could not obtain a read lock")
            # Other connections can restart the copy even when a step reports success.
            if status != sqlite3.SQLITE_DONE and now >= finish_by:
                raise ProjectMigrationError("SQLite backup exceeded its deadline")
            if status == sqlite3.SQLITE_OK:
                busy_until = now + _BACKUP_LOCK_WAIT_SECONDS

        with closing(sqlite3.connect(staging)) as target:
            source.backup(target, pages=256, progress=progress)
            # The published backup must be a single self-contained file, even for a WAL source.
            if target.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise ProjectMigrationError("SQLite backup could not leave WAL mode")
        os.fsync(fd)
        backup = staging.with_name(staging.name.removeprefix(".").removesuffix(".tmp") + ".bak")
        os.link(staging, backup)
        # Sync both the backup entry and the directory entry created on the first backup.
        for parent in (directory, directory.parent):
            directory_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        return backup
    finally:
        os.close(fd)
        staging.unlink(missing_ok=True)


_SCHEDULED_NAME = re.compile(r"scheduled-[0-9]{20}-[a-z0-9_]{8}\.bak")


def scheduled_backup(path: Path, root: Path, project: str, retain: int) -> str:
    """Copy one project's live database and prune its previously committed scheduled copies."""
    directory = root / project
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as source:
        current = _copy_backup(source, directory, f"scheduled-{time_ns():020d}-")
    older = sorted(
        (
            candidate
            for candidate in directory.iterdir()
            if candidate != current
            and _SCHEDULED_NAME.fullmatch(candidate.name)
            and stat.S_ISREG(candidate.lstat().st_mode)
        ),
        reverse=True,
    )
    for candidate in older[retain - 1 :]:
        candidate.unlink()
    return current.name


def full_integrity_check(path: Path, stop: threading.Event) -> bool | None:
    """Run ``PRAGMA quick_check(1)`` over the whole file on a read-only connection.

    True when the file is sound, False when SQLite reports damage, None when ``stop`` was set
    before the check finished. Any other error (the file busy or unreadable for a moment) is
    raised: only a definite verdict of damage may withdraw a project. Startup checks only the
    schema revision of a file already at the current revision; this is the full check, meant to
    run after the project is serving.
    """
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as source:
        source.set_progress_handler(lambda: 1 if stop.is_set() else 0, 10_000)
        try:
            return source.execute("PRAGMA quick_check(1)").fetchall() == [("ok",)]
        except sqlite3.DatabaseError as exc:
            if stop.is_set():
                return None
            if (exc.sqlite_errorcode or 0) & 0xFF in (
                sqlite3.SQLITE_CORRUPT,
                sqlite3.SQLITE_NOTADB,
            ):
                return False
            raise


def prepare_upgrade(path: Path, cfg: Config) -> None:
    """Inspect an existing file read-only and back it up before allowing schema changes."""
    try:
        path.stat()
    except FileNotFoundError:
        return
    head = head_revision(cfg)
    script = ScriptDirectory.from_config(cfg)
    try:
        with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as source:
            current = _current_revision(source)
            if current is not None and current != head:
                known = {item.revision for item in script.walk_revisions()}
                if current not in known:
                    if (
                        current.isascii()
                        and current.isdecimal()
                        and len(current) <= 32
                        and head.isascii()
                        and head.isdecimal()
                        and int(current) > int(head)
                    ):
                        raise ProjectMigrationError(
                            f"project schema revision {current} is newer "
                            f"than supported revision {head}"
                        )
                    raise ProjectMigrationError("unknown project schema revision")
            if current == head:
                if source.execute("PRAGMA quick_check('alembic_version')").fetchall() != [("ok",)]:
                    raise ProjectMigrationError("SQLite schema revision integrity check failed")
                return
            if source.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]:
                raise ProjectMigrationError("SQLite project integrity check failed")
            try:
                _backup(source, path)
            except (OSError, sqlite3.Error) as exc:
                raise ProjectMigrationError(
                    "could not create the pre-migration SQLite backup"
                ) from exc
    except sqlite3.Error as exc:
        raise ProjectMigrationError("cannot read the SQLite project database") from exc
