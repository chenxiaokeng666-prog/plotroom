"""Resolve a secret-manager reference to its value, only in memory and only when asked.

A reference such as ``op://Vault/Item/field`` names a secret without holding it, so a config
file can be shared and ``serve`` needs no wrapper that puts the token in its environment. The
resolver may prompt the person once (the 1Password desktop app asks for approval); callers keep
the value for the life of the process rather than resolving it again on every poll.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Protocol

ONE_PASSWORD_SCHEME = "op"  # noqa: S105 - a URI scheme, not a password
MAX_REFERENCE_LENGTH = 512
MAX_SECRET_BYTES = 16 * 1024
# Long enough for a person to answer the secret manager's approval prompt.
RESOLVE_TIMEOUT_SECONDS = 120.0


class SecretResolutionError(Exception):
    """A reference could not be resolved. The message names a cause, never a secret."""


class SecretResolver(Protocol):
    async def resolve(self, reference: str) -> str: ...


def reference_scheme(reference: str) -> str | None:
    """The scheme of a well-formed reference, or None."""
    scheme, separator, rest = reference.partition("://")
    if (
        not separator
        or not scheme.isalpha()
        or not rest
        or len(reference) > MAX_REFERENCE_LENGTH
        or not reference.isprintable()
        or "\n" in reference
    ):
        return None
    return scheme.lower()


class OnePasswordResolver:
    """Read an ``op://`` reference with the 1Password CLI (``op read``)."""

    def __init__(
        self, command: tuple[str, ...] = ("op",), timeout: float = RESOLVE_TIMEOUT_SECONDS
    ) -> None:
        self._command = command
        self._timeout = timeout

    async def resolve(self, reference: str) -> str:
        if reference_scheme(reference) != ONE_PASSWORD_SCHEME:
            raise SecretResolutionError("not a 1Password reference")
        try:
            process = await asyncio.create_subprocess_exec(
                *self._command,
                "read",
                "--no-newline",
                reference,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            raise SecretResolutionError("the 1Password CLI could not be started") from None
        try:
            async with asyncio.timeout(self._timeout):
                stdout, _ = await process.communicate()
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            raise SecretResolutionError("1Password did not answer in time") from None
        if process.returncode != 0:
            raise SecretResolutionError("1Password could not read the reference")
        if len(stdout) > MAX_SECRET_BYTES:
            raise SecretResolutionError("the referenced secret is too large")
        try:
            return stdout.decode("utf-8").strip()
        except UnicodeError:
            raise SecretResolutionError("the referenced secret is not text") from None
