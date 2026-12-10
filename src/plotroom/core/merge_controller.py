"""Durable merge decisions and work items derived from a committed project view."""

from collections.abc import Callable, Collection, Mapping
from dataclasses import asdict, replace
from datetime import datetime
from functools import partial
from hashlib import sha256
from shlex import join
from typing import Any

from plotroom.core.actions import CONTROLLER_MERGE
from plotroom.core.branch_updates import eligible_branch_update, stage_branch_update
from plotroom.core.events import FieldSpec, NewEvent
from plotroom.core.github import PullRequest
from plotroom.core.github_projection import recorded_refusal
from plotroom.core.lane_merge_notice import notify_lane_merged
from plotroom.core.merge_gate import (
    CHECKS_NOT_READ,
    MAIN_CI_READ_EXPIRED,
    MAIN_TIP_UNFINISHED,
    OVERLAP_NOT_COMPARED,
    GatePolicy,
    GateSnapshot,
    GateVerdict,
    active_skip_label,
    authorized_label,
    current_label_evidence,
    determine_main_verdict,
    evaluate_gate,
    fresh,
    load_gate_snapshot,
    widen_for_cycle,
)
from plotroom.core.merge_lane import MergeLaneIndex
from plotroom.core.next_items import ItemKind
from plotroom.core.outside_merge import (
    MERGE_REVIEWED,
    OUTSIDE_GATE_MERGE,
    REVIEW_FIELDS,
    queue_merge_review,
    review_pending_merges,
)
from plotroom.core.trigger_actions import DeliveryRoute
from plotroom.core.unit_of_work import EventExpired, UnitOfWork

MERGE_VERDICT = "core.merge_verdict"
MERGE_OBSERVED = "core.merge_observed"
MERGE_OBSERVATION_PENDING = "core.merge_observation_pending"
MERGE_REFUSAL_REPORTED = "core.merge_refusal_reported"
MERGE_REFUSAL_DELIVERED = "core.merge_refusal_delivered"
MERGE_STAGED = "core.merge_staged"
MERGE_READY = "merge_ready"
MERGE_REFUSAL = "merge_refusal"
DUPLICATE_PR = "duplicate_lane_pr"

PULL_FIELDS = (
    FieldSpec("repository", "str"),
    FieldSpec("number", "int"),
    FieldSpec("head_sha", "str"),
)
MERGE_EVENTS = {
    MERGE_VERDICT: (
        *PULL_FIELDS,
        FieldSpec("verdict", "str"),
        FieldSpec("reasons", "array"),
        FieldSpec("exit_class", "int"),
        FieldSpec("as_of", "str", required=False),
        FieldSpec("as_of_is", "str", required=False),
        FieldSpec("as_of_input", "str", required=False),
        FieldSpec("inputs", "array", required=False),
        FieldSpec("supersedes_head_sha", "str", required=False),
    ),
    MERGE_OBSERVED: (
        *PULL_FIELDS,
        FieldSpec("merge_sha", "str"),
        FieldSpec("classification", "str"),
    ),
    MERGE_OBSERVATION_PENDING: (*PULL_FIELDS, FieldSpec("classification", "str")),
    MERGE_REFUSAL_REPORTED: (*PULL_FIELDS, FieldSpec("reason", "object")),
    MERGE_REFUSAL_DELIVERED: (*PULL_FIELDS, FieldSpec("recipient", "str")),
    MERGE_STAGED: (*PULL_FIELDS, FieldSpec("main_sha", "str"), FieldSpec("method", "str")),
    MERGE_REVIEWED: REVIEW_FIELDS,
}
ACTIVE_MERGE_ITEMS = (MERGE_READY, MERGE_REFUSAL, DUPLICATE_PR)
MERGE_ITEMS = (
    ItemKind(
        MERGE_READY,
        15,
        True,
        (
            "Call merge_gate with both SHA pins. Run the merge command only on MERGE.",
            "The GitHub command enforces the PR head pin.",
        ),
    ),
    ItemKind(MERGE_REFUSAL, 10, True, ("Address the merge gate refusal",)),
    ItemKind(DUPLICATE_PR, 10, True, ("Resolve the overlapping open pull requests",)),
    ItemKind(OUTSIDE_GATE_MERGE, 10, False, ("Inspect the merge observed outside the gate",)),
)
_QUIET_REFUSALS = {"checks_pending", "checks_below_minimum", MAIN_TIP_UNFINISHED}
_EVIDENCE_GAPS = {"checks_unreadable", "pr_unavailable"}
# Evidence no poll has read yet for this head (or tip): a wait, never a reason to open an item.
_NOT_READ = {CHECKS_NOT_READ, OVERLAP_NOT_COMPARED}
_UNREAD_PREFIX = "could not read"  # The gate's wording when no provider refusal is recorded.


