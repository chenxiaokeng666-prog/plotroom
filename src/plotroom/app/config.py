"""Configuration: one TOML file plus ``PLOTROOM_*`` environment overrides, and the project registry.

Tool credentials (AD-12) are never read here; they are named ``PLOTROOM_<PROJECT>_<NAME>`` and
read by the adapter that needs them, so the override names below are a closed list.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx

from plotroom.adapters.claude_desktop import SESSION_ID
from plotroom.adapters.github import (
    GITHUB_API,
    github_secret_name,
    is_github_api_url,
)
from plotroom.adapters.github.budget import RateFloor
from plotroom.adapters.github.ticket_tree import validate_tree_path
from plotroom.adapters.github.webhook import webhook_secret_name
from plotroom.adapters.openrouter import OpenRouterRun
from plotroom.core.briefs import BriefSettings
from plotroom.core.events import LedgerError, format_time
from plotroom.core.github import valid_git_sha
from plotroom.core.kodus_review import KodusReviewPolicy, OpeningHeadAttestation
from plotroom.core.merge_gate import (
    DEFAULT_MAIN_TIP_GRACE_SECONDS,
    FRESHNESS_INTERVALS,
    RECONCILE_EVERY,
    GatePolicy,
)
from plotroom.core.roles import role_family
from plotroom.core.routing import validate_route_label
from plotroom.core.run_reports import validate_identity
from plotroom.core.snapshot import DEFAULT_SNAPSHOT_BUDGET, MIN_BOARD_BUDGET
from plotroom.core.trigger_actions import DeliveryRoute
from plotroom.ports.search import EmbeddingModel
from plotroom.ports.secrets import ONE_PASSWORD_SCHEME, reference_scheme

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_ALLOWED_HOSTS = ("localhost:*", "127.0.0.1:*", "[::1]:*")
DEFAULT_LOG_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_LOG_BACKUPS = 5

_WILDCARD_TO_LOOPBACK = {"0.0.0.0": "127.0.0.1", "::": "::1"}  # noqa: S104
_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
_REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")
_WORKFLOW = re.compile(r"[A-Za-z0-9_.-]+\.ya?ml|[1-9][0-9]{0,18}")
_GITHUB_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_TOP_LEVEL_KEYS = {
    "data_dir",
    "backup_dir",
    "backup_retain",
    "host",
    "port",
    "allowed_hosts",
    "projects",
    "log_max_bytes",
    "log_backups",
    "snapshot_budget",
    "next_budget",
    "search_budget",
    "tick_seconds",
    "lane_idle_minutes",
    "action_attempts",
    "wait_cap",
}


class ConfigError(Exception):
    """The configuration is unusable; the message says which setting and why."""


@dataclass(frozen=True)
class SwitchboardConfig:
    board: str
    command: tuple[str, ...]
    senders: Mapping[str, str]
    via_bridge: bool = False


@dataclass(frozen=True)
class SessionReaderConfig:
    claude_home: Path
    app_support: Path
    sessions: Mapping[str, str]
    poll_seconds: int


@dataclass(frozen=True)
class GitHubAppConfig:
    client_id: str
    installation_id: int
    private_key_file: Path


# The secret-manager schemes a token_ref may use.
SECRET_REFERENCE_SCHEMES = frozenset({ONE_PASSWORD_SCHEME})


@dataclass(frozen=True)
class GitHubConfig:
    repository: str
    token_file: Path | None
    api_url: str
    poll_seconds: int
    image_jobs: tuple[str, ...] = ()
    merge_gate_policy: GatePolicy = field(default_factory=GatePolicy)
    app: GitHubAppConfig | None = None
    token_ref: str | None = None  # a secret-manager reference the daemon resolves
    rate_floor: RateFloor = field(default_factory=RateFloor)
    # The webhook signing secret's source, when it is not the environment binding.
    webhook_secret_file: Path | None = None
    webhook_secret_ref: str | None = None


@dataclass(frozen=True)
class GitHubIssuesConfig:
    starter: Path
    store_config: Path
    milestone: int | None


@dataclass(frozen=True)
class EmbedderConfig:
    url: str
    model: EmbeddingModel
    key_file: Path | None = None


@dataclass(frozen=True)
class Config:
    """The validated settings a plotroom process runs with."""

    data_dir: Path
    host: str
    port: int
    allowed_hosts: tuple[str, ...]
    projects: tuple[str, ...]
    log_max_bytes: int = DEFAULT_LOG_MAX_BYTES
    log_backups: int = DEFAULT_LOG_BACKUPS
    drain_sessions: Mapping[str, str] = field(default_factory=lambda: {})

    workers: Mapping[str, frozenset[str]] = field(default_factory=lambda: {})
    shared_workers: Mapping[str, frozenset[str]] = field(default_factory=lambda: {})
    ticket_trees: Mapping[str, tuple[Path, Path]] = field(default_factory=lambda: {})
    snapshot_budget: int = DEFAULT_SNAPSHOT_BUDGET
    next_budget: int = DEFAULT_SNAPSHOT_BUDGET
    search_budget: int = DEFAULT_SNAPSHOT_BUDGET
    tick_seconds: int = 60
    lane_idle_minutes: int = 15
    action_attempts: int = 3
    wait_cap: int = 240
    watchers: Mapping[str, tuple[str, ...]] = field(default_factory=lambda: {})
    switchboards: Mapping[str, SwitchboardConfig] = field(default_factory=lambda: {})
    session_readers: Mapping[str, SessionReaderConfig] = field(default_factory=lambda: {})
    github: Mapping[str, GitHubConfig] = field(default_factory=lambda: {})

    github_ticket_trees: Mapping[str, tuple[str, Path]] = field(default_factory=lambda: {})
    github_issue_sources: Mapping[str, GitHubIssuesConfig] = field(default_factory=lambda: {})
    delivery_routes: Mapping[str, Mapping[str, DeliveryRoute]] = field(default_factory=lambda: {})
    routes: Mapping[str, Mapping[str, str]] = field(default_factory=lambda: {})
    briefs: Mapping[str, BriefSettings] = field(default_factory=lambda: {})
    human_logins: Mapping[str, str] = field(default_factory=lambda: {})
    ask_stale_days: Mapping[str, int] = field(default_factory=lambda: {})
    embedders: Mapping[str, EmbedderConfig] = field(default_factory=lambda: {})
    backup_dir: Path | None = None
    backup_retain: int = 3
    openrouter_runs: Mapping[str, Mapping[str, OpenRouterRun]] = field(default_factory=lambda: {})

    @property
    def url(self) -> str:
        """Where a local client reaches the server's MCP endpoint."""
        host = _WILDCARD_TO_LOOPBACK.get(self.host, self.host)
        host = f"[{host}]" if ":" in host else host
        return f"http://{host}:{self.port}/mcp"


