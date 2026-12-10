---
id: 52
type: bug
title: "overlap_unreadable names no cause when the comparison is not read yet or its read failed"
parent: none
covers: []
after: [51]
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "445"
remote: "https://github.com/mgd43b/plotroom/issues/445"
tracker_status: backlog
---

# overlap_unreadable names no cause when the comparison is not read yet or its read failed

## Description

The merge gate refuses with `overlap_unreadable` and the bare text "could not compare the PR with the default branch" in two kinds of case. In the first, nothing failed: the PR's comparison was read for an earlier default-branch tip, or before the PR's last update, and has not been read again yet. In the second, the comparison read itself failed or was refused, and the stored evidence records why, but the reason drops it. The docs promise that a comparison that cannot be read names its cause in `merge_gate`.

## Reproduction

Seen in a trial of the published 0.7.0 on a private consumer repository, 2026-12-06 to 2026-12-10. Of 194 `overlap_unreadable` verdicts:

- 68 named GitHub's 300-file compare cap.
- 24 said the PR or main moved while the comparison was read.
- 102 gave no cause at all.

To reproduce, with a PR whose checks pass and whose comparison was read for the current head and the default branch's tip:

1. Merge another PR into the default branch. Or change the PR without a new head or state, for example a label, a review comment or a title edit; that moves its `updated_at` but not its version.
2. Read `merge_gate` for the first PR after the poller has recorded the change, but before the next detail poll reaches that PR.

Actual: `REFUSE` with `overlap_unreadable`, "could not compare the PR with the default branch".

Expected: a refusal that says the comparison has not been read yet for the current head and tip.

A scratch probe on main ran the whole gate on the test suite's snapshot that passes the overlap rule. Each of these inputs refused with the bare text:

- a comparison pinned to an earlier tip;
- a PR whose `updated_at` moved and whose version did not;
- no comparison;
- a comparison whose read is failing with a transport error;
- a comparison refused with HTTP 403.

A new head or a new PR version is refused earlier, by the checks or review-thread rules, so it does not reach this one.

## Cause Hypothesis

A comparison counts only for the exact head, default-branch tip, PR version and PR `updated_at` it was read for. A new tip queues every open PR for the controller at once, and any PR activity moves `updated_at`. The comparison is read again only on that PR's next turn in the detail poll, the same rotation that may delay a new head's checks (backlog 51). Until then the comparison does not match, and the rule names a cause only when an incomplete comparison carries a "compare could not be read" cause for this head and tip.

These other cases also fall through to the bare text:

- a failing comparison read's streak, which the row records;
- a provider refusal, which the row records;
- a comparison skipped because the default-branch read was incomplete on its first failing cycle;
- the branch read and the CI read disagreeing on the tip;
- a comparison that is stale;
- a PR whose head repository is gone, which is stored incomplete with no cause.

The paraphrased trial data cannot split the 102 between these. Each verdict's `inputs` can. A `comparison` observation older than the `pull_request` or `main` observation means "not read yet". A `comparison` observation as new as the poll, on a PR with no `moved` or `files_cap` cause, means a failed or refused read.

Checked on main at cc20f84, whose `src/` was identical to v0.7.0. A later change on main (#441) touches only how the check-run read reuses annotations, which this ticket does not depend on.

## Acceptance Criteria

1. **A comparison not yet read for the current head and tip says so**
   **Given** a PR whose stored comparison was read for an earlier default-branch tip or before the PR's last update, or that has no comparison yet
   **When** `merge_gate` is read for it
   **Then** the verdict refuses with a reason that says the comparison has not been read yet for the current head and tip. It names both short SHAs and does not read as a read failure.
2. **A failed or refused comparison read names its cause**
   **Given** a PR whose comparison read has failed on two or more polls, or was refused by GitHub
   **When** `merge_gate` is read for it
   **Then** the reason names the failed read and when it began failing, or that the credential cannot read it with the HTTP status. These use the same forms as the other failing and refused reads.
3. **Every remaining bare refusal has a named cause**
   **Given** each input listed under Cause Hypothesis: a stale comparison, an incomplete or stale default-branch read, tips that disagree, and a PR whose head repository is gone
   **When** `merge_gate` is read
   **Then** the reason names which input is missing or out of date. No overlap refusal is left with the bare text.
4. **Recorded causes are unchanged**
   **Given** a comparison with a recorded "not ahead" or "moved" cause, or a 300-file cap on the default branch's side, for this head and tip
   **When** `merge_gate` is read
   **Then** the reason is the same as today. A cap on the PR's own side is backlog 54's.
5. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers a comparison pinned to an earlier tip. Others cover a PR updated since its comparison, a failing streak, a refusal and a missing comparison. Each goes through the whole gate, not the overlap rule alone.
6. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** each case above already names its cause, with the evidence recorded in Notes. This supersedes 1 to 5.

## Boundaries

- What counts as overlap, the stale-CI refusal and the `allow-overlap` label do not change.
- A comparison not read for the current head and tip is never taken as "no overlap".
- No reason quotes provider text.

## References

- Release — [Plotroom 0.7.0](https://github.com/mgd43b/plotroom/releases/tag/v0.7.0)
- Comparison causes — docs/features.md, GitHub section ("A compare that cannot be read for the overlap check records why")
- Failing reads — docs/running.md, "When a GitHub read keeps failing"
- Related — _bmad-output/backlog/bug-a-new-heads-merge-verdict-says-the-checks-could-not-be-read-before-they-are-read.md (backlog 51, the same "not read yet" pattern for checks)
- Related — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/tickets/bug-overlap-stays-unreadable-when-main-is-far-past-a-pr-s-merge.md (introduced the recorded causes)

## Notes

- Built after backlog 51, so both "not read yet" codes follow one decision.
- Assumption: as in backlog 51, the "not read yet" state gets a code of its own (for example `overlap_not_compared`), and `overlap_unreadable` is kept for a read that failed or cannot reach a verdict. Ticket 21 decided to keep the code and add the cause to the detail; that still holds for the recorded causes.
- Code locations, for the builder: `_rule_overlap` in `src/plotroom/core/merge_gate.py`; `pinned_overlap` in `src/plotroom/core/merge_overlap.py`; `fetch_pull_comparison` in `src/plotroom/adapters/github/pull_comparison.py`; the comparison read in `_poll_pull_details` in `src/plotroom/adapters/github/details.py`.
