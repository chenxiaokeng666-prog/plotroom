# A session, call by call

The run that the README's demo replays, with each call and its result. Back to the [README](../README.md).

This is a real run against a local daemon, trimmed to the fields that matter. The orchestrator
starts two lanes, and both workers reach for the same fixture.

```text
orchestrator  lane_start(lane="api",   worker="api",   branch="feat/user-endpoint", work_items=["#12"], request_id="start-api")
orchestrator  lane_start(lane="tests", worker="tests", branch="test/user-fixtures", work_items=["#13"], request_id="start-tests")
api           claim(lane="api",   globs=["src/api/users.py", "tests/fixtures/user.json"], reason="add the email field", request_id="claim-api")
tests         claim(lane="tests", globs=["tests/fixtures/user.json"], reason="regenerate fixtures", request_id="claim-tests")
```

Before either lane has opened a PR, the orchestrator's `next()` has the collision at the top:

```json
{
  "ok": true,
  "data": {
    "cursor": 5,
    "items": [
      {
        "id": "item_4",
        "kind": "claim_overlap",
        "state": "open",
        "context": {
          "lanes": ["api", "tests"],
          "claims": [
            {"lane": "api", "glob": "tests/fixtures/user.json", "reason": "add the email field"},
            {"lane": "tests", "glob": "tests/fixtures/user.json", "reason": "regenerate fixtures"}
          ]
        },
        "suggested_actions": ["Coordinate the lane claims"]
      }
    ]
  }
}
```

You settle it, the orchestrator records your words, and the tests lane steps back. The overlap
clears on its own, and the next `next()` returns `{"cursor": 8, "items": []}`. In these short
lines, `→` shows the result's `data`, except for the refusal at the end.

```text
orchestrator  decide(who="maintainer", exact_words="api owns user.json; tests waits for it",
                     where_ref={"kind": "chat", "ref": "fixture-chat-1"}, governs=["#13"], settles=[],
                     request_id="decide-fixture")
              → {"decision_id": "dec_01a23059-…"}
tests         release(lane="tests", globs=["tests/fixtures/user.json"], request_id="release-tests")
```

Later the tests worker needs an answer. The orchestrator is blocked in `wait`, passing the cursor from
its last `next()`, and it wakes the moment the worker asks:

```text
tests         lane_update(lane="tests", waiting_on="orchestrator", request_id="ask-orch")
orchestrator  wait(cursor=8, timeout=30) → {"cursor": 9, "item": {"kind": "lane_waiting", "subject_ref": "tests",
                                            "suggested_actions": ["Reply to the worker"]}}
```

If nothing changes before the timeout, `wait` returns `"item": null` and a cursor to pass to the
next call.

Then the orchestrator's chat compacts. A fresh one recovers the lane and your exact words:

```text
orchestrator  snapshot(lane="tests") → {"id": "tests", "branch": "test/user-fixtures", "work_items": ["#13"],
                                        "state": "active", "waiting_on": "orchestrator", "pr": null}
orchestrator  decisions()            → {"decisions": [{"who": "maintainer", "exact_words": "api owns user.json; tests waits for it",
                                        "where_ref": {"kind": "chat", "ref": "fixture-chat-1"}, "governs": ["#13"]}]}
```

And a worker can't take the orchestrator's job:

```text
api           lane_start(...) → {"ok": false, "error": {"code": "forbidden",
                                  "message": "role 'worker:api' may not execute lane_start"}}
```

Every write takes a `request_id`. Retrying a call with the same `request_id` for the same role
is safe. `claims(lane="api")` lists a lane's path claims.

![Selected output from a local Plotroom run. Both the api and tests lanes claim tests/fixtures/user.json. The orchestrator's next call returns an open claim_overlap item.](assets/claim-overlap.png)
