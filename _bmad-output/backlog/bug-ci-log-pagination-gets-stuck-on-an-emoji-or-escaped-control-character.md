---
id: 57
type: bug
title: "CI log pagination returns the same empty page forever on an emoji or escaped control character"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P2
tracker_id: "452"
remote: "https://github.com/mgd43b/plotroom/issues/452"
tracker_status: backlog
---

# CI log pagination returns the same empty page forever on an emoji or escaped control character

## Description

An operator paging a kept CI log can get a page with no lines whose `next_offset` is the offset just read, so following it repeats the page forever. Segments are sized by a three-byte character, but an emoji costs four bytes and an escaped control character (ESC in a colored log, say) costs six once serialized. A segment that no longer fits is dropped and the page returns its own offset.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Page a kept log made of 1,000 copies of one character from offset 0 with a 256-byte budget.

Actual: ASCII gives three segments and `next_offset=3`, and a euro sign one segment and `next_offset=1`. `😀` and U+0002 give `lines=[]`, `offset=0`, `next_offset=0`.

Expected: every page holds at least one segment and moves forward, and paging reads back the whole text.

Reproduced on main `9a98895` in unit tests: `empty page for '😀'` and `page at 0 continues at 0`.

## Cause Hypothesis

The segment width is computed from a three-byte character, while the page budget counts serialized bytes, in which some characters cost more. The page loop drops a segment that does not fit and sets the continuation to the page's own offset.

## Acceptance Criteria

1. **Every page moves forward**
   **Given** a kept log of emoji, control characters or other expensive characters
   **When** it is paged with any budget the tool accepts
   **Then** every page holds at least one segment and its `next_offset` is past its `offset`, or the call is refused with a reason
2. **Paging reads back the whole log**
   **Given** the same log
   **When** its pages are followed to the end
   **Then** the joined text equals the kept log
3. **Ordinary logs page as before**
   **Given** an ASCII or euro-sign log
   **When** it is paged
   **Then** its pages and offsets are unchanged
4. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
5. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the expected behavior already holds, with the evidence recorded in Notes; this supersedes 1 to 4

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "CI log pagination gets stuck on an emoji or escaped control character"
- Pagination contract — docs/tools.md, `ci_log(job)` paragraph ("pages through the job's kept log")

## Notes

- Code locations, for the builder: `render_job_log(log, 0, 256)` reproduces it; `_log_segment_width`, `_fits` and the page loop in `src/plotroom/core/snapshot.py`.
- Risk: low, because a wrong page size only changes how a log is paged.
