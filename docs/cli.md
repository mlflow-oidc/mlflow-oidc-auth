---
title: "CLI"
description: "The two commands: mlflow-oidc-server, the wrapper that loads cloud configuration and starts MLflow, and mlflow-oidc-auth trash cleanup and sweep-permissions for operators."
---

The package installs two commands. `mlflow-oidc-server` starts the server;
`mlflow-oidc-auth` is the operator command that runs in-process against the same
configuration and databases as the server.

## `mlflow-oidc-server`

Loads configuration from the [configuration providers](configuration-providers.md)
(AWS Secrets Manager, Azure Key Vault, HashiCorp Vault, Kubernetes Secrets), exports it
to the environment, then replaces itself with `mlflow server --app-name oidc-auth`
(`execvp`, no subprocess — the standard container-entrypoint pattern). Every argument it
does not own is passed through to `mlflow server` unchanged:

```bash
mlflow-oidc-server --host 0.0.0.0 --port 8080 --workers 4
mlflow-oidc-server --artifacts-destination s3://bucket/ --backend-store-uri postgresql://…
```

| Option | Meaning |
|---|---|
| `--show-config` | Print the resolved MLflow configuration (secrets masked) and exit |
| `--dry-run` | Print the `mlflow server` command that would run, with the resolved environment, and exit |

Both are the way to check what a cloud deployment will actually start with, before it
starts. URI passwords are masked in everything the command prints or logs.
`--show-config` lists the resolved `MLFLOW_*` server variables (existing environment
wins over provider values); it does not print the plugin's own configuration.

The wrapper has no `--env-file` of its own, and passing one through puts it after
`mlflow server`, where MLflow does not accept it. `MLFLOW_*` options in a `.env` file are
therefore not applied by the wrapper — use `mlflow --env-file .env server --app-name
oidc-auth …` for that shape (the plugin's own variables are read from `.env` either way
once the server starts).

Plain `mlflow server --app-name oidc-auth` remains equivalent when configuration comes
from the environment or an `--env-file` alone; the wrapper earns its place when secrets
live in a cloud provider. See [Deployment](deployment.md).

## `mlflow-oidc-auth trash`

Empty MLflow's trash and clean up the permission rows it leaves behind — **use this
instead of `mlflow gc`**, which knows nothing about the plugin's permission rows and
leaves them orphaned. The commands call the same code as the
[trash API](api-reference.md#trash-management), in-process: no HTTP call, no admin token
to mint for a garbage-collection job.

:::caution
There is no authentication here, by design: the command acts with the database
credentials of the process that runs it. Whoever can run it inside the pod already holds
those credentials, which is full access — it grants nothing new. Every action is audited
under the fixed actor `system:cli`. Run it where you would run a database migration, not
where you would run a user command.
:::

Configuration is the server's: providers are applied first, then the tracking store comes
from `--backend-store-uri` or `MLFLOW_BACKEND_STORE_URI`, and the artifact destination
from `--artifacts-destination` or `MLFLOW_ARTIFACTS_DESTINATION`. Output is one JSON
document on stdout; logs and audit events go to stderr. Exit codes: `0` everything
requested was done, `1` something failed or was refused, `2` usage or configuration
error.

### `trash cleanup`

Permanently delete trashed runs and experiments, then their permission rows.

```bash
# Report what would go, delete nothing
mlflow-oidc-auth trash cleanup --dry-run --older-than 30d

# The scheduled job
mlflow-oidc-auth trash cleanup --older-than 30d

# Specific entities (they must already be in the trash)
mlflow-oidc-auth trash cleanup --run-ids <id>,<id> --experiment-ids <id>
```

| Option | Meaning |
|---|---|
| `--older-than DURATION` | Only entities in the trash longer than this, e.g. `30d`, `1d2h3m4s`. Empty or zero is refused — it would select the whole trash |
| `--run-ids IDS` | Comma-separated run ids to delete permanently |
| `--experiment-ids IDS` | Comma-separated experiment ids to delete permanently, with their runs |
| `--dry-run` | Report what would be deleted (ids capped, with counts) and delete nothing |
| `--workspace NAME` | The workspace to clean (workspaces enabled only) |
| `--all-workspaces` | Clean every workspace |
| `--backend-store-uri URI` | Tracking store URI (default `MLFLOW_BACKEND_STORE_URI`) |
| `--artifacts-destination URI` | Artifact destination behind `mlflow-artifacts:` URIs (default `MLFLOW_ARTIFACTS_DESTINATION`) |

With workspaces enabled you must say which: `--workspace NAME` or `--all-workspaces`
(the two together are refused, and named run/experiment ids belong to one workspace, so
they pair with `--workspace`, not `--all-workspaces`). With workspaces disabled,
`--all-workspaces` is accepted and means the one unscoped cleanup. A dry run that finds
runs it would keep is information, not failure — it still exits `0`.

### `trash sweep-permissions`

Remove permission rows of experiments that no longer exist — the orphans left by
deletions that bypassed the plugin (a stock `mlflow gc`, a manual database edit).

```bash
# Dry run is the default: report the orphaned rows, delete nothing
mlflow-oidc-auth trash sweep-permissions

# Delete them
mlflow-oidc-auth trash sweep-permissions --apply
```

| Option | Meaning |
|---|---|
| `--apply` | Delete the orphaned rows. Without it nothing is deleted |
| `--max-pages N` | Most sweep pages (1,000 lookups each) to run. Default `50` |
| `--backend-store-uri URI` | Tracking store URI (default `MLFLOW_BACKEND_STORE_URI`) |
| `--artifacts-destination URI` | Artifact destination (default `MLFLOW_ARTIFACTS_DESTINATION`) |

The report counts checked, missing and unresolved experiments. An experiment that can be
proven neither gone nor present is kept and listed as unresolved; with `--apply`, leaving
any unresolved exits `1`, as does stopping early at `--max-pages` (run again with a
higher limit; the report carries the cursor to continue from).
