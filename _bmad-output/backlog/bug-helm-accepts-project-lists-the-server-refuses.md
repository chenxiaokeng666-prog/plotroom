---
id: 65
type: bug
title: "The Helm chart accepts project lists that the server then refuses to start with"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: low
severity: P2
tracker_id: "460"
remote: "https://github.com/mgd43b/plotroom/issues/460"
tracker_status: backlog
---

# The Helm chart accepts project lists that the server then refuses to start with

## Description

The chart's values schema has no entry for `projects`, and the config template renders each entry as a project table. A duplicate, an empty list or an uppercase name passes `helm lint --strict` and `helm template`, and the rendered configuration is one the server always refuses, so the pod never starts.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Run `helm lint --strict` and `helm template` with each of `projects=["fixture","fixture"]`, `projects=[]` and `projects=["Fixture"]`.
2. Start the server on each rendered configuration.

Actual: Helm exits 0 for all three. The server refuses them: a project declared twice, no projects configured, and a project id that must be a lowercase slug.

Expected: Helm refuses each list with a message about `projects`.

Reproduced on main `9a98895` with a test that renders each list and loads the rendered configuration with the server's own loader.

## Cause Hypothesis

`projects` was never added to the values schema, so Helm checks nothing about it.

## Acceptance Criteria

1. **Helm refuses a list the server would refuse**
   **Given** a duplicate, empty or non-slug `projects` value
   **When** the chart is linted or rendered
   **Then** Helm fails with a message that names `projects`
2. **Valid lists still render**
   **Given** the default values and a list of distinct lowercase slugs
   **When** the chart is rendered
   **Then** it renders as before
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers all three lists
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** Helm already refuses them, with the evidence recorded in Notes; this supersedes 1 to 3

## References

- parent — none
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "Helm passes invalid project lists that prevent server startup"
- Helm — docs/running.md, "Run the Helm chart in local kind"

## Notes

- Code locations, for the builder: `deploy/helm/values.schema.json`; `deploy/helm/templates/config.yaml`; the server's slug rule `_SLUG` in `src/plotroom/app/config.py`, which `projectSecrets.propertyNames` already mirrors.
- Risk: low, because a wrong schema can refuse a valid release.
