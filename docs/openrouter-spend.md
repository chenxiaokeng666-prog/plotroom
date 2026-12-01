# Track OpenRouter spend

How to meter a run's spend against its cap with an OpenRouter key, using `budget_open` and `budget_status`. Back to the [README](../README.md).

Add a binding for the exact run ID you will pass to `budget_open`. Use a dedicated inference
key with a positive, non-resetting OpenRouter USD cap and shared OpenRouter billing. Use a
new key per run and keep inference for that run on that key for its lifetime.

```toml
[projects.example.openrouter.trial]
key_file = "/run/secrets/openrouter-trial"
key_sha256 = "<SHA-256 of the trimmed mounted key>"
```

Compute the SHA-256 from the key text after trimming surrounding whitespace, without printing
the key. Keep the digest in private configuration and the key in an owner-controlled mounted
file. Relative paths are based on the configuration file. Keep the binding and key dedicated
to the same run across restarts. A replacement key requires a new run ID. A changed file
fails the configured digest check. Plotroom keeps an opaque reservation in the project ledger
to prevent reassigning an existing budget or reusing its key for a different run in the same
daemon data directory, including inactive projects. Across separate data directories, keep the
key dedicated to its original run.

Open a budget for `run="trial"` with `provider="openrouter"`, the active lane,
a `cap_usd` at least as high as the provider cap, and a `key_scope` of `staging`
or `production`. Budget registration checks the mounted key and provider cap before reserving
the key. The daemon reads lifetime `data.usage` in USD on the project tick.
`budget_status(run="trial")` shows accepted spend and when Plotroom saw it.
Provider accounting may lag. Equal, lower, incomplete, and BYOK readings preserve the previous
spend and as-of. The provider key cap supplies the spend boundary during reporting delay.
After a lane archives, its budgets can reconcile for two minutes. The key remains reserved
when polling stops.
[OpenRouter current-key API](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-key)
