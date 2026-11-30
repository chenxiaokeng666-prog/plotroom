# Dedicated branch-update observation

The GitHub fixture branch-update workflow is for [#67](https://github.com/mgd43b/plotroom/issues/67). Its default preflight reads public evidence without a credential. It checks the dedicated repository, current main, immutable ancestor, README append, and empty open PR list.

## Approval for one acceptance run

Approve one first-attempt manual dispatch by the owner on the reviewed Plotroom main SHA, with phase acceptance and explicit write authorization. The target is exclusively the dedicated fixture repository. Use the reviewed fixture ancestor and base values below.

| Input | Value |
| --- | --- |
| Repository | mgd43b/plotroom-test |
| Ancestor | 86ecdf31c557eaa1bf619bfa3fca29d213d7c6ef |
| Main before and after | 9a6ce8a89a15046c18dbfa5d7d2af88bb0edbc14 |

Approval includes exclusive use of the run-owned ref and PR until the update and cleanup are resolved. GitHub's README edit checks the file blob, and ref deletion takes a branch name. The runner checks ownership and refs immediately before setup and cleanup writes. Those checks leave a race if another writer uses the disposable ref.

The write budget includes three setup requests, one update-branch request, and up to two cleanup requests. Setup creates a run-named branch at the ancestor, changes only the README heading, and opens one PR against fixture main. Its immutable head is recorded and checked before submission. The original fixture CI can run when the PR opens or synchronizes. Cleanup closes the verified unmerged PR and deletes its verified branch after a confirmed observation.

A fresh stale-CI refusal with matching projection pins and a journal entry for the same head and verdict reasons is required before submission. The runner consumes its attempt before calling GitHub. The observation process reopens the original local daemon state, witnesses the new head, and verifies both planned parents and the combined README edits. Cleanup additionally requires a recorded 202 and current ownership and ref checks.

## Outcome limits

GitHub enforces the expected PR-head SHA and returns 202 on acceptance. The endpoint exposes no expected-base SHA or caller-keyed receipt. Preflight and readback record observed refs and participating commits. Exact-base atomicity and provider idempotency remain unverified.

A timeout, missing response, unexpected state, or changed ref stops the experiment without another submission. Logs identify the run-owned fixture for operator reconciliation. A local restart can continue observation while the same job directory survives. The workflow's local journal has no recovery claim after loss of the hosted runner. A separately dispatched run requires a new approval.

Controller merge execution remains disabled. This workflow records a branch-update observation only, and the full #67 live acceptance stays open.

## Atomic fixture modes

The same workflow also accepts `atomic-preflight` with `authorize_writes=false` and `atomic-acceptance` with `authorize_writes=true`. Atomic preflight uses the approved fixture PAT for read-only identity, rule, PR, ref and Git object checks. It leaves the existing public default preflight and legacy acceptance modes available. Both atomic modes take `atomic_scope` and `expected_sha`. The workflow still requires the legacy `fixture_ancestor` and `fixture_base` dispatch fields, which the atomic modes ignore.

An atomic dispatch requires the owner to initiate attempt 1 on the current, fully reviewed Plotroom main SHA. The workflow verifies that SHA against the checkout and upstream main. The runner verifies its dispatch context and confirms that the same client making requests authenticates as `mgd43b` (GitHub user ID 1309420) in the dedicated `mgd43b/plotroom-test` fixture. Use the existing `PLOTROOM_GITHUB_FIXTURE_GITHUB_TOKEN` fine-grained PAT. The owner must confirm it selects only that fixture and grants Contents write and Pull requests read. The workflow writes credentials to a private runner-temp file, clears the step environment variables before starting Python, and removes local state when the job exits.

### Exact atomic scope

| Field | Reviewed value |
| --- | --- |
| `node`, `number` | Fixture repository GraphQL node ID and open non-draft PR number. Both PR sides must be in that repository. |
| `scratch_prefix` | `refs/heads/plotroom-67-atomic/<label>` for this dispatch. |
| `head_ref`, `base_ref` | Two different full refs below that prefix. The base is the PR target. |
| `receipt_prefix` | `refs/tags/plotroom-67-atomic-receipts/<label>` with the same label. |
| `head`, `base`, `ancestor` | Full OIDs H, B and A. A pinned B...H comparison must show divergence at A, a complete bounded commit list ending at H, and only the reviewed README edit on the head side. Review the full approved merged tree, including any pre-existing fixture metadata from the base. |
| `default` | Actual fixture default branch name, which must be outside the scratch namespace. The runner reads its name from repository metadata. Its ref has no place in the request allowlist. |
| `tree` | Independently reviewed merged tree OID T. GitHub's ready test-merge object must have that tree and parents [B, H], and T must differ from H's tree. A pending mergeability result permits up to four one-second waits with fresh PR pin checks. |
| `creation_rule_id`, `creation_updated_at` | Exact numeric ID and offset-aware `updated_at` (including any fractional seconds) for the active repository tag ruleset restricting receipt creation. |
| `immutable_rule_id`, `immutable_updated_at` | A separate active repository tag ruleset ID and pinned `updated_at` for update and deletion restrictions. |

The receipt is a direct commit tag. Its name is the reviewed receipt prefix, a slash, and the SHA-256 hex of `plotroom-fixture-67-v1:<numeric-repository-id>:branch_update:<number>:<head>`. Both rulesets must include exactly that receipt ref, with no exclusions. With visible bypass metadata, creation permits a single always bypass for the owner or the explicitly reviewed repository-admin role (ID 5). Immutability permits no bypass. A GitHub Actions app bypass cannot distinguish between workflows and is outside this design.

Before approval, the owner independently checks the exact rule versions, bypass identities, effective receipt read access, and administrator-enforced protection of the exact scratch base with no bypass. Approval includes exclusive use of these refs and the PR for the experiment. A preflight report of `pinned-version-owner-review-required` means the PAT's ruleset response omitted bypass actors. The owner must review those exact versions and actors with an appropriately authorized identity before approving acceptance. Missing, truncated, different or otherwise unverifiable policy blocks the experiment. Policy provisioning is an owner step outside the runner. The runner reads the exact scratch base with GitHub’s Contents-readable Get a branch endpoint at preflight and immediately before atomic submission. It requires the pinned OID, enabled protection, required status checks enforced for everyone, and the exact fixture context. Before accepting a write dispatch, the owner independently rereads the complete classic rule, including its exact branch pattern, administrator enforcement and non-strict status checks. Missing or changed branch evidence stops the runner.

### Write and recovery evidence

Acceptance permits one detached commit with tree T, parents [H, B], and a scoped receipt stamp. The runner reads back the object and durably records its OID M before one GraphQL `updateRefs` call. That call asserts base B → B, head H → M, and absent receipt → M together, with `force: false` on all three updates. A pre-existing receipt, drifted precondition, unchanged head tree, or unverified receipt blocks the corresponding write or recovery. The client does not retry provider requests.

After a confirmed transaction, the fixture withholds acknowledgment on purpose. A fresh process reopens the same private SQLite state with a GET-only port, validates the protected receipt against the prepared OID and original pins, and checks for exactly one `core.branch_updated` event. A lost response follows the same recovery path. If the submit child exits unsuccessfully, the workflow starts read-only observation only when the private prepared-OID file survived. Observation still requires the original durable authorization and a matching receipt. An absent or invalid receipt leaves the action pending reconciliation. Read-only cleanup verification checks the exact open PR, head, base and retained receipt. Any later deletion or PR closure needs separate fixture authorization. Loss of the hosted runner's state ends local recovery, and the remote receipt remains available for operator inspection.

The previously approved PAT used the [legacy write observation](https://github.com/mgd43b/plotroom/actions/runs/46011166846). The separate [receipt ACL probe](https://github.com/mgd43b/plotroom-test/actions/runs/46336591066) showed that its ordinary Actions token could change an unprotected control tag and was denied creation, update, and deletion on the protected receipts. Those observations apply to the tested scope. They provide neither current policy nor a combined runtime acceptance run.

The runner uses the real local runtime and store with synthetic projection data. Its scratch target is the projected default, with seeded CI, review, text, and overlap evidence. That exercise covers the stale-CI refusal and pinned recovery event locally. A dedicated run would add GitHub mutation and receipt evidence. #70's native gate and normal event-driven coverage, and #67's production-policy acceptance, require their own evidence. The modes do not activate the application controller.
