---
id: 26
type: story
title: "Wake GitHub polling from signed webhooks"
parent: epic-one-inbox
covers: [R13]
after: [23]
refined: true
hitl: false
risk: medium
tracker_id: "439"
remote: "https://github.com/mgd43b/plotroom/issues/439"
tracker_status: backlog
---

# Wake GitHub polling from signed webhooks

## Description

A signed GitHub delivery can wake the existing poller between intervals. This lets a trial on a private consumer repository observe GitHub changes promptly while keeping the polling-only installation usable.

## Acceptance Criteria

1. **The poll supplies the GitHub fact** (R13)
   **Given** a configured repository and a GitHub API fixture whose current facts differ from signed, duplicated or out-of-order deliveries
   **When** the receiver accepts the hints and the scheduler runs the refresh
   **Then** only observations from GitHub reads enter the existing projection through the single writer, using the existing deduplication and stale-write guards
   **And** partial observations leave unrelated resources and whole-repository coverage intact. A scoped refresh may advance a cursor only for a resource it actually reads with the existing coverage checks. Identical scheduled and forced observations produce one fact.

2. **Polling works with or without the receiver** (R13, C9)
   **Given** a GitHub project with no signing secret configured, and a second run with one configured
   **When** a delivery is posted to `/webhooks/github` in both runs and time passes with no further deliveries
   **Then** the disabled path returns 404 even without a bearer token
   **And** startup reconciliation, normal cadence and recovery polling work in both runs, including after a restart with pending hints lost.

3. **Authenticate the raw body** (R13)
   **Given** repository and GitHub App JSON deliveries and signing secrets from the project-named environment variable, a mounted secret file or a secret-manager reference
   **When** raw bytes arrive with a valid, absent or wrong `X-Hub-Signature-256`, or a body exceeds 2 MiB
   **Then** the server bounds the body, including streamed bodies without a declared length, and compares HMAC-SHA256 in constant time before JSON parsing
   **And** absent, malformed or repeated signature headers return 401 before reading the body. With a well-formed signature header, exceeding the limit returns 413, and a digest mismatch on a bounded body returns 401. Neither rejection parses JSON, schedules work or reads GitHub. Unresolvable references fail closed for their projects while interval polling continues.
   **And** delivery logs contain the recognized event type or a fixed placeholder, the delivery ID if it is a valid UUID, and the outcome. Body, signature and secret stay out of logs, responses and records.

4. **Route to matching project bindings** (R13, initiative R27)
   **Given** multiple projects, including two that name the same repository, with a mix of independent and explicitly shared signing secrets
   **When** a signed delivery arrives on the shared path
   **Then** work goes only to projects whose signing key verified and whose configured repository matches `repository.full_name` case-insensitively
   **And** an unknown repository, a known repository with no matching signing binding, and an eligible repository receive the same empty 202. Existing host validation applies, and the webhook cannot authenticate an MCP or backup request.

5. **Acknowledge, coalesce and bound background work** (R13)
   **Given** a blocked GitHub read, a burst of deliveries for the same target, and a storm of distinct targets across projects
   **When** deliveries arrive, including a recent redelivery and a signed `ping`
   **Then** the receiver returns empty 202 responses without waiting for GitHub or the writer, and the signed `ping` returns an empty 200 without scheduling work
   **And** one fixed one-second window from the first eligible delivery combines refresh steps for the same target into one poll. Group by project and target identity: PR number, head SHA, default branch, repository issue/comment work, deployment ID or repository-wide cycle. A later window can queue a follow-up even while the earlier poll is running. A recent `X-GitHub-Delivery` is suppressed even after that first poll completes. A scheduled refresh that starts after the window can satisfy a target if it covers the requested steps.
   **And** forced work is limited to six starts and 30 GitHub API requests per project per rolling minute. Every request, including pagination and fallback, must stay above the existing GitHub rate floor and respect cooldown. A due interval poll takes priority at the next safe read boundary, with its deadline independent of forced work. An interrupted forced poll must leave coverage and cursors consistent.
   **And** pending work is bounded at 64 targets per project. Check and record each eligible delivery ID atomically with scheduling, retaining up to 4,096 IDs per project for up to 24 hours in memory. A verified work delivery without a valid ID receives 202 without scheduling. Excess hints can be dropped. The interval poll retains its own backoff and access to the gate reserve.

