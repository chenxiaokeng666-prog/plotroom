---
id: 49
type: bug
title: "The CLI has no version flag"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "437"
remote: "https://github.com/mgd43b/plotroom/issues/437"
tracker_status: backlog
---

# The CLI has no version flag

## Description

Operators and acceptance runs have to read package metadata to identify the installed Plotroom version. The top-level CLI should report it directly.

## Reproduction

Run `plotroom --version` with the published Plotroom 0.7.0 installed. It exits with status 2 and prints:

```text
usage: plotroom [-h] {serve,connect,import,watch,gate,bridge,token} ...
plotroom: error: the following arguments are required: command
```

## Cause Hypothesis

The top-level parser requires a subcommand and has no version action.

## Acceptance Criteria

1. **The CLI reports the installed version**
   **Given** an installed Plotroom package
   **When** an operator runs `plotroom --version` without a subcommand
   **Then** the command prints the installed package version to standard output, exits 0, and requires no daemon or configuration.
2. **The version flag has a regression test**
   **Given** the installed CLI entry point and the installed package metadata
   **When** the test invokes `plotroom --version`
   **Then** it asserts that output contains the metadata version and the exit status is 0. The test fails against the reported behavior.

## References

- Release — [Plotroom 0.7.0](https://github.com/mgd43b/plotroom/releases/tag/v0.7.0)

## Notes

- Risk is low because operators can still read the installed package metadata.
