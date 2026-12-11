# Tracker write-list for the 2026-12-10 bug hunt

Status: PUBLISHED.

Decision: On 2026-12-10, mgd43b asked in the coordinator chat for the bug-hunt findings to be fixed: "have a session fix those". That is the go-ahead to file and build them.

Source: [the bug-hunt report](../../plotroom-bughunt-2026-12-10.md), 26 verified findings against main `9a98895` (the merge of #449).
Each finding was confirmed on that commit with a test that fails before the fix; finding 26 is a docs mismatch, confirmed by a scratch run and the tests that pin the behavior.
All 26 are confirmed; none was already fixed, unreproducible or working as designed. Severity follows the report (High P1, Medium P2, Low P3), except backlog 61, lowered to P3 because blocked fields are normally kept in unpublished plan files.

| Entry | Type | Title | Area | Blocked by | Labels |
|---|---|---|---|---|---|
| Backlog 55 | bug | [One failed tick stops scheduled project work until the daemon restarts, while the project still reads ready](../../backlog/bug-one-failed-tick-stops-scheduled-project-work-until-restart.md) | runtime | None | `bug`, `backlog`, `risk:high`, `P1` |
| Backlog 56 | bug | [One unavailable project takes the Helm release's only Service backend out of rotation](../../backlog/bug-one-unavailable-project-takes-the-helm-service-out-of-rotation.md) | runtime | None | `bug`, `backlog`, `risk:high`, `P1` |
| Backlog 57 | bug | [CI log pagination returns the same empty page forever on an emoji or escaped control character](../../backlog/bug-ci-log-pagination-gets-stuck-on-an-emoji-or-escaped-control-character.md) | CI evidence | None | `bug`, `backlog`, `risk:low`, `P2` |
| Backlog 58 | bug | [The merge gate cannot verify a PR with more than 250 commits](../../backlog/bug-the-merge-gate-cannot-verify-a-pr-with-more-than-250-commits.md) | merge gate | None | `bug`, `backlog`, `risk:medium`, `P2` |
| Backlog 59 | bug | [The outside-merge audit can miss a check that was red at merge time](../../backlog/bug-the-outside-merge-audit-can-miss-a-check-that-was-red-at-merge-time.md) | merge gate | None | `bug`, `backlog`, `risk:medium`, `P2` |
| Backlog 60 | bug | [The outside-merge audit can count one check twice toward the minimum](../../backlog/bug-the-outside-merge-audit-can-count-one-check-twice-toward-the-minimum.md) | merge gate | None | `bug`, `backlog`, `risk:low`, `P2` |
| Backlog 61 | bug | [The GitHub Issues mirror offers a blocked BMad ticket as ready](../../backlog/bug-the-github-issues-mirror-offers-a-blocked-bmad-ticket-as-ready.md) | lanes | None | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 62 | bug | [A branch-pattern lane is told its own PR overlaps its claim](../../backlog/bug-a-branch-pattern-lane-is-told-its-own-pr-overlaps-its-claim.md) | lanes | None | `bug`, `backlog`, `risk:medium`, `P2` |
| Backlog 63 | bug | [A retargeted PR keeps a claim-overlap warning from its old diff](../../backlog/bug-a-retargeted-pr-keeps-a-claim-overlap-warning-from-its-old-diff.md) | lanes | None | `bug`, `backlog`, `risk:medium`, `P2` |
| Backlog 64 | bug | [A current-schema project file with a corrupt table reports ready](../../backlog/bug-a-current-schema-ledger-with-a-corrupt-table-reports-ready.md) | runtime | None | `bug`, `backlog`, `risk:medium`, `P2` |
| Backlog 65 | bug | [The Helm chart accepts project lists that the server then refuses to start with](../../backlog/bug-helm-accepts-project-lists-the-server-refuses.md) | runtime | None | `bug`, `backlog`, `risk:low`, `P2` |
| Backlog 66 | bug | [The quick start can install Plotroom on an older managed Python whose SQLite is below the floor](../../backlog/bug-the-quick-start-can-install-on-an-older-managed-python-below-the-sqlite-floor.md) | config | None | `bug`, `backlog`, `risk:low`, `P2` |
| Backlog 67 | bug | [Clerk import silently drops the open PRs under an Open PRs heading with closing hashes](../../backlog/bug-clerk-import-drops-open-prs-under-a-heading-with-closing-hashes.md) | config | None | `bug`, `backlog`, `risk:low`, `P2` |
| Backlog 68 | bug | [The outside-merge audit can pass a merge over a failed legacy commit status](../../backlog/bug-the-outside-merge-audit-can-pass-a-merge-over-a-failed-legacy-status.md) | merge gate | None | `bug`, `backlog`, `risk:medium`, `P2` |
| Backlog 69 | bug | [Trimming a long CI log can discard the failure of a post-action step](../../backlog/bug-trimming-a-long-ci-log-can-discard-a-post-step-failure.md) | CI evidence | None | `bug`, `backlog`, `risk:medium`, `P2` |
| Backlog 70 | bug | [Two lanes can hold the same issue through different references](../../backlog/bug-two-lanes-can-claim-the-same-issue-with-different-references.md) | lanes | None | `bug`, `backlog`, `risk:medium`, `P2` |
| Backlog 71 | bug | [A goal still counts a finished lane as an issue's owner](../../backlog/bug-a-goal-counts-a-finished-lane-as-the-issues-owner.md) | lanes | None | `bug`, `backlog`, `risk:low`, `P2` |
| Backlog 72 | bug | [A deploy freeze can strand a fixture branch update after unfreeze](../../backlog/bug-a-deploy-freeze-strands-a-fixture-branch-update-after-unfreeze.md) | merge gate | None | `bug`, `backlog`, `risk:medium`, `P2` |
| Backlog 73 | bug | [A checklist reminder keeps its previous recipient after the owner becomes a configured worker](../../backlog/bug-checklist-reminders-keep-the-previous-recipient-after-a-config-change.md) | lanes | None | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 74 | bug | [An unknown home directory in daemon configuration causes a traceback instead of a configuration error](../../backlog/bug-an-unknown-home-directory-in-daemon-configuration-causes-a-traceback.md) | config | None | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 75 | bug | [A merge webhook leaves the outside-merge audit waiting for the scheduled poll](../../backlog/bug-a-merge-webhook-leaves-the-outside-merge-audit-waiting-for-the-poll.md) | merge gate | Backlog 68 | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 76 | bug | [A Node test failure annotation loses its structured test identity](../../backlog/bug-a-node-test-failure-annotation-loses-its-structured-test-identity.md) | CI evidence | Backlog 77 | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 77 | bug | [Node spec logs lose failing test ids when the file path contains spaces](../../backlog/bug-node-spec-logs-lose-failing-test-ids-when-the-path-contains-spaces.md) | CI evidence | None | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 78 | bug | [A pytest parameter id holding a spaced hyphen is cut short in CI evidence](../../backlog/bug-a-pytest-parameter-holding-a-spaced-hyphen-is-cut-in-ci-evidence.md) | CI evidence | None | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 79 | bug | [A goal syntax error reports the wrong line and column with CR-only line endings](../../backlog/bug-goal-syntax-errors-report-the-wrong-location-with-cr-only-line-endings.md) | lanes | None | `bug`, `backlog`, `risk:low`, `P3` |
| Backlog 80 | bug | [The CI log docs promise an omission line that a log kept from its tail does not have](../../backlog/bug-the-log-docs-promise-omission-ranges-that-tail-only-logs-do-not-show.md) | CI evidence | None | `bug`, `backlog`, `risk:low`, `P3` |

Builds are grouped by area into five pull requests, one open at a time, which also orders the tickets that touch the same code (59, 60 and 68; 62 and 63; 70 and 71; 69, 76, 77 and 78; 57, 69 and 80; 55 and 72; 56 and 65): runtime and readiness with the Helm chart; the merge gate and outside-merge audit; CI evidence; lanes, claims, goals and checklists; configuration, the CLI and docs.

On approval, create these 26 GitHub issues from the linked drafts and mirror their tracker IDs, URLs and backlog status into the tree.

Published backlog 55 to 80 as [#450](https://github.com/mgd43b/plotroom/issues/450) to [#475](https://github.com/mgd43b/plotroom/issues/475), in order (backlog 55 is #450, backlog 80 is #475). #471 (backlog 76) is blocked by #472 (backlog 77) and #470 (backlog 75) by #463 (backlog 68) on GitHub. Each draft records its issue number, URL, and backlog status.