def default_config_path(env: Mapping[str, str]) -> Path:
    """``PLOTROOM_CONFIG``, else ``~/.config/plotroom/config.toml``."""
    if explicit := env.get("PLOTROOM_CONFIG"):
        return Path(explicit).expanduser()
    return Path.home() / ".config" / "plotroom" / "config.toml"


def default_data_dir() -> Path:
    return Path.home() / ".local" / "share" / "plotroom"


def load_config(
    path: Path | None,
    env: Mapping[str, str],
    *,
    require_projects: bool = True,
) -> Config:
    """Load the file at ``path`` (or the default location, if any), then apply the environment.

    A file named explicitly, by ``path`` or ``PLOTROOM_CONFIG``, must exist; the default location
    may be absent, which leaves environment and defaults to decide.
    """
    explicit = path is not None or "PLOTROOM_CONFIG" in env
    file_path = (path if path is not None else default_config_path(env)).resolve()
    raw: dict[str, Any] = {}
    base = Path.cwd()
    if file_path.exists():
        try:
            raw = tomllib.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise ConfigError(f"cannot read config {file_path}: {exc}") from exc
        base = file_path.parent
    elif explicit:
        raise ConfigError(f"config file {file_path} does not exist")

    unknown = sorted(set(raw) - _TOP_LEVEL_KEYS)
    if unknown:
        raise ConfigError(f"unknown config keys in {file_path}: {', '.join(unknown)}")

    data_dir = _data_dir(env.get("PLOTROOM_DATA_DIR"), raw.get("data_dir"), base).resolve()
    backup_dir = None
    if (backup_path := raw.get("backup_dir")) is not None:
        backup_dir = (base / Path(_string("backup_dir", backup_path)).expanduser()).resolve()
        if backup_dir.is_relative_to(data_dir) or data_dir.is_relative_to(backup_dir):
            raise ConfigError("backup_dir must be separate from data_dir")
    host = _string("host", env.get("PLOTROOM_HOST", raw.get("host", DEFAULT_HOST)))
    port = _port(env.get("PLOTROOM_PORT", raw.get("port", DEFAULT_PORT)))
    allowed_hosts = _string_list(
        "allowed_hosts",
        env.get("PLOTROOM_ALLOWED_HOSTS", raw.get("allowed_hosts")),
        DEFAULT_ALLOWED_HOSTS,
    )
    projects = _projects(env.get("PLOTROOM_PROJECTS"), raw.get("projects"))
    drain_sessions = _drain_sessions(projects, raw.get("projects"))
    workers = _workers(projects, raw.get("projects"))
    shared_workers = _shared_workers(workers, raw.get("projects"))
    switchboards = _switchboards(projects, raw.get("projects"))
    worker_sessions = _worker_sessions(projects, raw.get("projects"), drain_sessions)
    if require_projects and not projects:
        raise ConfigError(
            "no projects configured: add a [projects.<id>] table to the config file "
            "or set PLOTROOM_PROJECTS to a comma-separated list of project ids"
        )
    log_max_bytes = _integer(
        "log_max_bytes",
        env.get("PLOTROOM_LOG_MAX_BYTES", raw.get("log_max_bytes", DEFAULT_LOG_MAX_BYTES)),
        minimum=1,
    )
    log_backups = _integer(
        "log_backups",
        env.get("PLOTROOM_LOG_BACKUPS", raw.get("log_backups", DEFAULT_LOG_BACKUPS)),
        minimum=0,
    )
    github = _github_projects(projects, raw.get("projects"), base, env)
    github_trees, github_issues = _github_work_items(projects, raw.get("projects"), base, github)
    return Config(
        data_dir=data_dir,
        backup_dir=backup_dir,
        backup_retain=_integer("backup_retain", raw.get("backup_retain", 3), minimum=1),
        host=host,
        port=port,
        allowed_hosts=allowed_hosts,
        projects=projects,
        log_max_bytes=log_max_bytes,
        log_backups=log_backups,
        drain_sessions=drain_sessions,
        workers=workers,
        shared_workers=shared_workers,
        ticket_trees=_ticket_trees(projects, raw.get("projects"), base),
        watchers=_watchers(projects, raw.get("projects"), drain_sessions),
        switchboards=switchboards,
        session_readers=_session_readers(projects, raw.get("projects"), base, worker_sessions),
        github=github,
        github_ticket_trees=github_trees,
        github_issue_sources=github_issues,
        briefs=_brief_settings(projects, raw.get("projects")),
        embedders=_embedders(projects, raw.get("projects"), base),
        openrouter_runs=_openrouter_runs(projects, raw.get("projects"), base),
        delivery_routes=_delivery_routes(projects, switchboards, worker_sessions, drain_sessions),
        routes=_routes(projects, raw.get("projects")),
        human_logins=_human_logins(projects, raw.get("projects")),
        ask_stale_days=_ask_stale_days(projects, raw.get("projects")),
        wait_cap=_integer("wait_cap", raw.get("wait_cap", 240), minimum=1),
        snapshot_budget=_integer(
            "snapshot_budget",
            raw.get("snapshot_budget", DEFAULT_SNAPSHOT_BUDGET),
            minimum=MIN_BOARD_BUDGET,
        ),
        next_budget=_integer(
            "next_budget", raw.get("next_budget", DEFAULT_SNAPSHOT_BUDGET), minimum=MIN_BOARD_BUDGET
        ),
        search_budget=_integer(
            "search_budget",
            raw.get("search_budget", DEFAULT_SNAPSHOT_BUDGET),
            minimum=MIN_BOARD_BUDGET,
        ),
        tick_seconds=_integer("tick_seconds", raw.get("tick_seconds", 60), minimum=1),
        lane_idle_minutes=_integer(
            "lane_idle_minutes", raw.get("lane_idle_minutes", 15), minimum=1
        ),
        action_attempts=_integer("action_attempts", raw.get("action_attempts", 3), minimum=1),
    )