def pull_fields(pull: PullRequest) -> dict[str, Any]:
    return {"repository": pull.repository, "number": pull.number, "head_sha": pull.head_sha}


async def observe_merge(
    uow: UnitOfWork,
    pull: PullRequest,
    *,
    transition: bool,
    routes: Mapping[str, DeliveryRoute],
    shared_workers: Collection[str] = (),
    controller_merges: bool = False,
) -> None:
    observation_key = f"{pull.repository}#{pull.number}@{pull.head_sha}"
    pending = await uow.find_event("core", MERGE_OBSERVATION_PENDING, observation_key)
    if not transition and pending is None:
        return  # Historical rows can gain a SHA after the migration or a full reconciliation.

    item = await uow.active_item(MERGE_READY, str(pull.number))
    gated = (
        item is not None
        and item.state == "open"
        and (item.context["repository"], item.context["head_sha"])
        == (pull.repository, pull.head_sha)
    )
    classification = (
        pending.fields["classification"]
        if pending is not None
        else ("gated" if gated else "outside_gate")
    )
    if pull.merge_commit_sha is None:
        await uow.append(
            NewEvent(
                "core",
                MERGE_OBSERVATION_PENDING,
                observation_key,
                {**pull_fields(pull), "classification": classification},
            )
        )
        return

    context = {
        **pull_fields(pull),
        "merge_sha": pull.merge_commit_sha,
        "classification": classification,
    }
    key = f"{pull.repository}#{pull.number}@{pull.merge_commit_sha}"
    receipt = await uow.append(
        NewEvent("core", MERGE_OBSERVED, key, context, f"MERGED #{pull.number} ({classification})")
    )
    if receipt.created:
        await notify_lane_merged(
            uow, pull, receipt.event, pull.merge_commit_sha, routes, shared_workers
        )
        if classification == "outside_gate":
            if controller_merges:  # the controller was to merge it, so another hand is news
                await uow.raise_item(OUTSIDE_GATE_MERGE, key, "orchestrator", context)
            else:  # merging outside the gate is the configured way: only what it passed over is
                await queue_merge_review(uow, pull.repository, key, context)


async def log_verdict(
    uow: UnitOfWork,
    pull: PullRequest,
    verdict: GateVerdict,
    lane_id: str | None,
    *,
    current_at: Callable[[datetime], bool] | None = None,
) -> None:
    reasons = [asdict(reason) for reason in verdict.reasons]
    previous = await uow.latest_merge_verdict(pull.repository, pull.number)
    signature = (verdict.head_sha, verdict.verdict, reasons)
    fields = {
        **pull_fields(pull),
        "verdict": verdict.verdict,
        "reasons": reasons,
        "exit_class": verdict.exit_class,
    }
    if previous is not None:
        prior_head = previous.fields["head_sha"]
        if signature == (prior_head, previous.fields["verdict"], previous.fields["reasons"]):
            if current_at is not None and not current_at(uow.now()):
                raise EventExpired
            return
        if prior_head != verdict.head_sha:
            fields["supersedes_head_sha"] = prior_head
    if verdict.as_of is not None:
        fields["as_of"] = verdict.as_of
        fields["as_of_is"] = verdict.as_of_is
        fields["as_of_input"] = verdict.as_of_input
        fields["inputs"] = [asdict(entry) for entry in verdict.inputs]
    revision = previous.seq if previous is not None else 0
    key = f"{pull.repository}#{pull.number}:{revision}"
    result = await uow.append(
        NewEvent("core", MERGE_VERDICT, key, fields, f"{verdict.verdict} #{pull.number}", lane_id),
        current_at=current_at,
    )
    await uow.save_merge_verdict(pull.repository, pull.number, result.event.seq)


def _main_ci_current_at(snapshot: GateSnapshot, policy: GatePolicy, now: datetime) -> bool:
    ci = snapshot.main_ci
    return ci is not None and fresh(ci.as_of, now, widen_for_cycle(snapshot, policy, now).max_age)


