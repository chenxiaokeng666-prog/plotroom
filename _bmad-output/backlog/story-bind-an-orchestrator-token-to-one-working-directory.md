---
id: 10
type: story
title: "Bind an orchestrator token to one working directory"
parent: none
covers: []
after: []
refined: false
hitl: false
risk: medium
tracker_id: "349"
remote: "https://github.com/mgd43b/plotroom/issues/349"
tracker_status: done
---

# Bind an orchestrator token to one working directory

## Description

Claude Code applies a repository's local MCP entry in every worktree of that repository. So the orchestrator's Plotroom entry is visible to every lane session on the machine, and any lane can call the orchestrator's tools with it. Today only a written rule stops that. Every token for the project is in `~/.config/plotroom/tokens.json` on one machine, so a binding carried by the token itself is the only technical check.

Let a token be bound to a working-directory prefix. A session-id binding is out of scope: nothing reports a session id to the proxy today, and a later story can add one. The stdio proxy reports the directory it runs in when it connects, and the server refuses each call from a bound token whose reported directory is outside the binding. A bound token that reports no directory, a direct HTTP caller for example, is refused. Unbound tokens behave as today.

This is a guard against mistakes, not a security boundary. The client reports its own directory, and every lane runs as the same OS user, which can read the token file. It stops a lane from calling the orchestrator's tools by accident; it does not stop a lane set on doing it. The docs must say so.

## Requirements

Verify:
- A token can be bound, and its binding shown and removed, through the offline token administration; tokens issued before this keep working unbound.
- A call through the stdio proxy from inside the bound directory succeeds; one from outside it, and one from a bound token that reports no directory, is refused with an error that names the binding and not the token.
- Tests cover inside, outside, a sibling directory that shares a prefix string (`/a/b` must not admit `/a/bc`), symlinked paths, and the unbound default.
- The token docs describe the binding and its limit: it guards against mistakes, not against a lane determined to use the token.

## References

- token administration and request-time authentication — src/plotroom/app/tokens.py
- the stdio proxy and MCP server — src/plotroom/adapters/mcp/
- the role model — AD-8 in the initiative's architecture spine

## Notes

- Decision: 2026-12-03, filed on mgd43b's go-ahead: "Yes, file both". Requested by the trial's lead. Framed as a guard against mistakes, since a client-reported directory cannot prove where a call came from.
- Done: 2026-12-03, verified live on 0.3.1 in the trial: a worker token bound to a scratch directory worked from inside it through `plotroom connect --stdio` (launched with `uv --project`). From a lane worktree it was refused with an error naming the binding, not the token. It worked again after `token unbind`, and `token show` reported `bound_to: null`. The orchestrator token was not bound, because its checkout contains the lane worktrees. Built in https://github.com/mgd43b/plotroom/pull/352; issue #349 closed.
- [Closing comment for the worker-token trial](https://github.com/mgd43b/plotroom/issues/349#issuecomment-7393242106)