def _data_dir(env_value: str | None, file_value: Any, base: Path) -> Path:
    """The environment's path is relative to the process; the file's is relative to the file."""
    if env_value is not None:
        return Path(_string("PLOTROOM_DATA_DIR", env_value)).expanduser()
    if file_value is None:
        return default_data_dir()
    candidate = Path(_string("data_dir", file_value)).expanduser()
    return candidate if candidate.is_absolute() else (base / candidate)


def _string(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} must be a non-empty string")
    return value.strip()


def _port(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ConfigError(f"port must be an integer between 0 and 65535, got {value!r}")
    try:
        port = int(value)
    except ValueError as exc:
        raise ConfigError(f"port must be an integer between 0 and 65535, got {value!r}") from exc
    if not 0 <= port <= 65535:
        raise ConfigError(f"port must be an integer between 0 and 65535, got {port}")
    return port


def _integer(name: str, value: Any, *, minimum: int) -> int:
    message = f"{name} must be an integer of at least {minimum}, got {value!r}"
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ConfigError(message)
    try:
        number = int(value)
    except ValueError as exc:
        raise ConfigError(message) from exc
    if number < minimum:
        raise ConfigError(message)
    return number


def _string_list(name: str, value: Any, default: tuple[str, ...]) -> tuple[str, ...]:
    if value is None:
        return default
    items: Any = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(i, str) for i in cast("list[Any]", items)):
        raise ConfigError(f"{name} must be a list of strings")
    cleaned = tuple(str(i).strip() for i in cast("list[Any]", items) if str(i).strip())
    if not cleaned:
        raise ConfigError(f"{name} must not be empty")
    return cleaned


def _projects(env_value: str | None, table: Any) -> tuple[str, ...]:
    ids: list[str]
    if env_value is not None:
        ids = [part.strip() for part in env_value.split(",") if part.strip()]
    elif table is None:
        ids = []
    elif isinstance(table, dict):
        ids = [str(key) for key in cast("dict[Any, Any]", table)]
    else:
        raise ConfigError("projects must be a table of [projects.<id>] entries")
    for project_id in ids:
        if not _SLUG.fullmatch(project_id):
            raise ConfigError(
                f"project id {project_id!r} must be a lowercase slug (letters, digits, '-' or '_')"
            )
    if len(set(ids)) != len(ids):
        raise ConfigError("project ids must be unique")
    return tuple(ids)


def _drain_sessions(projects: tuple[str, ...], table: Any) -> dict[str, str]:
    if not isinstance(table, dict):
        return {}
    entries = cast("dict[str, Any]", table)
    sessions: dict[str, str] = {}
    for project_id in projects:
        settings: Any = entries.get(project_id, {})
        if not isinstance(settings, dict):
            raise ConfigError(f"projects.{project_id} must be a table")
        project = cast("dict[str, Any]", settings)
        if "drain_session" in project:
            sessions[project_id] = _string(
                f"projects.{project_id}.drain_session", project["drain_session"]
            )
    return sessions


def _human_logins(projects: tuple[str, ...], table: Any) -> dict[str, str]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, str] = {}
    for project_id in projects:
        settings = entries.get(project_id, {})
        if "human_login" in settings:
            name = f"projects.{project_id}.human_login"
            configured[project_id] = _string(name, settings["human_login"])
    return configured


def _ask_stale_days(projects: tuple[str, ...], table: Any) -> dict[str, int]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, int] = {}
    for project in projects:
        settings = entries.get(project, {})
        if "ask_stale_days" in settings:
            name = f"projects.{project}.ask_stale_days"
            configured[project] = _integer(name, settings["ask_stale_days"], minimum=0)
    return configured


