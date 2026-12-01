"""Resolve an ``op://`` reference with the 1Password CLI (``op read``)."""

from __future__ import annotations

import asyncio
import contextlib

from plotroom.ports.secrets import (
    ONE_PASSWORD_SCHEME,
    SecretResolutionError,
    reference_scheme,
)

MAX_SECRET_BYTES = 16 * 1024
# Long enough for a person to answer the secret manager's approval prompt.
RESOLVE_TIMEOUT_SECONDS = 120.0


async def _stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    await process.wait()


class OnePasswordResolver:
    """Read a reference with the 1Password CLI; the desktop app asks the person to approve."""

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
            await _stop(process)
            raise SecretResolutionError("1Password did not answer in time") from None
        except BaseException:
            await asyncio.shield(_stop(process))  # cancelled while waiting: leave no child behind
            raise
        if process.returncode != 0:
            raise SecretResolutionError("1Password could not read the reference")
        if len(stdout) > MAX_SECRET_BYTES:
            raise SecretResolutionError("the referenced secret is too large")
        try:
            return stdout.decode("utf-8").strip()
        except UnicodeError:
            raise SecretResolutionError("the referenced secret is not text") from None
