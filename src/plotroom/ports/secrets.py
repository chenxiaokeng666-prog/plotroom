"""The port for resolving a secret-manager reference to its value (AD-12).

A reference such as ``op://Vault/Item/field`` names a secret without holding it, so a config
file can be shared and ``serve`` needs no wrapper that puts the token in its environment. The
resolver may prompt the person once (the 1Password desktop app asks for approval); callers keep
the value for the life of the process rather than resolving it again on every poll.
"""

from __future__ import annotations

from typing import Protocol

ONE_PASSWORD_SCHEME = "op"  # noqa: S105 - a URI scheme, not a password
MAX_REFERENCE_LENGTH = 512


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
