---
id: 16
type: story
title: "lane_ready accepts a head GitHub confirms before the next poll"
parent: none
covers: []
after: [12]
refined: false
hitl: false
risk: medium
tracker_id: "368"
remote: "https://github.com/mgd43b/plotroom/issues/368"
tracker_status: backlog
---

# lane_ready accepts a head GitHub confirms before the next poll

## Description

`lane_ready` binds a checklist to a PR and its head. For a new PR or a new head, the projection can be up to one poll behind GitHub (300 s in a trial), so the call is refused as a head mismatch. Since an earlier fix, the refusal reads GitHub's head on demand (`_explain_head_mismatch` in `src/plotroom/core/ledger.py`) and says "GitHub has the given head, so the projection is behind; retry after a poll". In the trial, `lane_ready` was refused 4 times this way, and every checklist declaration needed a retry timer. When GitHub already confirms the given head, Plotroom should refresh that PR's projection and accept the call, instead of making the caller wait out the poll.

## Requirements

Verify: when the projection's head for the PR differs from the given head and an on-demand read of GitHub confirms the given head, `lane_ready` refreshes that PR's row (or the parts the checklist binds to) and succeeds in the same call. The same holds when the PR has no projection row yet (a PR opened since the last poll): an on-demand read confirms the PR is open, is on the lane's branch and has the given head, and the call succeeds. When GitHub's head differs from the given head, it still refuses with the current message. When the on-demand read is unavailable or held by the rate-limit floor (#355), it refuses as today. The on-demand read counts toward the on-demand spend in the poll log. Tests cover all three paths, and `docs/tools.md` drops the retry advice for the confirmed case.

## References

- src/plotroom/core/ledger.py (`_explain_head_mismatch`), the PR-head read in src/plotroom/adapters/github/details.py (`read_pull_head`)
- the earlier refusal-message fix: backlog bug "lane_ready refusal hides that the projection is behind"
- found in a trial on 0.3.1, 2026-12-04

## Notes

- Decision: 2026-12-04, filed on mgd43b's go-ahead: "File all four".