async def _merge_item(
    uow: UnitOfWork,
    pull: PullRequest,
    snapshot: GateSnapshot,
    policy: GatePolicy,
    *,
    clerk: bool,
    stage_fixture_merges: bool,
    current_at: Callable[[datetime], bool] | None,
) -> None:
    subject = str(pull.number)
    now = uow.now()
    if current_at is not None and not current_at(now):
        raise EventExpired
    main = determine_main_verdict(snapshot, policy, now)
    if main.head_sha is None:
        return
    marked_fix = authorized_label(snapshot, policy, uow.now(), policy.fix_label) is not None
    role = "clerk" if clerk and not marked_fix else "orchestrator"
    args = {
        "pr": pull.number,
        "expected_head_sha": pull.head_sha,
        "expected_main_sha": main.head_sha,
    }
    command = join(
        [
            "gh",
            "pr",
            "merge",
            str(pull.number),
            "--repo",
            pull.repository,
            f"--{policy.merge_method}",
            "--match-head-commit",
            pull.head_sha,
        ]
    )
    context = {
        **pull_fields(pull),
        "main_sha": main.head_sha,
        "method": policy.merge_method,
        "merge_gate": args,
        "command": command,
        "command_pin": "head_sha",
    }
    item = await uow.active_item(MERGE_READY, subject)
    if item is not None and (item.context != context or item.role != role):
        await uow.clear_item(MERGE_READY, subject)
    ready = await uow.raise_item(MERGE_READY, subject, role, context, current_at=current_at)
    if (
        stage_fixture_merges
        and policy.controller_merges is True
        and main.kind == "green"
        and not marked_fix
        and ready.state == "open"
    ):
        effect_key = f"{CONTROLLER_MERGE}:{pull.number}:{pull.head_sha}:{main.head_sha}"
        key = f"{effect_key}:{ready.id}"
        fields = {**pull_fields(pull), "main_sha": main.head_sha, "method": policy.merge_method}
        cause = await uow.append(NewEvent("core", MERGE_STAGED, key, fields))
        if cause.created:
            await uow.enqueue_action(
                cause.event,
                CONTROLLER_MERGE,
                {**fields, "effect_key": effect_key, "item_id": ready.id},
                stable_key=key,
            )


def _transient_gap(code: str, snapshot: GateSnapshot) -> bool:
    """A momentary evidence gap; a recorded provider refusal is an ordinary, lasting reason."""
    return (
        code in _NOT_READ
        or code == "pr_unavailable"
        or (code == "checks_unreadable" and recorded_refusal(snapshot.checks) is None)
    )


def _was_gap(reason: dict[str, Any]) -> bool:
    """Whether an item's stored reason was itself a transient gap (see ``_transient_gap``)."""
    return (
        reason["code"] in _NOT_READ
        or reason["code"] == "pr_unavailable"
        or (reason["code"] == "checks_unreadable" and reason["detail"].startswith(_UNREAD_PREFIX))
    )


def _reported_detail(reason: dict[str, Any]) -> str:
    """The part of a reason that keys its report.

    A checks read that keeps failing adds when it began failing to the same gap: the item shows
    it, but the streak is one report, not a second one once the read has failed twice.
    """
    detail = reason["detail"]
    if reason["code"] == "checks_unreadable" and detail.startswith(_UNREAD_PREFIX):
        return detail.partition(": ")[0]
    return detail


async def _refusal_item(
    uow: UnitOfWork, pull: PullRequest, snapshot: GateSnapshot, verdict: GateVerdict
) -> None:
    lane = snapshot.lane
    subject = str(pull.number)
    reason = verdict.reasons[0]
    shown = asdict(reason)
    current = await uow.active_item(MERGE_REFUSAL, subject)
    role = f"worker:{lane.worker}" if lane else "orchestrator"
    if (
        current is not None
        and _transient_gap(reason.code, snapshot)
        and not _was_gap(current.context["reason"])
        and current.context["head_sha"] == pull.head_sha
    ):
        # Evidence is momentarily missing: the open item keeps its reason until a clear verdict,
        # and a new owner is told that reason, not the gap.
        if current.role == role:
            return
        shown = current.context["reason"]
    elif reason.code in _QUIET_REFUSALS | _NOT_READ or (
        snapshot.checks is None and reason.code in _EVIDENCE_GAPS
    ):
        await uow.clear_item(MERGE_REFUSAL, subject)
        return
    context = {**pull_fields(pull), "reason": shown, "lane": lane.id if lane else None}
    if current is not None:
        if (current.context, current.role) == (context, role):
            return
        if current.role != role:
            # The item is addressed to a role; a new owner gets a new item.
            await uow.clear_item(MERGE_REFUSAL, subject)
    fingerprint = sha256(_reported_detail(shown).encode()).hexdigest()
    key = f"{pull.repository}#{pull.number}@{pull.head_sha}:{shown['code']}:{fingerprint}"
    reported = await uow.append(
        NewEvent(
            "core",
            MERGE_REFUSAL_REPORTED,
            key,
            {**pull_fields(pull), "reason": shown},
            lane_id=lane.id if lane else None,
        )
    )
    await uow.append(
        NewEvent(
            "core",
            MERGE_REFUSAL_DELIVERED,
            f"{reported.event.upstream_id}:{role}",
            {**pull_fields(pull), "recipient": role},
            lane_id=lane.id if lane else None,
        )
    )
    # A reason that returns has its events already; the item still follows the refusal.
    await uow.raise_item(MERGE_REFUSAL, subject, role, context)