def _workers(projects: tuple[str, ...], table: Any) -> dict[str, frozenset[str]]:
    configured: dict[str, frozenset[str]] = {}
    if not isinstance(table, dict):
        return configured

    entries = cast("dict[str, dict[str, Any]]", table)
    for project_id in projects:
        workers: Any = entries.get(project_id, {}).get("workers", {})
        if not isinstance(workers, dict):
            raise ConfigError(f"projects.{project_id}.workers must be a table keyed by worker name")
        names = cast("dict[str, Any]", workers)
        for name, value in names.items():
            if not isinstance(value, dict):
                raise ConfigError(f"projects.{project_id}.workers.{name} must be a table")
            try:
                role_family(f"worker:{name}")
            except ValueError as exc:
                raise ConfigError(
                    f"projects.{project_id}.workers.{name}: invalid worker name"
                ) from exc
        configured[project_id] = frozenset(names)
    return configured


def _shared_workers(workers: Mapping[str, frozenset[str]], table: Any) -> dict[str, frozenset[str]]:
    """The workers whose one token many lane sessions use (``shared = true``)."""
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, frozenset[str]] = {}
    for project_id, names in workers.items():
        shared: set[str] = set()
        for name in sorted(names):
            settings = cast("dict[str, Any]", entries[project_id]["workers"][name])
            value: Any = settings.get("shared", False)
            if not isinstance(value, bool):
                raise ConfigError(f"projects.{project_id}.workers.{name}.shared must be a boolean")
            if value:
                shared.add(name)
        configured[project_id] = frozenset(shared)
    return configured


def _switchboards(projects: tuple[str, ...], table: Any) -> dict[str, SwitchboardConfig]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, SwitchboardConfig] = {}
    boards: set[str] = set()
    for project_id in projects:
        project = entries.get(project_id, {})
        if "switchboard" not in project:
            continue
        label = f"projects.{project_id}.switchboard"
        raw_settings = project["switchboard"]
        if not isinstance(raw_settings, dict):
            raise ConfigError(f"{label} must be a table")
        settings = cast("dict[str, Any]", raw_settings)
        board = _string(f"{label}.board", settings.get("board"))
        if (
            not _SLUG.fullmatch(board)
            or board.endswith(("-", "_"))
            or board == "project"
            or board in boards
        ):
            raise ConfigError(f"{label}.board must be a unique canonical relay name")
        boards.add(board)
        command = _string_list(f"{label}.command", settings.get("command"), ("switchboard-relay",))
        senders: dict[str, str] = {}
        for worker, worker_settings in project.get("workers", {}).items():
            if "switchboard_address" in worker_settings:
                address = _string(
                    f"{label} address for {worker}", worker_settings["switchboard_address"]
                )
                if address in senders:
                    raise ConfigError(f"{label} worker addresses must be unique")
                senders[address] = worker
        via_bridge = settings.get("via_bridge", False)
        if not isinstance(via_bridge, bool):
            raise ConfigError(f"{label}.via_bridge must be a boolean")
        configured[project_id] = SwitchboardConfig(board, command, senders, via_bridge)
    return configured


def _embedders(projects: tuple[str, ...], table: Any, base: Path) -> dict[str, EmbedderConfig]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, EmbedderConfig] = {}
    for project_id in projects:
        project = entries.get(project_id, {})
        if "embedder" not in project:
            continue
        label = f"projects.{project_id}.embedder"
        raw_settings = project["embedder"]
        if not isinstance(raw_settings, dict):
            raise ConfigError(f"{label} must be a table")
        settings = cast("dict[str, Any]", raw_settings)
        if set(settings) - {"url", "model", "dimension", "key_file"}:
            raise ConfigError(f"{label} supports url, model, dimension and key_file")
        url = _string(f"{label}.url", settings.get("url"))
        message = f"{label}.url must be an HTTP or HTTPS endpoint without credentials or fragment"
        try:
            endpoint = httpx.URL(url)
            host = endpoint.host
            port = endpoint.port
        except (httpx.InvalidURL, UnicodeError) as exc:
            raise ConfigError(message) from exc
        if (
            endpoint.scheme not in ("http", "https")
            or not host
            or endpoint.userinfo
            or "#" in url
            or (port is not None and not 1 <= port <= 65535)
            or any(char.isspace() for char in host)
        ):
            raise ConfigError(message)
        model = _string(f"{label}.model", settings.get("model"))
        dimension = _integer(f"{label}.dimension", settings.get("dimension"), minimum=1)
        if dimension > 2**63 - 1:
            raise ConfigError(f"{label}.dimension exceeds the SQLite integer range")
        key_file = None
        if "key_file" in settings:
            if endpoint.scheme != "https":
                raise ConfigError(f"{label}.key_file requires an HTTPS endpoint")
            setting = f"{label}.key_file"
            key_path = _string(setting, settings["key_file"])
            if "\0" in key_path:
                raise ConfigError(f"{setting} must not contain a NUL character")
            try:
                key_file = base / Path(key_path).expanduser()
            except RuntimeError:
                raise ConfigError(f"{setting} could not expand the home directory") from None
        configured[project_id] = EmbedderConfig(url, EmbeddingModel(model, dimension), key_file)
    return configured


def _session_readers(
    projects: tuple[str, ...], table: Any, base: Path, sessions: Mapping[str, dict[str, str]]
) -> dict[str, SessionReaderConfig]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, SessionReaderConfig] = {}
    for project_id in projects:
        project = entries.get(project_id, {})
        if "session_reader" not in project:
            continue
        label = f"projects.{project_id}.session_reader"
        raw_settings = project["session_reader"]
        if not isinstance(raw_settings, dict):
            raise ConfigError(f"{label} must be a table")
        settings = cast("dict[str, Any]", raw_settings)
        home = (
            base / Path(_string(f"{label}.claude_home", settings.get("claude_home"))).expanduser()
        )
        support = (
            base / Path(_string(f"{label}.app_support", settings.get("app_support"))).expanduser()
        )
        interval = _integer(f"{label}.poll_seconds", settings.get("poll_seconds", 1), minimum=1)
        configured[project_id] = SessionReaderConfig(
            home.resolve(), support.resolve(), sessions[project_id], interval
        )
    return configured


