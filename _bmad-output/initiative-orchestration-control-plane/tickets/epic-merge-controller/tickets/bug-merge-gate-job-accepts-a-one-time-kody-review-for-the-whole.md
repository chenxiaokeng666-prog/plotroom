---
id: 25
type: bug
title: "Merge gate job accepts a one-time Kody review for the whole PR"
parent: epic-merge-controller
after: [14]
refined: false
hitl: true
risk: medium
tracker_id: "286"
remote: "https://github.com/mgd43b/plotroom/issues/286"
tracker_status: done
---

# Merge gate job accepts a one-time Kody review for the whole PR

## Description

Bootstrap maintenance for this repository's own CI, found on PR 284 (2026-11-30). main's branch protection requires the 'Kody Code Review' check, but Kody reviews a PR's first head and posts no check on later heads, so any PR pushed after its review stays BLOCKED and auto-merge cannot fire. A 'Merge gate' job, last in .github/workflows/ci.yml, passes when some commit of the PR has a completed 'Kody Code Review' check run (success or neutral) and refuses when the final diff has code but every reviewed commit touched only the ticket tree or docs; it fails closed on API errors and is re-run when Kody finishes, on review and PR events and after main's CI, without running PR code under pull_request_target. Swapping the required check from 'Kody Code Review' to 'Merge gate' is a repository setting that stays with mgd43b.

## Requirements

Verify: Fixture tests show a reviewed commit followed by unreviewed ones passes, no reviewed commit fails, a skipped or failed Kody run does not count, ticket-tree-only reviewed commits with code in the final diff fail, and an API error fails closed; on a real PR pushed after its Kody review, the Merge gate check passes on the head.

## References

- parent — _bmad-output/initiative-orchestration-control-plane/tickets/epic-merge-controller/epic-merge-controller.md

## Notes

- Decision: 2026-11-30, mgd43b in the batch 1 lane: "we should fix this", then "start a session", and that this repository should work the same way as another of their repositories, which requires a Merge gate job instead of the Kody check.
- Post-merge for mgd43b: in main's required checks, replace 'Kody Code Review' with 'Merge gate'.
- Decision: 2026-11-30, scope widened to match the owner's ask that this repository work like their other one: the PR also adds `.github/rulesets/main.json` (required checks "Merge gate" and both Python checks, no Kody check, no bypass user id in the public file) and `docs/auto-merge.md`. Applying the ruleset on GitHub stays with mgd43b.
- Built: https://github.com/mgd43b/plotroom/pull/287
- Verified 2026-11-30: the Merge gate check passed on #287's final head aa155bd7, which carries no Kody check (a PR pushed after Kody's review). Ruleset 28446643 was then updated from `.github/rulesets/main.json` and made active, and the classic protection on main was removed, on mgd43b's approval.
