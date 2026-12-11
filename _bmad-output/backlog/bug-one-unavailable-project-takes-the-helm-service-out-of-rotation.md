---
id: 56
type: bug
title: "One unavailable project takes the Helm release's only Service backend out of rotation"
parent: none
covers: []
after: []
assignee: ""
refined: false
hitl: false
risk: high
severity: P1
tracker_id: "451"
remote: "https://github.com/mgd43b/plotroom/issues/451"
tracker_status: backlog
---

# One unavailable project takes the Helm release's only Service backend out of rotation

## Description

The chart runs one replica and points its readiness probe at the aggregate `/readyz`, which returns 503 when any project is unavailable. Kubernetes then removes the pod from the Service, so requests for healthy projects stop reaching the daemon too. Project isolation is a requirement: one bad project file should leave only that project unavailable.

## Reproduction

From the bug hunt of 2026-12-10 against main `9a98895`:

1. Render the chart for projects `alpha` and `beta`.
2. Run the daemon configuration with an unreadable ledger for `beta`.
3. Request `/readyz`, `/readyz/alpha` and `/healthz`.

Actual: `/readyz` returns 503 while `/readyz/alpha` and `/healthz` return 200. The rendered probe uses `/readyz`, so the only backend leaves the Service.

Expected: one unavailable project does not fail the probe, and each project's own `/readyz/<project>` reports its state.

Reproduced on main `9a98895` with a test that renders the chart and calls the probe's path on the app with `beta` unavailable: 503.

## Cause Hypothesis

The chart's readiness probe was set to the aggregate endpoint. With a single replica there is no other backend to fail over to, so gating traffic on every project at once only removes the healthy ones.

## Acceptance Criteria

1. **One bad project leaves the others reachable**
   **Given** the rendered chart and a daemon where one of two projects is unavailable
   **When** Kubernetes runs the readiness probe
   **Then** the probe returns 200, and `/readyz/<project>` still returns 503 for the bad project
2. **The release check agrees with the chart**
   **Given** the chart release validation
   **When** it checks the rendered server container
   **Then** it accepts a chart whose probe stays 200 with one project unavailable, still accepts charts packaged before this change, and refuses a chart with no readiness probe
3. **Tests cover the condition found and fixed**
   **Given** the test suite
   **When** it runs
   **Then** a test that fails on the defect and passes on the fix covers the reproduction
4. **Or: no change is needed, with proof**
   **Given** the reproduction
   **When** it is run on the current code
   **Then** the probe already passes with one project unavailable, with the evidence recorded in Notes; this supersedes 1 to 3

## Boundaries

- `/readyz` and `/readyz/<project>` keep their responses.
- Compose's health check is unchanged (it already uses `/healthz`).

## References

- parent — none
- Requirement — _bmad-output/initiative-orchestration-control-plane/tickets/epic-server-and-ledger/tickets/story-safe-migrations-across-project-files.md, Description
- Bug hunt — _bmad-output/plotroom-bughunt-2026-12-10.md, "One unavailable project can take the entire Helm Service out of rotation"
- Kubernetes — https://kubernetes.io/docs/concepts/workloads/pods/probes/#readiness-probe

## Notes

- Assumption: the probe moves to `/healthz`, as Compose's health check already does. The HTTP server starts only after every project has been opened or marked unavailable, so `/healthz` is not ready earlier than `/readyz` would be.
- High-risk check beyond the criteria: after the next release, install the chart on a disposable kind cluster with one unreadable project file and confirm the Service keeps an endpoint.
- Code locations, for the builder: `deploy/helm/templates/server.yaml`; the release validation in `deploy/chart_release.py`.
- Risk: high, because a wrong probe can take a hosted release out of service or leave a broken one in it.