def _worker_sessions(
    projects: tuple[str, ...], table: Any, drains: Mapping[str, str]
) -> dict[str, dict[str, str]]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, dict[str, str]] = {}
    for project_id in projects:
        sessions: dict[str, str] = {}
        project = entries.get(project_id, {})
        if "session_reader" not in project and project_id not in drains:
            continue
        for worker, settings in project.get("workers", {}).items():
            if "claude_session" not in settings:
                continue
            label = f"projects.{project_id}.workers.{worker}.claude_session"
            session = _string(label, settings["claude_session"])
            if not SESSION_ID.fullmatch(session) or session in sessions:
                raise ConfigError(f"{label}: Claude session IDs must be valid and unique")
            sessions[session] = worker
        configured[project_id] = sessions
    return configured


def _routes(projects: tuple[str, ...], table: Any) -> dict[str, Mapping[str, str]]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, Mapping[str, str]] = {}
    for project_id in projects:
        project = entries.get(project_id, {})
        if "routes" not in project:
            continue
        label = f"projects.{project_id}.routes"
        raw: Any = project["routes"]
        if not isinstance(raw, dict):
            raise ConfigError(f"{label} must be a table of action kinds mapped to lane IDs")
        routes: dict[str, str] = {}
        for action_kind, lane in cast("dict[str, Any]", raw).items():
            try:
                kind = validate_route_label(action_kind, f"{label} action kind")
                routes[kind] = validate_route_label(lane, f"{label}.{kind}")
            except LedgerError as exc:
                raise ConfigError(exc.message) from exc
        configured[project_id] = routes
    return configured


def _delivery_routes(
    projects: tuple[str, ...],
    switchboards: Mapping[str, SwitchboardConfig],
    sessions: Mapping[str, dict[str, str]],
    drains: Mapping[str, str],
) -> dict[str, Mapping[str, DeliveryRoute]]:
    configured: dict[str, Mapping[str, DeliveryRoute]] = {}
    for project_id in projects:
        relay = switchboards.get(project_id)
        routes = {
            worker: DeliveryRoute("switchboard", address)
            for address, worker in (relay.senders.items() if relay is not None else ())
        }
        if project_id in drains:
            for session, worker in sessions[project_id].items():
                # An explicit relay address takes precedence over a session reader mapping.
                routes.setdefault(worker, DeliveryRoute("claude", session))
        configured[project_id] = routes
    return configured


def _openrouter_runs(
    projects: tuple[str, ...], table: Any, base: Path
) -> dict[str, dict[str, OpenRouterRun]]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, dict[str, OpenRouterRun]] = {}
    pins: set[str] = set()
    for project_id in projects:
        raw = entries.get(project_id, {}).get("openrouter")
        if raw is None:
            continue
        label = f"projects.{project_id}.openrouter"
        if not isinstance(raw, dict):
            raise ConfigError(f"{label} must map run IDs to key bindings")
        runs: dict[str, OpenRouterRun] = {}
        for run, entry in cast("dict[str, Any]", raw).items():
            try:
                validate_identity(run, "OpenRouter run ID")
            except LedgerError as exc:
                raise ConfigError(f"{label}: {exc.message}") from None
            if not isinstance(entry, dict) or set(cast("dict[str, Any]", entry)) != {
                "key_file",
                "key_sha256",
            }:
                raise ConfigError(f"{label} run bindings require key_file and key_sha256")
            binding = cast("dict[str, Any]", entry)
            pin = _string(f"{label} key_sha256", binding["key_sha256"])
            if not re.fullmatch(r"[a-fA-F0-9]{64}", pin):
                raise ConfigError(f"{label} key_sha256 must be a 64-digit SHA-256 hex digest")
            pin = pin.lower()
            if pin in pins:
                raise ConfigError("each OpenRouter run must have a unique key pin")
            pins.add(pin)
            path = base / Path(_string(f"{label} key_file", binding["key_file"])).expanduser()
            runs[run] = OpenRouterRun(path, pin)
        configured[project_id] = runs
    return configured


def _github_projects(
    projects: tuple[str, ...], table: Any, base: Path, env: Mapping[str, str]
) -> dict[str, GitHubConfig]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, GitHubConfig] = {}
    names: set[str] = set()
    webhook_names: set[str] = set()
    for project_id in projects:
        project = entries.get(project_id, {})
        if "github" not in project:
            continue
        label = f"projects.{project_id}.github"
        raw_settings = project["github"]
        if not isinstance(raw_settings, dict):
            raise ConfigError(f"{label} must be a table")
        settings = cast("dict[str, Any]", raw_settings)
        repository = _string(f"{label}.repository", settings.get("repository")).lower()
        if not _REPOSITORY.fullmatch(repository) or repository.split("/")[1] in (".", ".."):
            raise ConfigError(f"{label}.repository must be a GitHub owner/repository")
        app = _github_app(settings, label, base)
        token_ref = _token_ref(settings, label)
        if token_ref is not None and app is not None:
            raise ConfigError(f"{label}.token_ref and app cannot be combined")
        if app is None and token_ref is None:
            name = github_secret_name(project_id)
            if name in names:
                raise ConfigError(f"{label} credential environment variable must be unique")
            names.add(name)
        token_file = None
        if "token_file" in settings:
            token_file = (
                base / Path(_string(f"{label}.token_file", settings["token_file"])).expanduser()
            )
        api_url = _string(f"{label}.api_url", settings.get("api_url", GITHUB_API)).rstrip("/")
        if not is_github_api_url(api_url):
            raise ConfigError(f"{label}.api_url must be the GitHub API or a loopback fixture")
        if app is not None and api_url != GITHUB_API:
            raise ConfigError(f"{label}.app requires the GitHub HTTPS API origin")
        poll_seconds = _integer(
            f"{label}.poll_seconds", settings.get("poll_seconds", 60), minimum=1
        )
        webhook_file, webhook_ref = _webhook_secret(settings, label, base)
        webhook_name = webhook_secret_name(project_id)
        if env.get(webhook_name, "").strip():
            # Only the name is looked at here; the daemon reads the secret.
            if webhook_file is not None or webhook_ref is not None:
                raise ConfigError(
                    f"{label} has a webhook secret in {webhook_name} and in its settings; "
                    "use one source"
                )
            if webhook_name in webhook_names:
                raise ConfigError(f"{label} webhook secret environment variable must be unique")
            webhook_names.add(webhook_name)
        configured[project_id] = GitHubConfig(
            repository,
            token_file,
            api_url,
            poll_seconds,
            _string_list(f"{label}.image_jobs", settings.get("image_jobs"), ()),
            _merge_gate_policy(label, settings, poll_seconds, repository),
            app,
            token_ref,
            _rate_floor(f"{label}.rate_floor", settings.get("rate_floor")),
            webhook_file,
            webhook_ref,
        )
    return configured


