"""A GitHub credential named by a secret-manager reference and resolved by the daemon."""

import asyncio
from time import monotonic
from typing import NoReturn

from plotroom.adapters.github import GitHubUnavailable
from plotroom.ports.secrets import SecretResolutionError, SecretResolver

# After a failed resolution, answer from the failure instead of prompting again at once.
FAILURE_COOLDOWN_SECONDS = 30.0


class ReferencedGitHubCredential:
    """Resolve the token once, keep it in memory, and resolve again only after GitHub rejects it.

    Concurrent callers share one resolution, so one approval covers every poller. The token is
    never written anywhere; a failed resolution is not cached beyond a short cooldown.
    """

    def __init__(self, reference: str, resolver: SecretResolver) -> None:
        self._reference = reference
        self._resolver = resolver
        self._token: str | None = None
        self._failure: tuple[float, str] | None = None
        self._lock = asyncio.Lock()

    async def token(self) -> str:
        async with self._lock:
            if self._token is not None:
                return self._token
            if self._failure is not None and monotonic() < self._failure[0]:
                raise GitHubUnavailable(self._failure[1])
            try:
                candidate = (await self._resolver.resolve(self._reference)).strip()
            except SecretResolutionError as exc:
                self._fail(f"GitHub token reference could not be resolved ({exc})")
            except Exception:
                self._fail("GitHub token reference could not be resolved (resolver error)")
            if (
                not candidate
                or not candidate.isascii()
                or not candidate.isprintable()
                or any(c.isspace() for c in candidate)
            ):
                self._fail("GitHub token reference did not resolve to a usable token")
            self._failure = None
            self._token = candidate
            return candidate

    def _fail(self, reason: str) -> NoReturn:
        self._failure = (monotonic() + FAILURE_COOLDOWN_SECONDS, reason)
        raise GitHubUnavailable(reason) from None

    async def reject(self, token: str) -> None:
        """GitHub answered 401 for this token: drop it and resolve again after a cooldown.

        This takes no lock, because it runs in a response hook while a resolution may be waiting
        on a person. The cooldown keeps a revoked token from prompting on every poll.
        """
        if self._token == token:
            self._token = None
            self._failure = (
                monotonic() + FAILURE_COOLDOWN_SECONDS,
                "GitHub rejected the resolved token; resolving the reference again shortly",
            )
