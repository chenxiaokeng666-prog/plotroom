"""next pages through one item kind, and refuses a kind it does not know."""

from pathlib import Path

import pytest

from fakes import FixedClock
from plotroom.adapters.store_sqlite import SqliteStore
from plotroom.core.catalog import build_catalog
from plotroom.core.events import LedgerError
from plotroom.core.ledger import Ledger
from plotroom.core.merge_flakes import FLAKE_CANDIDATE
from plotroom.core.next_items import ItemKind


async def test_next_filters_by_kind_and_refuses_an_unknown_one(tmp_path: Path) -> None:
    store = SqliteStore("demo", tmp_path)
    await store.migrate()
    catalog = build_catalog()
    catalog.register_item(ItemKind("fixture", 1, True, ("Inspect",)))
    ledger = Ledger(store, catalog, FixedClock())
    ledger.start()
    try:
        for index in range(3):
            await ledger.run(
                "system",
                lambda uow, index=index: uow.raise_item(
                    FLAKE_CANDIDATE, f"flake-{index}", "clerk", {}
                ),
            )
            await ledger.run(
                "system",
                lambda uow, index=index: uow.raise_item("fixture", f"other-{index}", "clerk", {}),
            )
        _, everything = await ledger.read_next("clerk", 0, 10)
        assert [item.kind for item in everything][:2] == ["fixture", "fixture"]  # rank first
        _, flakes = await ledger.read_next("clerk", 0, 10, FLAKE_CANDIDATE)
        assert [item.subject_ref for item in flakes] == ["flake-0", "flake-1", "flake-2"]
        _, page = await ledger.read_next("clerk", 1, 1, FLAKE_CANDIDATE)
        assert [item.subject_ref for item in page] == ["flake-1"]  # offsets count that kind
        _, none = await ledger.read_next("worker:other", 0, 10, FLAKE_CANDIDATE)
        assert none == []  # visibility still applies
        with pytest.raises(LedgerError) as refused:
            await ledger.read_next("clerk", 0, 10, "core.flake_candidate")
        assert refused.value.code == "invalid"
        assert refused.value.message.startswith(
            "unknown item kind 'core.flake_candidate'; the item kinds are: "
        )
        assert ", flake_candidate, " in refused.value.message
    finally:
        await ledger.stop()
        await store.close()