def _webhook_secret(
    settings: dict[str, Any], label: str, base: Path
) -> tuple[Path | None, str | None]:
    """The signing secret's mounted file or secret-manager reference; at most one."""
    if "webhook_secret_file" in settings and "webhook_secret_ref" in settings:
        raise ConfigError(f"{label}.webhook_secret_file and webhook_secret_ref cannot be combined")
    if "webhook_secret_file" in settings:
        name = f"{label}.webhook_secret_file"
        return base / Path(_string(name, settings["webhook_secret_file"])).expanduser(), None
    if "webhook_secret_ref" in settings:
        reference = _string(f"{label}.webhook_secret_ref", settings["webhook_secret_ref"])
        if reference_scheme(reference) not in SECRET_REFERENCE_SCHEMES:
            known = ", ".join(f"{name}://" for name in sorted(SECRET_REFERENCE_SCHEMES))
            raise ConfigError(
                f"{label}.webhook_secret_ref must be a secret-manager reference ({known})"
            )
        return None, reference
    return None, None


def _rate_floor(name: str, value: Any) -> RateFloor:
    """A request count (0 turns the floor off) or a share of the limit such as ``"20%"``."""
    if value is None:
        return RateFloor()
    if isinstance(value, str) and value.strip().endswith("%"):
        try:
            percent = float(value.strip()[:-1])
        except ValueError:
            percent = -1.0
        if 0 <= percent < 100:
            return RateFloor(None, percent / 100)
    elif not isinstance(value, bool) and isinstance(value, int) and value >= 0:
        return RateFloor(value)
    raise ConfigError(
        f"{name} must be a request count (0 turns the floor off) or a share such as "
        f'"20%" of the limit, got {value!r}'
    )


def _token_ref(settings: dict[str, Any], label: str) -> str | None:
    if "token_ref" not in settings:
        return None
    if "token_file" in settings:
        raise ConfigError(f"{label}.token_ref and token_file cannot be combined")
    reference = _string(f"{label}.token_ref", settings["token_ref"])
    scheme = reference_scheme(reference)
    if scheme not in SECRET_REFERENCE_SCHEMES:
        known = ", ".join(f"{name}://" for name in sorted(SECRET_REFERENCE_SCHEMES))
        raise ConfigError(f"{label}.token_ref must be a secret-manager reference ({known})")
    return reference


def _github_app(settings: dict[str, Any], label: str, base: Path) -> GitHubAppConfig | None:
    if "app" not in settings:
        return None
    label = f"{label}.app"
    raw = settings["app"]
    if not isinstance(raw, dict):
        raise ConfigError(f"{label} must be a table")
    if "token_file" in settings:
        raise ConfigError(f"{label} and token_file cannot be combined")
    app = cast("dict[str, Any]", raw)
    if app.keys() != {"client_id", "installation_id", "private_key_file"}:
        raise ConfigError(f"{label} requires client_id, installation_id, and private_key_file")
    client_id = _string(f"{label}.client_id", app["client_id"])
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", client_id):
        raise ConfigError(f"{label}.client_id must be a GitHub App client ID")
    installation = _integer(f"{label}.installation_id", app["installation_id"], minimum=1)
    if installation > 2**63 - 1:
        raise ConfigError(f"{label}.installation_id is too large")
    key = Path(_string(f"{label}.private_key_file", app["private_key_file"])).expanduser()
    return GitHubAppConfig(client_id, installation, base / key)


def _positive_github_id(label: str, value: Any) -> int:
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise ConfigError(f"{label} must be a positive GitHub integer ID")
    return value


def _opening_head(label: str, repository: str, value: Any) -> OpeningHeadAttestation:
    required = {"repository", "pull_number", "pull_id", "created_at", "head_sha"}
    if not isinstance(value, dict) or value.keys() != required:
        raise ConfigError(
            f"{label} requires repository, pull_number, pull_id, created_at, and head_sha"
        )
    entry = cast("dict[str, Any]", value)
    if _string(f"{label}.repository", entry["repository"]).lower() != repository:
        raise ConfigError(f"{label}.repository must match the project's GitHub repository")
    sha = _string(f"{label}.head_sha", entry["head_sha"])
    if not valid_git_sha(sha):
        raise ConfigError(f"{label}.head_sha must be a full lowercase Git SHA")
    created_at = _string(f"{label}.created_at", entry["created_at"])
    try:
        created_at = format_time(datetime.fromisoformat(created_at))
    except ValueError, OverflowError:
        raise ConfigError(f"{label}.created_at must be a timestamp with a UTC offset") from None
    return OpeningHeadAttestation(
        repository,
        _positive_github_id(f"{label}.pull_number", entry["pull_number"]),
        _positive_github_id(f"{label}.pull_id", entry["pull_id"]),
        created_at,
        sha,
    )


