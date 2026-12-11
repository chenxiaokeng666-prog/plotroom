"""Issue references a project accepts: ``#42``, ``42`` and ``owner/repository#42``."""


def issue_number(repository: str, ref: str) -> int | None:
    """Resolve numeric or GitHub-qualified refs against this project only."""
    owner, separator, number = ref.rpartition("#")
    if separator and owner and owner.casefold() != repository.casefold():
        return None
    if not number.isascii() or not number.isdecimal() or len(number) > 19:
        return None
    result = int(number)
    return result if 0 < result <= 2**63 - 1 else None


def issue_key(repository: str | None, ref: str) -> str:
    """One key per issue of this project, so ``#42`` and ``owner/repository#42`` meet.

    A ref without ``#`` is its own key: in a project whose work items come from a BMad tree, a bare
    ``1`` names a ticket, not issue 1. So is a ref that names another repository or no issue.
    """
    if repository is not None and "#" in ref and (number := issue_number(repository, ref)):
        return f"#{number}"
    return ref
