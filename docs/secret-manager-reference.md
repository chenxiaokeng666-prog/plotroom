# Name the GitHub credential by a secret-manager reference

A project's GitHub token can be given as a reference instead of a value. The daemon resolves the
reference itself, so the token sits in neither the environment nor a plain file, and `serve`
needs no password-manager wrapper. Plotroom supports 1Password references (`op://`) first.

```toml
[projects.example.github]
repository = "owner/repository"
token_ref = "op://Vault/Item/field"
```

`token_ref` replaces the `PLOTROOM_<PROJECT>_GITHUB_TOKEN` variable and `token_file`; a config
that combines it with `token_file` or `app` is refused, and the variable is ignored when
`token_ref` is set.

## How it behaves

- **One approval.** The daemon runs `op read --no-newline <reference>` the first time it needs the
  token, so the 1Password desktop app asks once. Every poller shares that one resolution, and the
  token stays in the daemon's memory.
- **Rotation.** If GitHub answers 401, the daemon drops the token and resolves the reference again
  on the next read.
- **Failure.** If the CLI is missing, the person declines, or the reference does not exist, the
  project reports GitHub as unavailable with the reason, for example `GitHub token reference could
  not be resolved (1Password did not answer in time)`. It retries on a later poll, at most once
  every 30 seconds. The reason never contains the token or the CLI's output.
- **Nothing written.** The token is not written to the ledger, to a log or to disk.

## Set it up

1. Install the 1Password CLI (`op`) and turn on its desktop-app integration, so `op read` asks the
   desktop app for approval instead of a password.
2. Copy the secret reference from the item's field in 1Password.
3. Check it from a terminal: `op read --no-newline "op://Vault/Item/field" | wc -c` prints the
   token's length when the reference works.
4. Put it in `token_ref` and start `plotroom serve --config <config>`. Approve the one 1Password
   prompt. `snapshot` then reports `github.available: true`.