def _kodus_policy(
    label: str, repository: str, settings: dict[str, Any]
) -> KodusReviewPolicy | None:
    if "kodus_review" not in settings:
        return None
    label = f"{label}.kodus_review"
    raw = settings["kodus_review"]
    if not isinstance(raw, dict):
        raise ConfigError(f"{label} must be a table")
    table = cast("dict[str, Any]", raw)
    identity = {"app_id", "app_slug", "check_name"}
    if not identity <= table.keys() <= identity | {"opening_heads"}:
        raise ConfigError(f"{label} requires app_id, app_slug, and check_name")
    slug = _string(f"{label}.app_slug", table["app_slug"])
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", slug):
        raise ConfigError(f"{label}.app_slug must be a lowercase GitHub App slug")
    name = _string(f"{label}.check_name", table["check_name"])
    opening_heads = table.get("opening_heads", [])
    if not isinstance(opening_heads, list):
        raise ConfigError(f"{label}.opening_heads must be an array of tables")
    attestations = tuple(
        _opening_head(f"{label}.opening_heads[{index}]", repository, entry)
        for index, entry in enumerate(cast("list[Any]", opening_heads))
    )
    if len({entry.pull_number for entry in attestations}) != len(attestations) or len(
        {entry.pull_id for entry in attestations}
    ) != len(attestations):
        raise ConfigError(f"{label}.opening_heads contains duplicate pull identity")
    return KodusReviewPolicy(
        _positive_github_id(f"{label}.app_id", table["app_id"]), slug, name, attestations
    )


def _merge_gate_policy(
    label: str, settings: dict[str, Any], poll_seconds: int, repository: str
) -> GatePolicy:
    minimum = (
        _integer(f"{label}.min_checks", settings["min_checks"], minimum=1)
        if "min_checks" in settings
        else None
    )
    ignored = settings.get("ignore_checks", [])
    if not isinstance(ignored, list) or not all(
        isinstance(name, str) and name for name in cast("list[Any]", ignored)
    ):
        raise ConfigError(f"{label}.ignore_checks must be a list of nonempty check names")
    required = settings.get("required_checks", [])
    if not isinstance(required, list) or not all(
        isinstance(name, str) and name for name in cast("list[Any]", required)
    ):
        raise ConfigError(f"{label}.required_checks must be a list of nonempty check names")
    wait_for_main_tip = settings.get("wait_for_main_tip", False)
    if type(wait_for_main_tip) is not bool:
        raise ConfigError(f"{label}.wait_for_main_tip must be a Boolean")
    grace_seconds = _integer(
        f"{label}.main_tip_grace_seconds",
        settings.get("main_tip_grace_seconds", DEFAULT_MAIN_TIP_GRACE_SECONDS),
        minimum=1,
    )
    try:
        main_tip_grace = timedelta(seconds=grace_seconds)
    except OverflowError:
        raise ConfigError(f"{label}.main_tip_grace_seconds is too large") from None
    workflow = None
    if "ci_workflow" in settings:
        raw_workflow = settings["ci_workflow"]
        workflow = _string(
            f"{label}.ci_workflow", str(raw_workflow) if type(raw_workflow) is int else raw_workflow
        )
        if not _WORKFLOW.fullmatch(workflow) or (
            workflow.isdecimal() and int(workflow) > 2**63 - 1
        ):
            raise ConfigError(f"{label}.ci_workflow must be a workflow filename or positive ID")
    fix_label = (
        _string(f"{label}.fix_label", settings["fix_label"]) if "fix_label" in settings else None
    )
    raw_logins = settings.get("authorized_label_logins", [])
    if not isinstance(raw_logins, list) or not all(
        isinstance(login, str) and _GITHUB_LOGIN.fullmatch(login)
        for login in cast("list[Any]", raw_logins)
    ):
        raise ConfigError(f"{label}.authorized_label_logins must be a list of GitHub logins")
    controller_merges = settings.get("controller_merges", False)
    if type(controller_merges) is not bool:
        raise ConfigError(f"{label}.controller_merges must be a Boolean")
    merge_method = settings.get("merge_method", "merge")
    if merge_method not in ("merge", "squash", "rebase"):
        raise ConfigError(f"{label}.merge_method must be merge, squash, or rebase")
    skip_label = (
        _string(f"{label}.skip_label", settings["skip_label"]) if "skip_label" in settings else None
    )
    try:
        return GatePolicy(
            minimum,
            tuple(cast("list[str]", ignored)),
            max_age=timedelta(seconds=FRESHNESS_INTERVALS * poll_seconds),
            pull_max_age=timedelta(seconds=(RECONCILE_EVERY + 2) * poll_seconds),
            ci_workflow=workflow,
            fix_label=fix_label,
            authorized_label_logins=tuple(login.lower() for login in cast("list[str]", raw_logins)),
            skip_label=skip_label,
            merge_method=merge_method,
            controller_merges=controller_merges,
            kodus_review=_kodus_policy(label, repository, settings),
            required_checks=tuple(cast("list[str]", required)),
            wait_for_main_tip=wait_for_main_tip,
            main_tip_grace=main_tip_grace,
        )
    except OverflowError:
        raise ConfigError(f"{label}.poll_seconds is too large for the merge gate") from None