6. **Refresh the narrowest supported scope** (R13)
   **Given** authenticated GitHub events with GitHub-shaped payloads and known or missing target identities
   **When** the receiver schedules a refresh
   **Then** it follows the mapping below. Unavailable or ambiguous targeting for a handled event falls back to the ordinary repository-wide PR and detail poll cycle, subject to the forced-read budget. Verified unknown event types get an empty 202 and start no work. A verified supported event with malformed JSON gets an empty 400 and enters neither the queue nor the delivery cache.

   | Delivery | Existing read to run |
   | --- | --- |
   | `pull_request` | Read the named PR's current state by number and run its PR detail reads. Reuse the PR observation path without moving the PR list cursor. |
   | `pull_request_review`, `pull_request_review_comment`, `pull_request_review_thread` | Refresh the named PR's review threads against its current API-observed revision. |
   | `check_run`, `check_suite` | Refresh checks by head SHA for a known PR or default-branch head. Keep the existing status and check pairing where required. Use the SHA when fork deliveries omit associated PRs. |
   | `status` | Read statuses for the named, projected head SHA together with the check generation they support, following the existing commit-status policy. |
   | `workflow_run` | Refresh the default-branch run/CI step for a matching default-branch run and the checks for the relevant head. For a known PR head, refresh its checks. |
   | `push` | For the API-observed default branch, refresh its head, CI and checks. If the payload's default branch differs from the recorded branch or no default branch is recorded, re-read GitHub to resolve it. Ignore confirmed nondefault branch pushes and tag pushes. |
   | `issues` | Refresh the repository's issue step, including comment history for a newly closed ask and the issue tree when configured or required by goals. The current issue reader verifies a repository-wide listing. |
   | `issue_comment` | For an issue, run the issue and comment steps so the existing cursor and ask-history paths see the change. A PR conversation comment has no ordinary comment projection and falls back to the repository-wide cycle. |
   | `label` | Run the repository-wide cycle for a repository-scoped delivery. This event names a label without a PR or issue identity. An organization delivery without a repository is ignored. A PR label operation delivered as `pull_request` targets that PR and includes its label read. |
   | `deployment`, `deployment_status` | Refresh the named deployment and its statuses, reading the deployment from GitHub before using the existing per-deployment status step. |

   Use only validated identifiers to select reads on the project's configured GitHub API. API results determine branch, state, revision, labels and check conclusions.

7. **Observe actual poll activity** (R13)
   **Given** an isolated instance and a mix of accepted, rejected, deduplicated and coalesced deliveries
   **When** the counters and snapshot are inspected
   **Then** the existing structured logs report counts of received deliveries, successful signature verifications, rejected requests, forced polls started, and eligible hints absorbed by existing pending or scheduled work
   **And** the project's snapshot GitHub health includes `last_webhook_poll_at` for the most recent forced poll started in the current process, including a poll that later fails. Capture it with the other health fields and leave it unset until the first forced poll. Pings, ignores, capped hints and scheduled polls alone do not advance it. `/readyz` retains its existing semantics and response.

8. **Configure hosted delivery explicitly** (R13)
   **Given** default and opted-in Helm values and the installation documentation
   **When** the chart is rendered and an operator follows the setup
   **Then** defaults leave the receiver disabled. An opted-in project can use an existing Kubernetes Secret name and key. The chart can expose the exact webhook path through an optional ingress that preserves the host check. Specify how to add the public hostname to `allowedHosts` and terminate TLS at the ingress, tunnel or proxy.
   **And** `docs/running.md`, `docs/features.md` and `README.md` cover repository webhook and GitHub App setup, JSON delivery, secret configuration, event selection and any App permissions needed, the operator's choice of tunnel or ingress, and continuing interval polling.

9. **Replay against the published package** (R13, live acceptance)
   **Given** the released package running in an isolated local instance with a controlled GitHub HTTP read fixture, its fixture credential, an interval long enough to distinguish a wake-up, and repository and App-format payloads from GitHub documentation or recorded deliveries
   **When** startup polling has finished, the fixture serves a new observation before each valid replay, and a fresh delivery is then replayed with an invalid signature
   **Then** the signed replays return 202 and show the fixture's API facts and the webhook poll timestamp in snapshot before the next interval. The invalid replay returns 401 and starts no poll.
   **And** the replay uses no repository webhook creation or configuration. A real GitHub-originated delivery in a trial on a private consumer repository needs separate owner authorization.

## Boundaries

- Provider reads, projection ownership, merge-gate evidence rules and readiness keep their existing contracts. Forced reads use those same contracts and can be scoped to fewer resources.
- The receiver holds only transient hints and delivery IDs. Interval polling covers lost hints and any GitHub facts already supported by the adapter.

## References

- Parent — [One inbox, R13](https://github.com/mgd43b/plotroom/blob/main/_bmad-output/initiative-orchestration-control-plane/tickets/epic-one-inbox/epic-one-inbox.md#requirements)
- Architecture — [AD-19](https://github.com/mgd43b/plotroom/blob/main/_bmad-output/initiative-orchestration-control-plane/architecture-orchestration-control-plane/architecture-orchestration-control-plane.md#ad-19--signed-github-deliveries-wake-polls-adopted)
- Prerequisite — [Project GitHub secret-manager references](https://github.com/mgd43b/plotroom/issues/274)
- GitHub Docs — [Webhook events and payloads](https://docs.github.com/en/webhooks/webhook-events-and-payloads)
- GitHub Docs — [Validating webhook deliveries](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)
- GitHub Docs — [Creating webhooks](https://docs.github.com/en/webhooks/using-webhooks/creating-webhooks) and [Using webhooks with GitHub Apps](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/using-webhooks-with-github-apps)

## Notes

- Use one signing source per project: `webhook_secret_file` or `webhook_secret_ref` under its GitHub settings, or the `PLOTROOM_<PROJECT>_GITHUB_WEBHOOK_SECRET` environment binding. Reject ambiguity from conflicting sources or project IDs mapping to the same environment binding. Resolve references away from request handling with the existing secret resolver interface.
- Medium risk. The receiver crosses a public HTTP boundary, and signing plus project routing govern which project spends GitHub reads.
- Add regressions for criteria 1–8 in the build PR. Use request and poll fixtures for 1–7, chart renders and a documentation check for 8, and the installed-package replay for 9 after release.
