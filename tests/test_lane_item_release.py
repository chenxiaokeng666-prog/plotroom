"""lane_start names the lane holding an item, and a finished lane releases its items."""

from pathlib import Path
from typing import Any

import pytest

from fakes import FixedClock
from plotroom.core import lanes as lanes_module
from plotroom.core.events import LedgerError
from plotroom.core.ledger import Ledger
from test_checklist_lifecycle import LANE, SHA, STEPS
from test_trigger_actions import open_ledger, pull


async def hold(ledger: Ledger, steps: list[dict[str, str]] | None) -> None:
    """The lane holds two work items and is ready on PR 1, with ``steps`` as its checklist."""
    await ledger.execute(
        "orchestrator",
        "lane_start",
        "start",
        {"lane": LANE, "worker": "desktop", "branch": "branch-1", "work_items": ["T-1", "T-2"]},
    )
    await pull(ledger, 1, state="open")
    ready: dict[str, object] = {"lane": LANE, "pr": 1, "head_sha": SHA}
    if steps is not None:
        ready["checklist"] = steps
    await ledger.execute("worker:desktop", "lane_ready", "ready", ready)


async def start_next(ledger: Ledger, *items: str) -> None:
    await ledger.execute(
        "orchestrator",
        "lane_start",
        f"next-{'-'.join(items)}",
        {"lane": "next", "worker": "relay", "branch": "branch-2", "work_items": list(items)},
    )


async def refusal(ledger: Ledger, *items: str) -> str:
    with pytest.raises(LedgerError) as raised:
        await start_next(ledger, *items)
    assert raised.value.code == "conflict"
    return raised.value.message


HELD = (
    "work items are already assigned: 'T-1' (lane 'post-merge'); a lane releases its items when "
    "it is archived, or when its PR has merged and its checklist has no open steps (a lane with "
    "no checklist keeps them until it is archived)"
)


async def test_the_refusal_names_each_item_and_its_lane(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await hold(ledger, STEPS)
        assert await refusal(ledger, "T-1", "T-3") == HELD
        assert (await refusal(ledger, "T-2", "T-1")).startswith(
            "work items are already assigned: 'T-2' (lane 'post-merge'), 'T-1' (lane 'post-merge');"
        )


async def test_an_unmerged_lane_keeps_its_items(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await hold(ledger, [])
        assert await refusal(ledger, "T-1") == HELD


async def test_a_merged_lane_with_open_steps_keeps_its_items(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await hold(ledger, STEPS)
        await pull(ledger, 1)
        await ledger.execute(
            "worker:desktop", "checklist_done", "one", {"lane": LANE, "step_id": 1}
        )
        assert await refusal(ledger, "T-1") == HELD


async def test_a_merged_lane_without_a_checklist_keeps_its_items(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await hold(ledger, None)
        await pull(ledger, 1)
        assert await refusal(ledger, "T-1") == HELD  # #382: no checklist proves the work done


@pytest.mark.parametrize("steps", [[], STEPS])
async def test_a_finished_lane_releases_its_items(
    tmp_path: Path, steps: list[dict[str, str]]
) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await hold(ledger, steps)
        await pull(ledger, 1)
        for index in range(1, len(steps) + 1):
            await ledger.execute(
                "worker:desktop", "checklist_done", f"s{index}", {"lane": LANE, "step_id": index}
            )
        await start_next(ledger, "T-1")
        *_, lanes = await ledger.read_board("orchestrator")
        assert {lane.id: lane.work_items for lane in lanes} == {
            LANE: ("T-1", "T-2"),  # still held until archived, but not against a new lane
            "next": ("T-1",),
        }
        # With a finished and an unfinished holder, the refusal names the unfinished one only.
        with pytest.raises(LedgerError, match=r"assigned: 'T-1' \(lane 'next'\);"):
            await ledger.execute(
                "orchestrator",
                "lane_start",
                "third",
                {"lane": "third", "worker": "relay", "branch": "branch-3", "work_items": ["T-1"]},
            )


async def test_an_item_listed_twice_is_named_once(tmp_path: Path) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await ledger.execute(
            "orchestrator",
            "lane_start",
            "twice",
            {"lane": LANE, "worker": "desktop", "branch": "branch-1", "work_items": ["T-1", "T-1"]},
        )
        assert (await refusal(ledger, "T-1", "T-1")).startswith(
            "work items are already assigned: 'T-1' (lane 'post-merge'); "
        )


async def test_each_holding_lane_is_judged_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with open_ledger(tmp_path, FixedClock()) as ledger:
        await hold(ledger, STEPS)
        judged: list[str] = []
        original = lanes_module.lane_finished

        async def counted(uow: Any, lane: str) -> bool:
            judged.append(lane)
            return await original(uow, lane)

        monkeypatch.setattr(lanes_module, "lane_finished", counted)
        await refusal(ledger, "T-1", "T-2")
        assert judged == [LANE]
