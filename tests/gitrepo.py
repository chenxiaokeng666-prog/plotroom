"""Real git repositories with linked worktrees, for tests, untouched by the user's git settings."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


def git(directory: Path, *arguments: str) -> None:
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(
        ["git", "-C", str(directory), *arguments], check=True, capture_output=True, env=env
    )


def make_repository(directory: Path, *init: str) -> Path:
    """A repository on ``main`` with one commit; returns its resolved root."""
    directory.mkdir(parents=True)
    git(directory, "init", "--quiet", "--initial-branch=main", *init)
    git(directory, "config", "user.name", "Fixture")
    git(directory, "config", "user.email", "fixture@example.org")
    git(directory, "config", "commit.gpgsign", "false")
    git(directory, "commit", "--quiet", "--allow-empty", "-m", "fixture")
    return directory.resolve()


def add_worktree(repository: Path, directory: Path, branch: str) -> Path:
    git(repository, "worktree", "add", "--quiet", "-b", branch, str(directory))
    return directory.resolve()
