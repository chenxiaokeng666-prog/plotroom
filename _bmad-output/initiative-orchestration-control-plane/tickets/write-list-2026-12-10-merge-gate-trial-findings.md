# Tracker write-list for four merge-gate trial findings

Status: PUBLISHED.

Decision: On 2026-12-10, mgd43b approved filing and building the four drafts in the coordinator chat: "Yes, file and build".

Found while investigating the merge-gate reasons that a trial of the published 0.7.0 on a private consumer
repository recorded from 2026-12-06 to 2026-12-10, and checked against main at cc20f84 (whose `src/` was identical to v0.7.0).

| Entry | Type | Title | Parent | Blocked by | Labels |
|---|---|---|---|---|---|
| Backlog 51 | bug | [A new head's merge verdict says the checks could not be read before they are read](../../backlog/bug-a-new-heads-merge-verdict-says-the-checks-could-not-be-read-before-they-are-read.md) | None | None | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 52 | bug | [overlap_unreadable names no cause when the comparison is not read yet or its read failed](../../backlog/bug-overlap-unreadable-names-no-cause-when-the-comparison-is-not-read-yet-or-its-read-failed.md) | None | Backlog 51 | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 53 | bug | [A failed check-run read logs only its error class, so a ValueError cannot be traced](../../backlog/bug-a-failed-check-run-read-logs-only-its-error-class.md) | None | None | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 54 | bug | [A PR with 300 or more changed files never passes the overlap rule, and its reason says to update the branch](../../backlog/bug-a-pr-with-300-or-more-changed-files-never-passes-the-overlap-rule.md) | None | Backlog 52 | `bug`, `backlog`, `risk:medium`, `P2` |

51 and 52 share a decision (a code of their own for a "not read yet" state; see each ticket's Assumption line), so 52 is
built after 51. 54 changes the same overlap rule and cause text as 52, so it comes after 52.

Not filed, by decision of this investigation: a fallback that reads the overlap of a PR far behind the default branch
without the compare endpoint's file list. Updating the branch clears it, and the current reason says so.

On approval, create these four GitHub issues from the linked drafts and mirror their tracker IDs, URLs, and backlog status
into the tree.

Published backlog 51 as [#444](https://github.com/mgd43b/plotroom/issues/444), backlog 52 as
[#445](https://github.com/mgd43b/plotroom/issues/445), backlog 53 as [#446](https://github.com/mgd43b/plotroom/issues/446) and
backlog 54 as [#447](https://github.com/mgd43b/plotroom/issues/447). #445 is blocked by #444 and #447 by #445 on GitHub. Each draft
records its issue number, URL, and backlog status.
