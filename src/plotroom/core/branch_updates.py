"""Fixture branch updates staged and reconciled in the project writer."""

from dataclasses import dataclass, replace
from datetime import datetime

from plotroom.core.actions import BRANCH_UPDATE, Action, finish_action, record_attempt
from plotroom.core.events import Event, FieldSpec, NewEvent
from plotroom.core.lanes import Lane
from plotroom.core.merge_gate import (
    STALE_CI,
    GatePolicy,
    GateSnapshot,
    current_label_evidence,
    determine_main_verdict,
    evaluate_gate,
)
from plotroom.core.merge_lane import lane_matches_branch
from plotroom.core.merge_overlap import ALLOW_OVERLAP
from plotroom.core.unit_of_work import UnitOfWork
from plotroom.ports.github_write import BranchUpdateReceipt

BRANCH_UPDATE_STAGED = "core.branch_update_staged"
BRANCH_UPDATE_AUTHORIZED = "core.branch_update_authorized"
BRANCH_UPDATE_ATTEMPT_PIN = "core.branch_update_attempt_pin"
BRANCH_UPDATE_DECLINED = "core.branch_update_declined"
BRANCH_UPDATED = "core.branch_updated"
BRANCH_UPDATE_CONFLICT = "branch_update_conflict"
BRANCH_UPDATE_RECONCILIATION = "branch_update_reconciliation"
BRANCH_UPDATE_FIELDS = (
    FieldSpec("repository", "str"),
    FieldSpec("number", "int"),
    FieldSpec("head_sha", "str"),
)

BRANCH_UPDATED_FIELDS = (*BRANCH_UPDATE_FIELDS, FieldSpec("main_sha", "str"))
BRANCH_UPDATE_AUTHORIZED_FIELDS = (
    *BRANCH_UPDATED_FIELDS,
    FieldSpec("action_key", "str"),
    FieldSpec("calls_before", "int"),
)


@dataclass(frozen=True)
class BranchUpdate:
    repository: str
    number: int
    branch: str
    head_sha: str
    main_sha: str

    @property
    def key(self) -> str:
        return f"{BRANCH_UPDATE}:{self.number}:{self.head_sha}"


def eligible_branch_update(
    snapshot: GateSnapshot, policy: GatePolicy, now: datetime
) -> BranchUpdate | None:
    pull = snapshot.pull
    labels = current_label_evidence(snapshot, policy, now)
    if (
        pull is None
        or pull.draft is not False
        or pull.head_repository != pull.repository
        or snapshot.earlier_pull is not None
        or snapshot.ambiguous_lane
        or labels is None
        or (
            ALLOW_OVERLAP in labels.attributes["labels"]
            and ALLOW_OVERLAP not in labels.attributes["label_provenance"]
        )
    ):
        return None
    # The project capacity hold applies to merges. Rule 4 still uses this PR's gate evidence.
    verdict = evaluate_gate(replace(snapshot, detail_capacity_exceeded=False), policy, now)
    if not verdict.reasons or verdict.reasons[0].code != STALE_CI:
        return None
    main = determine_main_verdict(snapshot, policy, now)
    if main.kind != "green" or main.head_sha is None:
        return None
    return BranchUpdate(pull.repository, pull.number, pull.branch, pull.head_sha, main.head_sha)


async def stage_branch_update(uow: UnitOfWork, update: BranchUpdate) -> bool:
    payload = {
        "repository": update.repository,
        "number": update.number,
        "head_sha": update.head_sha,
    }
    cause = await uow.append(NewEvent("core", BRANCH_UPDATE_STAGED, update.key, payload))
    if not cause.created:
        return False
    await uow.enqueue_action(
        cause.event,
        BRANCH_UPDATE,
        {**payload, "branch": update.branch, "bound_receipt": True},
        stable_key=update.key,
    )
    return True