def _watchers(
    projects: tuple[str, ...], table: Any, drain_sessions: Mapping[str, str]
) -> dict[str, tuple[str, ...]]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, tuple[str, ...]] = {}
    for project_id in projects:
        value: Any = entries.get(project_id, {}).get("watchers")
        if value is None:
            configured[project_id] = (
                ("orchestrator", "clerk", "drain")
                if project_id in drain_sessions
                else ("orchestrator", "clerk")
            )
            continue
        label = f"projects.{project_id}.watchers"
        if value == []:
            configured[project_id] = ()
            continue
        roles = _string_list(label, value, ())
        try:
            if any(role_family(role) == "system" for role in roles):
                raise ValueError("system cannot watch")
        except ValueError as exc:
            raise ConfigError(f"{label}: {exc}") from None
        configured[project_id] = tuple(dict.fromkeys(roles))
    return configured


def _ticket_trees(
    projects: tuple[str, ...], table: Any, base: Path
) -> dict[str, tuple[Path, Path]]:
    sources: dict[str, tuple[Path, Path]] = {}
    if not isinstance(table, dict):
        return sources
    entries = cast("dict[str, dict[str, Any]]", table)
    for project_id in projects:
        settings = entries.get(project_id, {})
        if "ticket_tree" in settings:
            field_name = f"projects.{project_id}"
            tree = (
                base
                / Path(_string(f"{field_name}.ticket_tree", settings["ticket_tree"])).expanduser()
            ).resolve()
            if "bmad_installation" not in settings:
                raise ConfigError(
                    f"{field_name}.bmad_installation must name a trusted BMad installation"
                )
            installation = (
                base
                / Path(
                    _string(f"{field_name}.bmad_installation", settings["bmad_installation"])
                ).expanduser()
            ).resolve()
            sources[project_id] = tree, installation
    return sources


def _brief_settings(projects: tuple[str, ...], table: Any) -> dict[str, BriefSettings]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    configured: dict[str, BriefSettings] = {}
    defaults = BriefSettings()
    for project_id in projects:
        project = entries.get(project_id, {})
        if "brief" not in project:
            continue
        label = f"projects.{project_id}.brief"
        settings = project["brief"]
        if not isinstance(settings, dict):
            raise ConfigError(f"{label} must be a table")
        settings = cast("dict[str, Any]", settings)
        if settings.keys() - {"template", "plan", "result", "standing_rules"}:
            raise ConfigError(f"{label} supports template, plan, result, and standing_rules")
        template = settings.get("template", defaults.template)
        if not isinstance(template, str) or not template.strip():
            raise ConfigError(f"{label}.template must be a non-empty string")
        rules = settings.get("standing_rules", [])
        if not isinstance(rules, list):
            raise ConfigError(f"{label}.standing_rules must be a list of strings")
        try:
            configured[project_id] = BriefSettings(
                template=template,
                plan=_string(f"{label}.plan", settings.get("plan", defaults.plan)),
                result=_string(f"{label}.result", settings.get("result", defaults.result)),
                standing_rules=tuple(
                    _string(f"{label}.standing_rules", rule) for rule in cast("list[Any]", rules)
                ),
            )
        except ValueError as exc:
            raise ConfigError(f"{label}.template {exc}") from None
    return configured


def _github_work_items(
    projects: tuple[str, ...], table: Any, base: Path, github: Mapping[str, GitHubConfig]
) -> tuple[dict[str, tuple[str, Path]], dict[str, GitHubIssuesConfig]]:
    entries = cast("dict[str, dict[str, Any]]", table if isinstance(table, dict) else {})
    trees: dict[str, tuple[str, Path]] = {}
    issues: dict[str, GitHubIssuesConfig] = {}
    for project_id in projects:
        project = entries.get(project_id, {})
        configured = project.keys() & {"ticket_tree", "github_ticket_tree", "github_issues"}
        label = f"projects.{project_id}"
        if len(configured) > 1:
            raise ConfigError(f"{label} must select one work-item source")
        if not configured or "ticket_tree" in configured:
            continue
        if project_id not in github:
            raise ConfigError(f"{label} needs GitHub configuration for its work-item source")
        installation = (
            base
            / Path(
                _string(f"{label}.bmad_installation", project.get("bmad_installation"))
            ).expanduser()
        ).resolve()
        if "github_ticket_tree" in configured:
            tree = _string(f"{label}.github_ticket_tree", project["github_ticket_tree"])
            try:
                validate_tree_path(tree)
            except ValueError:
                raise ConfigError(
                    f"{label}.github_ticket_tree must be a repository-relative path"
                ) from None
            trees[project_id] = tree, installation
            continue
        settings = project["github_issues"]
        if not isinstance(settings, dict):
            raise ConfigError(f"{label}.github_issues must be a table")
        settings = cast("dict[str, Any]", settings)
        if settings.keys() - {"store_config", "milestone"}:
            raise ConfigError(f"{label}.github_issues supports store_config and milestone")
        store = (
            base
            / Path(
                _string(f"{label}.github_issues.store_config", settings.get("store_config"))
            ).expanduser()
        ).resolve()
        milestone = (
            _integer(f"{label}.github_issues.milestone", settings["milestone"], minimum=1)
            if "milestone" in settings
            else None
        )
        starter = installation / ".agents/skills/bmad-agent-po/config/github-ticketing.toml"
        issues[project_id] = GitHubIssuesConfig(starter, store, milestone)
    return trees, issues
