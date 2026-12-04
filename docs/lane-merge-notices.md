# Telling a lane its PR merged

When Plotroom first records a pull request's merge commit, it tells the lane's worker once, in
the worker's configured channel. The message names the pull request, the lane and the merge
commit:

```text
Pull request #12 of lane worker-a merged as 0123456789abcdef0123456789abcdef01234567.
```

The notice is queued as a `send` action keyed by the merge observation, so a repeated poll or a
daemon restart never queues a second one. A merge that GitHub reports before its merge commit is
told when the merge commit arrives. A pull request that no lane owns tells no one.

A worker with no route cannot be told. Plotroom opens a `lane_merge_unrouted` item for the
orchestrator instead, naming the lane, the worker, the pull request and the message text. Send
the text yourself, then add a route so later merges reach the worker.

A route names a worker, so for a worker that is `shared` or holds several lanes none can reach one
lane. With no route, Plotroom opens a `lane_merged` item of that worker instead, naming the lane.
The session bound to the lane reads it with `next` or `wait` and acknowledges it, and the
orchestrator sees it too.

Archiving a lane closes its `lane_merge_unrouted` and `lane_merged` items. Those left open for a
lane archived earlier close on the next tick.

## Configure the routes

A route is a property of the worker in the project's table. Use `switchboard_address` for a
worker reached through the Switchboard relay (for example a Codex session), or `claude_session`
for a Claude Code session reached through the outbox and drain.

```toml
[projects.example]
drain_session = "11111111-1111-4111-8111-111111111111"

[projects.example.switchboard]
board = "example-board"

[projects.example.workers.codex-worker]
switchboard_address = "codex-worker"

[projects.example.workers.claude-worker]
claude_session = "22222222-2222-4222-8222-222222222222"
```

- **Codex through the relay.** The `switchboard` table names the board. Each worker's
  `switchboard_address` is the relay address Plotroom sends to. See
  [Running Plotroom](running.md) for the relay and the bridge.
- **Claude through the outbox.** The message waits in the outbox until the project's drain
  session leases it, delivers it to the worker's `claude_session`, and marks it done. The
  `drain_session` setting names that session; run the drain with the `drain` role token.

If a worker has both, the relay address wins.