async def authorize_branch_update(
    uow: UnitOfWork,
    action: Action,
    update: BranchUpdate,
    *,
    calls_before: int,
    after_unsent: bool = False,
) -> tuple[Action, Event] | None:
    """Authorize one submission; None when this evidence was already authorized.

    Evidence that was sent once, under any of its keys, is never authorized again. After a
    decline that sent nothing (a freeze or a gate move between authorization and submission),
    the same evidence may be authorized again: the key then also names the attempt.
    """
    base = f"{action.key}:{update.main_sha}"
    for earlier in (base, *(f"{base}:{n}" for n in range(1, action.attempts + 1))):
        declined = await uow.find_event("core", BRANCH_UPDATE_DECLINED, earlier)
        if declined is not None and declined.fields["sent"]:
            return None  # this evidence was sent once already
    key = f"{base}:{action.attempts}" if after_unsent else base
    fields = {
        "action_key": action.key,
        "repository": update.repository,
        "number": update.number,
        "head_sha": update.head_sha,
        "main_sha": update.main_sha,
        "calls_before": calls_before,
    }
    result = await uow.append(NewEvent("core", BRANCH_UPDATE_AUTHORIZED, key, fields))
    if not result.created:
        return None
    attempted = await record_attempt(uow, action)
    await uow.append(
        NewEvent(
            "core",
            BRANCH_UPDATE_ATTEMPT_PIN,
            f"{action.key}:{attempted.attempts}",
            {"authorization": key},
        )
    )
    return attempted, result.event


async def previous_branch_update(uow: UnitOfWork, action: Action) -> Event | None:
    if not action.attempts:
        return None
    pointer = await uow.find_event(
        "core", BRANCH_UPDATE_ATTEMPT_PIN, f"{action.key}:{action.attempts}"
    )
    if pointer is None:
        return None
    return await uow.find_event("core", BRANCH_UPDATE_AUTHORIZED, pointer.fields["authorization"])


def receipt_matches(receipt: object, authorization: Event) -> bool:
    fields = authorization.fields
    return (
        isinstance(receipt, BranchUpdateReceipt)
        and receipt.operation == BRANCH_UPDATE
        and receipt.outcome in ("updated", "conflict")
        and receipt.action_key == fields["action_key"]
        and receipt.repository == fields["repository"]
        and type(receipt.number) is int
        and receipt.number == fields["number"]
        and receipt.head_sha == fields["head_sha"]
        and receipt.main_sha == fields["main_sha"]
    )


async def flag_branch_update_reconciliation(uow: UnitOfWork, authorization: Event) -> bool:
    subject: str = authorization.fields["action_key"]
    if await uow.active_item(BRANCH_UPDATE_RECONCILIATION, subject) is not None:
        return False
    await uow.raise_item(
        BRANCH_UPDATE_RECONCILIATION,
        subject,
        "orchestrator",
        {
            name: authorization.fields[name]
            for name in ("repository", "number", "head_sha", "main_sha", "action_key")
        },
    )
    return True


async def _conflict_lane(uow: UnitOfWork, action: Action, branch: str | None) -> Lane | None:
    if branch is None:
        return None
    exact = await uow.branch_lanes(branch)
    if exact:
        return exact[0] if len(exact) == 1 else None

    repository = action.payload["repository"]
    pull = await uow.pull_request(repository, action.payload["number"])
    if (
        pull is None
        or not pull.complete
        or pull.head_repository != repository
        or pull.head_sha != action.payload["head_sha"]
        or pull.branch != branch
    ):
        return None  # A recovered receipt may belong to a different PR head.
    matches = [lane for lane in await uow.active_lanes() if lane_matches_branch(lane, branch)]
    return matches[0] if len(matches) == 1 else None


async def complete_branch_update(
    uow: UnitOfWork,
    action: Action,
    receipt: BranchUpdateReceipt,
    branch: str | None,
    authorization: Event,
) -> None:
    await uow.clear_item(BRANCH_UPDATE_RECONCILIATION, authorization.fields["action_key"])
    if receipt.outcome == "conflict":
        lane = await _conflict_lane(uow, action, branch)
        role = f"worker:{lane.worker}" if lane is not None else "orchestrator"
        await uow.raise_item(
            BRANCH_UPDATE_CONFLICT,
            action.key,
            role,
            {
                **{
                    name: value for name, value in action.payload.items() if name != "bound_receipt"
                },
                "main_sha": receipt.main_sha,
                "lane": lane.id if lane is not None else None,
            },
        )
    else:
        fields = {key: action.payload[key] for key in ("repository", "number", "head_sha")}
        await uow.append(
            NewEvent(
                "core",
                BRANCH_UPDATED,
                action.key,
                {**fields, "main_sha": receipt.main_sha},
                f"BRANCH UPDATED #{fields['number']}",
            )
        )
    await finish_action(uow, action, "done")