async def reconcile_merge_controller(
    uow: UnitOfWork,
    repository: str,
    policy: GatePolicy,
    *,
    github_unavailable: bool,
    clerk: bool,
    stage_fixture_merges: bool,
    branch_updates: bool,
    observations_only: bool = False,
    delivery_routes: Mapping[str, DeliveryRoute] | None = None,
    shared_workers: Collection[str] = (),
) -> None:
    """Record merge observations, then reconcile each affected pull request's gate and items.

    ``observations_only`` stops after the observations: a first pull request walk defers the
    per-PR reconcile until its last page, but an open-to-merged transition is seen only once.
    """
    for number in sorted(uow.merge_observations):
        pull, transition = uow.merge_observations[number]
        if pull.repository == repository:
            await observe_merge(
                uow,
                pull,
                transition=transition,
                routes=delivery_routes or {},
                shared_workers=shared_workers,
                controller_merges=policy.controller_merges,
            )
    if observations_only:
        return
    if not policy.controller_merges:
        await review_pending_merges(uow, repository, policy)
    numbers = set(uow.merge_pull_numbers)
    pulls = None
    if uow.all_merge_pulls or uow.merge_check_heads or len(numbers) > 1:
        pulls = await uow.open_pulls(repository)
        numbers.update(
            pull.number
            for pull in pulls
            if uow.all_merge_pulls or pull.head_sha in uow.merge_check_heads
        )
    lane_index = (
        MergeLaneIndex(await uow.active_lanes(), pulls) if pulls is not None and numbers else None
    )
    for number in sorted(numbers):
        snapshot = replace(
            await load_gate_snapshot(uow, repository, number, lane_index=lane_index),
            github_unavailable=github_unavailable,
        )
        now = uow.now()
        pull = snapshot.pull
        subject = str(number)
        if (
            pull is None
            or pull.state != "open"
            or pull.draft is not False
            or active_skip_label(snapshot, policy, now)
            or (
                policy.skip_label is not None
                and current_label_evidence(snapshot, policy, now) is None
            )
        ):
            for kind in ACTIVE_MERGE_ITEMS:
                await uow.clear_item(kind, subject)
            continue

        earlier = snapshot.earlier_pull
        if earlier is not None:
            await uow.raise_item(
                DUPLICATE_PR,
                subject,
                "orchestrator",
                {
                    **pull_fields(pull),
                    "first_pr": earlier,
                    "lane": snapshot.lane.id if snapshot.lane else None,
                },
            )
        else:
            await uow.clear_item(DUPLICATE_PR, subject)

        verdict = evaluate_gate(snapshot, policy, uow.now() if policy.wait_for_main_tip else now)
        lane_id = snapshot.lane.id if snapshot.lane else None
        current_at = None
        if policy.wait_for_main_tip and verdict.verdict == "MERGE":
            current_at = partial(_main_ci_current_at, snapshot, policy)
        try:
            await log_verdict(uow, pull, verdict, lane_id, current_at=current_at)
            if verdict.verdict == "MERGE":
                await uow.clear_item(MERGE_REFUSAL, subject)
                await _merge_item(
                    uow,
                    pull,
                    snapshot,
                    policy,
                    clerk=clerk,
                    stage_fixture_merges=stage_fixture_merges,
                    current_at=current_at,
                )
                continue
        except EventExpired:
            verdict = replace(
                verdict,
                verdict="REFUSE",
                reasons=(MAIN_CI_READ_EXPIRED,),
                exit_class=MAIN_CI_READ_EXPIRED.exit_class,
            )
            await log_verdict(uow, pull, verdict, lane_id)
        await uow.clear_item(MERGE_READY, subject)
        await _refusal_item(uow, pull, snapshot, verdict)
        if (
            branch_updates
            and not github_unavailable
            and (update := eligible_branch_update(snapshot, policy, now)) is not None
        ):
            await stage_branch_update(uow, update)
