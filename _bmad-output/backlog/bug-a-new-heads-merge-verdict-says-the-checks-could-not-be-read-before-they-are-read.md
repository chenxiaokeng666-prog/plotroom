---
id: 51
type: bug
title: "A new head's merge verdict says the checks could not be read before they are read"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "444"
remote: "https://github.com/mgd43b/plotroom/issues/444"
tracker_status: backlog
---

# A new head's merge verdict says the checks could not be read before they are read

## Description

When a pull request gets a new head, the merge gate judges it before the poller has read that head's checks. The verdict is `checks_unreadable` with "could not read the checks", which reads as a failed read. Nothing failed: the checks have not been read yet. A lane or merge script that reads the verdict sees an error where it should see a normal waiting state. The reverse is also true: when a check-run read really does fail, the reason is the same bare text, with no cause and no "since".

## Reproduction

Seen in a trial of the published 0.7.0 on a private consumer repository, 2026-12-06 to 2026-12-10:

- 136 verdicts on 128 heads in 59 PRs had the reason text "could not read the checks".
- 126 of them had no checks evidence among their inputs. For 124 of the 128 heads it was that head's first verdict.
- The next verdict came a median 3 minutes later (90th percentile 5 minutes, maximum 51 minutes). In 115 of 127 it was `checks_pending`.
- The counts follow push activity, not outages.

To reproduce:

1. Run the daemon with the merge gate on.
2. Push a new commit to an open PR.
3. Read `merge_gate` for the PR after the PR list poll has seen the new head, but before the next detail poll reaches the PR.

Actual: `REFUSE` with `checks_unreadable`, "could not read the checks", and no `checks` entry in `inputs`.

Expected: a refusal that says the new head's checks have not been read yet. A lane should be able to tell this state from a failed read.

## Cause Hypothesis

Saving a pull request with a new head queues it for the merge controller at once. The gate snapshot looks up check evidence by the PR's current head, and none exists for a head no detail poll has reached yet. The checks rule maps "no row", "incomplete row" and "row the rule cannot bucket" to the same reason, and names a cause only for a recorded provider refusal. A failing-read streak recorded on the row is not shown.

Each poll cycle runs the PR list poll and then the detail poll. The list poll records the new head, and the gate judges it then. The detail poll reads only 17 open PRs a cycle, least recently read first, and a new head gets no priority. A PR outside this cycle's 17 waits one or more cycles, and the verdict says the checks could not be read for that whole time. This is a hypothesis: the trial's poll interval and open-PR count were not in the data. It fits a median wait of about one cycle, and a held rate budget would fit the long tail. If the head were read in the same cycle, the next verdict would come seconds later, not minutes.

Checked on main at cc20f84, whose `src/` was identical to v0.7.0. A later change on main (#441) touches only how the check-run read reuses annotations, which this ticket does not depend on.

## Acceptance Criteria

1. **An unread head waits, and its reason says so**
   **Given** an open PR whose current head has no check evidence yet
   **When** `merge_gate` is read for it, or the controller records its verdict
   **Then** the verdict refuses with a code of its own, not `checks_unreadable`. Its detail names the head's short SHA and says its checks have not been read yet. Like `checks_pending`, it opens no merge refusal item.
2. **A real read failure names its cause**
   **Given** a head whose check-run read has failed on two or more polls, so the stored evidence carries a failing streak
   **When** `merge_gate` is read for the PR
   **Then** the verdict refuses with `checks_unreadable`. The detail names the failed read and when it began failing, in the same form the gate uses for a failing default-branch read. A recorded provider refusal still reads "the credential cannot read the check runs (HTTP n)".
3. **Merge items behave as before for real gaps**
   **Given** a merge refusal item already open for a PR at a head
   **When** the next verdict for that head is the new "not read yet" refusal, or a momentary `checks_unreadable` with no recorded refusal
   **Then** the open item keeps its earlier reason, as it does today for a momentary evidence gap. A recorded provider refusal is still a lasting reason.
4. **Docs match**
   **Given** the merge gate's reasons in the docs
   **When** they are read
   **Then** they list the new code and what it means. They say that `checks_unreadable` means a read failed or was refused, never that the head has not been read yet.
5. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers a new head judged before its first read. Others cover a failing streak and a provider refusal on the checks.
6. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the verdict already tells an unread head from a failed read, with the evidence recorded in Notes. This supersedes 1 to 5.

## Boundaries

- A head with no check evidence is never `MERGE`.
- The exit class of these refusals stays 2.
- No reason quotes provider text.

## References

- Release — [Plotroom 0.7.0](https://github.com/mgd43b/plotroom/releases/tag/v0.7.0)
- Merge gate reasons — docs/features.md, GitHub section (`checks_unreadable` for a fine-grained token)
- Failing reads — docs/running.md, "When a GitHub read keeps failing"
- Verdict inputs — docs/tools.md, `merge_gate`
- Related — _bmad-output/backlog/bug-a-main-branch-read-that-keeps-failing-silently-blocks-every-merge.md (the failing-streak wording this ticket reuses)

## Notes

- Assumption: the waiting state gets its own code (for example `checks_not_read`) rather than new detail under `checks_unreadable`. The merge controller and lanes already need to tell the two apart, and today they do it by matching the detail's "could not read" prefix.
- Open question: should a PR whose head just changed be read in the same cycle's detail poll, ahead of the least-recently-read rotation? The trial gives no sign it delayed a merge: the next verdict was `checks_pending` in 115 of 127. So it is left out of this ticket, and the trial's poll interval and open-PR count would show whether the rotation is the cause of the wait.
- Code locations, for the builder: the checks rule and its message helper in `src/plotroom/core/merge_gate.py` (`_rule_checks`, `_unreadable_message`); the evidence-gap sets and prefix in `src/plotroom/core/merge_controller.py` (`_EVIDENCE_GAPS`, `_UNREAD_PREFIX`, `_transient_gap`, `_was_gap`, `_refusal_item`); the trigger in `src/plotroom/core/unit_of_work.py` (`save_pull_request`); the rotation in `src/plotroom/adapters/store_sqlite/github_sql.py` (`ACTIVE_DETAIL_TARGETS`).
