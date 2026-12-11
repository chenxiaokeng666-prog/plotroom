
- source_plan: `_bmad-output/plan-gh-450-451-459-460-runtime-and-readiness.md`
  summary: A project withdrawn by the background integrity check still accepts signed webhook deliveries and queues wakes for its stopped poller.
  evidence: The webhook receiver is built once from `Daemon.ledgers`, which still lists the withdrawn project; harmless (no ledger read), but it answers 2xx where tools answer `unavailable`.
