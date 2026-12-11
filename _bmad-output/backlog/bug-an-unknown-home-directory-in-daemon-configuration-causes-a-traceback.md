---
id: 74
type: bug
title: "An unknown home directory in daemon configuration causes a traceback instead of a configuration error"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P3
tracker_id: "469"
remote: "https://github.com/mgd43b/plotroom/issues/469"
tracker_status: backlog
---

# An unknown home directory in daemon configuration causes a traceback instead of a configuration error

## Description

The daemon's configuration loader reports an invalid setting with a structured diagnostic and exit code 2. A path that starts with an unknown `~username`, in `data_dir` or `backup_dir`, instead raises an uncaught error during home expansion: the user sees a Python traceback and exit code 1.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Set `data_dir` (or `backup_dir`) to `~plotroom-nonexistent-user/data` in a fixture config.
2. Run `plotroom serve --config <file>`.

Actual: a traceback ending in `RuntimeError: Could not determine home directory.`, exit 1.

Expected: a configuration error that names the setting, exit 2.

Reproduced on main `9a98895` in a unit test of the loader for both settings.

## Cause Hypothesis

Path settings are expanded without catching the error home expansion raises for an unknown user. One setting (`key_file`) already converts it; the others do not, and the CLI catches only configuration errors.

## Acceptance Criteria

1. **The setting is named**
   **Given** a path setting that starts with an unknown `~username`
   **When** the daemon loads its configuration
   **Then** it exits 2 with a configuration error naming that setting, and no traceback
2. **Every path setting behaves the same**
   **Given** any path setting or path environment override the loader expands
   **When** it names an unknown home
   **Then** the same configuration error results
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers `data_dir` and `backup_dir`
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** a configuration error already results, with the evidence recorded in Notes; this supersedes 1 to 3

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "An unknown home directory in daemon configuration causes a traceback"
- Configuration — docs/running.md, `data_dir`

## Notes

- Code locations, for the builder: `load_config` and `_data_dir` in `src/plotroom/app/config.py` (the `key_file` handling is the existing pattern); `_serve` in `src/plotroom/app/cli.py`.
- Risk: low, because error reporting only.
