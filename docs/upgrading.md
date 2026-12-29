---
title: "Upgrading"
description: "Upgrade notes and migrations: deny-by-default, workspace-scoped grants and sign-in rules, and what to check before moving to a new release."
---

What changes between releases, and what to do about it. Read the section for the
release you are moving to before you upgrade; the general settings reference is
[Configuration](configuration.md).

## Migrating to deny-by-default

> **Since v7.6.0 the shipped `DEFAULT_MLFLOW_PERMISSION` is `NO_PERMISSIONS`; it was `MANAGE` before** ([#293](https://github.com/mlflow-oidc/mlflow-oidc-auth/issues/293)). This section is for deployments upgrading from an earlier version.

### What changed, and for whom

`DEFAULT_MLFLOW_PERMISSION` decides access when a resource has **no** user, group, regex or group-regex grant. Before v7.6.0 it shipped as `MANAGE`, so a fresh install was open by default: every authenticated user could read, edit and delete every experiment and registered model until grants existed.

Upgrading from an earlier version affects you only if **all** of the following hold:

- you do **not** set `DEFAULT_MLFLOW_PERMISSION` explicitly, **and**
- workspaces are disabled (`MLFLOW_ENABLE_WORKSPACES=false`), **and**
- some users reach resources through the fallback rather than through a grant

With workspaces enabled the global default is not used as a resource fallback for requests that name a workspace — workspace permissions take that role — so such requests are unaffected. A request that names none still gets the global default in single checks; its permission-management lists are narrower (served-workspace gate and cap), see [Workspace Fallback](workspaces.md#workspace-permissions-as-resource-fallback).

### Keeping the previous behaviour

If you want no change at all, set the old value explicitly:

```bash
DEFAULT_MLFLOW_PERMISSION=MANAGE
```

This is supported and keeps working — the change was to the *default*, not to the option — and a startup warning keeps the open default visible.

### Migrating properly (recommended)

**1. Find out how much access is coming from the fallback.** Every permission decision made by the default is logged, and grants are warned about:

```
WARNING DEFAULT_MLFLOW_PERMISSION granted MANAGE on experiment=12 to alice
        because no explicit permission exists (1 such grants for experiment so far)
```

Warnings are throttled (occurrences 1, 10, 100, 1000, …), so treat them as a signal to investigate, not a count. Enable `DEBUG` logging to see every occurrence with its resource and user. With workspaces enabled, permission-management list requests that name no workspace (the lists of what a user can manage) do not count toward these counters or warnings, since they resolve many resources the caller did not name; single checks do.

**2. Create the grants those users actually need.** For each resource that showed up, grant explicitly — to a user, a group, or a name-regex rule. Group and regex grants scale better than per-user ones:

```bash
# via the UI:  Permissions → Experiments / Models
# or the REST API under /oidc/api/
```

**3. Verify with the default already lowered**, in staging:

```bash
DEFAULT_MLFLOW_PERMISSION=NO_PERMISSIONS
```

Anything still reachable is reachable because of a real grant. Anything that breaks was relying on the fallback and needs a grant from step 2.

**4. Upgrade.** With the value set explicitly, or with the grants in place, the new default is a no-op for you.

### If you upgrade without migrating

Users lose access to resources they had no explicit grant for, and see `403`. Nothing is deleted and no permission records change — set `DEFAULT_MLFLOW_PERMISSION=MANAGE` to restore the previous behaviour immediately while you work through the steps above.

### Why this is changing

Open-by-default is a reasonable *adoption* choice — install the plugin and nothing breaks — but it is the wrong default for a plugin whose purpose is multi-tenant isolation. It also silently defeats `RESTRICT_RESOURCE_CREATION`: with a permissive default, that flag denies nothing (the plugin now warns at startup when this combination is configured).

## Upgrading: workspace-scoped grants and sign-in rules (breaking)

This release changes what a running deployment does on upgrade. Upgrade every replica together; the
migrations and a grant backfill run on start. What changes, and what an operator does about it:

- **MLflow 3.16.0 or later is required** (see [Installation](installation.md)).
- **Every existing service account becomes internal.** It signs in only with access tokens issued
  for it; an identity provider's token that reached it by naming it — a service principal's
  client-credentials token, a CI job's workload-identity token — is refused. For each account a
  workload reaches with an IdP token, set its sign-in source to that provider (**Service
  Accounts** page, or `PUT /api/2.0/mlflow/users/{username}/service-account-source` with
  `{"source": "<provider-id>"}`; give `"subject"` too for an administrator account). Any change of
  source revokes the account's access tokens and sessions. Kubernetes service accounts keep
  working. No service account signs in through the browser. See
  [Programmatic access](programmatic-access.md#automation-oidc-service-accounts).
- **Grants on models, prompts and AI Gateway resources belong to one workspace**, and existing
  ones are assigned a workspace on start; with workspaces enabled, a grant the grantee could not
  reach is marked unresolved and matches nothing. Deleting a workspace removes its grants. See
  [Workspaces → Upgrading: existing grants](workspaces.md#upgrading-existing-grants). Enabling
  workspaces later does not copy `default`'s grants to other workspaces.
- **Pattern grants apply in the workspace they were made in**; existing patterns apply everywhere,
  as before ([Workspaces → Pattern grants](workspaces.md#pattern-regex-grants)).
- **Group grants on AI Gateway resources take effect** — they were ignored before. Review them.
- **The permission API honours workspace permissions** when the request names a workspace, instead
  of `DEFAULT_MLFLOW_PERMISSION`; an experiment is judged only in its own workspace.
- **MCP servers**: changes need someone holding `MANAGE` on a server, so existing servers stay
  admin-only for changes until granted; with workspaces enabled, reading and searching need
  permissions ([Permissions → MCP Server Registry](resource-permissions.md#mcp-server-registry)).
- **With more than one provider in the registry** — of any type, so the `default` provider beside a
  Kubernetes one counts:
  - a bearer token reaches only the account its `(provider, sub)` identity is bound to — a token
    whose username claim has drifted reaches the account bound to its `sub`, as a login does;
    accounts a non-default provider's bearer provisioning created before this release are refused
    unless that provider sets `bearer_adopts_unbound_accounts` (see its limits above; identities
    are listed and removed with `GET`/`DELETE /api/2.0/mlflow/users/{username}/identities`);
  - a provider other than `default` cannot create accounts in an email domain whose accounts
    belong to another provider: list shared domains in its `allowed_email_domains`;
  - bearer-provisioned users of a provider other than `default` get `<provider-id>:<group>`
    groups, as on login — grant to those names; bearer provisioning also applies login's admin
    gate and refuses a provider whose `provisioning` is not `jit`; such a provider no longer
    creates usernames with more than one `@`.
- **Downgrading** removes grants and patterns recorded for workspaces other than `default`, MCP
  server grants, and every service account's sign-in source.

## Upgrading to this release

These behaviour changes ship together in this release. Each is called out here because it
changes what a running deployment does on upgrade; the first one requires a configuration change
for deployments behind a reverse proxy.

- **Prompts are judged by prompt permissions (#479).** MLflow's prompt calls (reading, editing,
  tagging, aliasing, deleting and versioning a prompt, prompt search results, GraphQL) used model
  patterns. They now use **prompt patterns**, like the prompt grant APIs, and model patterns no
  longer reach prompts. Exact-name grants are unchanged and still apply to both. Users who reach
  prompts only through a model pattern lose that access on upgrade; users with a prompt pattern
  gain it. **Before upgrading,** add a prompt pattern for each model pattern meant to cover prompts
  (the Admin UI's prompt patterns, or `POST /api/2.0/mlflow/permissions/users/<user>/prompts-patterns`
  and the group equivalent). See [Permissions → Prompts](regex-and-roles.md#prompts).

- **Working on another experiment's traces needs permission on them.** Starting an issue detection or
  evaluation run needs EDIT, not READ, on the experiment of every trace it names, because the run
  writes its findings to those traces. Linking traces to a run needs READ on their experiments. On
  the [Job API](resource-permissions.md#job-api), the user who started a job no longer sees its result once
  they cannot read the experiment whose traces it worked on; they can still cancel it.

- **`TRUSTED_PROXIES` unset now trusts no proxy.** Previously an unset `TRUSTED_PROXIES` honoured
  `X-Forwarded-*` headers from every client. Now they are ignored unless the connecting client is
  inside one of the listed ranges. A deployment behind a reverse proxy that relied on the old
  default must set `TRUSTED_PROXIES` to the proxy's address or CIDR range; otherwise a deployment
  mounted under a prefix (`X-Forwarded-Prefix`) no longer routes under that prefix, redirect and
  callback URLs built from the request use the internal scheme and host (unless
  `OIDC_REDIRECT_URI` is set), and the SCIM failed-authentication limit and its audit events see
  the proxy's address as the client IP. See [Reverse proxies](configuration.md#reverse-proxies).
- **The SCIM client IP comes from the trusted proxy.** Behind a proxy listed in
  `TRUSTED_PROXIES`, the SCIM failed-authentication limit and its audit events are now keyed on
  the client address taken from `X-Forwarded-For` (right-most untrusted entry) or `X-Real-IP`,
  rather than on the proxy's address. The connection address (`request.client`) is unchanged.
- **Workspaces are resolved on the routed path.** With `MLFLOW_ENABLE_WORKSPACES=true`, the
  workspace of a request is resolved on the path the router dispatches — the request path with a
  trusted forwarded prefix removed — the same path authorization decides on.

- **Session tokens move off the cookie.** The refresh token, ID token, and IdP expiry that used
  to live in the signed session cookie now live encrypted on the server-side `auth_sessions` row
  (see [Sessions](configuration.md#sessions) and `SESSION_TOKEN_ENCRYPTION_KEY` above). A session opened before
  the upgrade carries none of this on its row; its cookie's `expires_at` is honoured as an upper
  bound on the IdP expiry until it passes, at which point the user logs in again as normal and a
  post-upgrade session is issued with tokens stored server-side. No session is forcibly ended by
  the upgrade itself.
- **`exp` is now required on bearer tokens.** Every provider, including the synthesised `default`
  one, now refuses a bearer token with no `exp` claim. If you rely on tokens without an expiry —
  most commonly legacy, non-bound Kubernetes service-account tokens — set
  `allow_tokens_without_expiry: true` on that provider's registry entry before upgrading, or those
  callers start getting `401`. See [Provider registry fields](configuration.md#provider-registry-fields) and
  [Kubernetes service accounts](kubernetes-auth.md#tokens-without-an-expiry).
- **Identity claims missing from the ID token are read from the UserInfo endpoint.** A browser
  login whose ID token lacks the username or display name now asks the provider's UserInfo
  endpoint for them, with the login's access token, so providers that release email or name only
  there can sign users in. The ID token's claims still take precedence, and the username an ID
  token already yields does not change. Authorization is unchanged for existing deployments: the
  groups and workspace claims still come from the ID token alone unless you set the new
  `OIDC_USERINFO_GROUPS` (registry: `userinfo_groups`). A login whose UserInfo response carries a
  different or no `sub` is refused, including one that previously succeeded without UserInfo
  (for example, with only the display name missing). Deployments whose ID tokens carry the
  username and display name make no extra request. See
  [Claims and the UserInfo endpoint](oidc.md#claims-and-the-userinfo-endpoint).
- **Public clients (`OIDC_PUBLIC_CLIENT`, `public_client`).** An OIDC client can now be
  registered without a client secret, as a public client authenticated by PKCE, when it is
  declared so explicitly. Nothing changes for an existing deployment: a client with a secret
  registers exactly as before, and a client without one is still not registered — the error
  logged for it now says to set the secret or declare the client public. See
  [Public clients](oidc.md#public-clients).
- **Outbound HTTPS trusts the operating system's certificate store.** A private or
  TLS-inspection (DLP/DPI) root CA installed system-wide is now trusted by every call to an
  identity provider, without extra configuration:
  - OIDC discovery, token and userinfo requests (via `httpx2`) verify against the operating
    system's store.
  - Bearer-token discovery and JWKS fetches, SAML metadata, and the bundled Entra group plugin
    verify against the operating system's store *in addition to* certifi's bundled list, or to
    `REQUESTS_CA_BUNDLE` when it is set, as before.
  - The Kubernetes provider's cluster CA is still trusted on its own, never combined with either.
  If your private root is only in `REQUESTS_CA_BUNDLE`, also install it system-wide (or set
  `SSL_CERT_FILE`) so the login flow trusts it too.
- **Bearer tokens are verified with `joserfc`.** Token validation moved from the deprecated
  `authlib.jose` module to `joserfc`, which is now a direct dependency. Accepted algorithms, the
  `iss`, `aud`, `exp`, `nbf` and `iat` checks, `kid` selection and the key refresh on a failed
  signature are unchanged. A few malformed tokens that were accepted before are now refused: one
  signed with a key whose JWKS entry names a different `alg` than the token's header, one whose
  registered header parameters have the wrong type or form (a non-string `kid` or `typ`, a
  `jku` that is not an http(s) URL, a non-boolean `b64`), and one whose signature segment
  carries base64 padding. Standards-conforming identity providers issue none of these.
- **Artifact paths that name no experiment are denied.** The artifact proxy used to authorize a
  path it could not map to an experiment with `DEFAULT_MLFLOW_PERMISSION`. On a deployment that sets
  it to `MANAGE` (the shipped default before v7.6.0), any authenticated user could download, upload to or
  delete the artifact root (`DELETE /api/2.0/mlflow-artifacts/artifacts/.` emptied every
  experiment's artifacts) and list every experiment id. Such paths now get `403` for every
  method. Listing the root still works, but it returns only the experiments the caller can read.
  This is a behaviour change only if you run `DEFAULT_MLFLOW_PERMISSION=MANAGE` (or any level
  above `NO_PERMISSIONS`). MLflow's own client and UI are unaffected when experiment artifact
  locations sit directly under the proxy root (`mlflow-artifacts:/<experiment_id>` or
  `mlflow-artifacts:/workspaces/<ws>/<experiment_id>`, MLflow's default layout). **If your
  artifact root or a workspace's `default_artifact_root` adds a prefix** (for example
  `--default-artifact-root mlflow-artifacts:/mlartifacts`, giving
  `mlflow-artifacts:/mlartifacts/<experiment_id>`), the plugin cannot tell which experiment such a
  path belongs to, and non-admin artifact uploads, downloads and listings through the proxy are
  now denied. Before, they were allowed for everyone, including other tenants. Keep experiment
  locations at the top of the proxy root to use the proxy as a non-admin. A tool that wrote to or
  deleted the artifact root as a non-admin must now run as an administrator. On a `NO_PERMISSIONS` deployment these requests
  were already denied, and nothing changes except that the root listing is now filtered rather
  than refused. The logged-model artifact routes and the run presigned-URL routes are also
  authorized now; before, they had no check. See [Artifact Access](resource-permissions.md#artifact-access).

  **Artifacts-only servers** (`mlflow server --artifacts-only`, or any artifact proxy whose
  tracking store has no experiment table or cannot be reached) are affected too. An artifact
  path is now authorized only after the plugin confirms, in the tracking store, that the
  experiment it names exists. A server that cannot answer that denies all non-admin proxy
  traffic, and logs the store error. Keep the tracking store reachable from the artifact
  server, or route non-admin artifact traffic through the tracking server.

- **Some requests also need a grant on the resource they reference.** Creating a model version
  needs READ on the run, logged model, experiment or registered model its `source`, `run_id`
  and `model_id` point at; logging a metric to a logged model (`LogMetric` / `LogBatch` with
  `model_id`) and minting a presigned upload URL for a logged model need EDIT on that logged
  model's experiment; creating or updating a gateway model definition needs USE on its secret;
  creating or updating a gateway endpoint, or attaching a model to one, needs USE on every model
  definition it routes to, and EDIT on the experiment named in `experiment_id`. Admins are
  unaffected. With `DEFAULT_MLFLOW_PERMISSION=MANAGE` most users already hold these grants. With
  the default `NO_PERMISSIONS` (which also applies to a deployment upgraded from before v7.6.0
  that never set the variable), grant them before upgrading. See
  [Resources a request references](resource-permissions.md#resources-a-request-references).
- **Model version sources are checked.** A model version whose `source` is a storage location
  (`s3://`, `gs://`, a local path, a URL other than the artifact proxy) must lie under the
  artifact root of the `run_id` or `model_id` the request names; with neither id, creating it
  is admin-only. A prompt version's source must be MLflow's placeholder (`dummy-source` or
  `prompt-template`, which MLflow's own clients send) unless it follows the same rules. A client
  that registers models from arbitrary storage locations, or creates prompt versions with
  another placeholder, must run as an administrator or send the source through a run or
  logged model. See [Creating a model version](resource-permissions.md#creating-a-model-version).
- **Routes without a validator are refused to non-admins.** A request to an MLflow route that
  has no authorization rule now gets `403` for a non-admin user instead of being served. Admins
  are unaffected. See [Routes without a validator](resource-permissions.md#routes-without-a-validator).
- **GenAI routes now need experiment grants.** Evaluation datasets, issues, label schemas,
  review queues, UI jobs, scorer online-scoring configuration, `issues/invoke` and
  `genai/evaluate/invoke` now check the permission of the
  experiment they belong to. A non-admin needs the grant listed in
  [Experiment-scoped GenAI routes](resource-permissions.md#experiment-scoped-genai-routes); with
  `DEFAULT_MLFLOW_PERMISSION=MANAGE` most users already hold it, and with the default
  `NO_PERMISSIONS` it has to be granted. Requests that name no
  experiment (an unscoped dataset or issue search, a dataset linked to no experiment, a job with
  no recorded experiment) are admin-only. Gateway budget reads (`gateway/budgets/get`, `list`,
  `windows`) and demo-data generation are admin-only.
- **Job API jobs belong to their creator.** On MLflow's FastAPI job API
  (`/ajax-api/3.0/jobs/…`), fetching or cancelling a job by id now requires being the user who
  submitted it, and `jobs/search` returns only the caller's own jobs. Previously any
  authenticated user could do both for every job. Jobs with no recorded creator (submitted
  before MLflow recorded one, or on an MLflow release that does not) are visible to admins only.
  Submitting a job (`POST /ajax-api/3.0/jobs/`) now requires the permissions its parameters
  call for: EDIT on every experiment the job acts on, directly or through a run or trace. A job
  function the plugin does not classify is admin-only. Previously any authenticated user could
  submit any allowed job with any parameters. MLflow's own UI starts these jobs through
  experiment-scoped routes, which are unchanged.
  Admins are unaffected. See [Job API](resource-permissions.md#job-api).
- **Creating a prompt optimization job checks the prompt and dataset.**
  `POST 3.0/mlflow/prompt-optimization/jobs` now needs EDIT on the source prompt, which the job
  registers a new version of, and READ on the experiments of the training dataset, in addition
  to EDIT on the experiment. A `source_prompt_uri` that is not a `prompts:/` URI, or a dataset
  that cannot be resolved, is refused. Admins are unaffected.
- **`ListScorers` is filtered per scorer.** Listing scorers without an `experiment_id`, which
  MLflow answers with the scorers of every active experiment, is now allowed for any
  authenticated user instead of being refused, and both forms of the request omit scorers the
  caller cannot read: a scorer needs READ on its experiment, and a `NO_PERMISSIONS` grant on the
  scorer itself hides it. Admins are unaffected.
- **Review queues and label schemas follow MLflow's own authorization rules.** Creating,
  updating or deleting a label schema needs MANAGE on the experiment (before: EDIT to create or
  update). Opening a review queue (`get`, `get-by-name`, `items/list`) needs, besides READ,
  MANAGE, being assigned to the queue, or EDIT and owning it. Updating a queue needs MANAGE, or
  EDIT and ownership (before: any EDIT user). Removing items needs MANAGE, or EDIT and ownership
  of a custom queue (before: any EDIT user). Submitting a review (`items/set-status`) needs EDIT
  and being assigned to the queue, for every non-admin including one with MANAGE. The queue
  list shows a READ-only user only the queues they are assigned to. A custom queue can no longer
  be created with, or renamed to, a registered username, by anyone including an administrator.
  One operation becomes available: the EDIT owner of a custom queue may now delete it (before:
  MANAGE only). See [Experiment-scoped GenAI routes](resource-permissions.md#experiment-scoped-genai-routes).
- **The `[saml]` extra is optional.** SAML support (see [SAML Authentication](saml-auth.md)) ships
  behind `pip install "mlflow-oidc-auth[saml]"`. A deployment that does not install it or
  configure a `saml` provider is unaffected — nothing here changes its behaviour.
- **Trash cleanup no longer hard-deletes a run whose artifacts could not be removed.**
  `POST /oidc/trash/cleanup` used to log a warning and hard-delete the run's metadata anyway when
  artifact deletion failed, orphaning the artifacts. It also could not resolve a run whose
  artifact URI used the proxied `mlflow-artifacts:` scheme, which always failed on a server (the
  process-global tracking URI there is the backend-store URI, not an HTTP endpoint) — that failure
  is now fixed by resolving such URIs against `--artifacts-destination`, the same way MLflow's own
  server does. When artifact deletion still fails for some other reason, the run's metadata is now
  kept and the failure is reported in the response's `failed_runs` list instead of being silently
  discarded. Before hard-deleting an experiment, cleanup now always confirms it owns no run at
  all (for any reason a run was kept, not only a failed artifact deletion — hard-deleting the
  experiment would otherwise cascade-delete that run's metadata through MLflow's own
  experiment/run relationship); an experiment that still owns a run is kept too and reported in
  `failed_experiments` instead. A deployment that automates cleanup and only checks the HTTP
  status code should also check those lists; runs and experiments that fail to clean up stay in
  the trash instead of disappearing with orphaned artifacts.
- **Cleanup with only `run_ids` no longer sweeps every other trashed experiment.** Calling
  `POST /oidc/trash/cleanup?run_ids=...` without `experiment_ids` used to also hard-delete every
  experiment in the deleted lifecycle stage (and, through it, every run of those experiments too)
  as a side effect, regardless of `older_than`. It now touches only the named runs. The next
  bullets cover the changes to calls that name `experiment_ids` or name neither. See
  [Trash Management](api-reference.md#trash-management).
- **Cleanup with only `experiment_ids` no longer deletes every other trashed run.** Calling
  `POST /oidc/trash/cleanup?experiment_ids=...` without `run_ids` — what the UI's "delete selected
  experiments" sends — used to also hard-delete every run in the deleted lifecycle stage, in any
  experiment, with its artifacts. It now deletes only the named experiments and their own runs;
  trashed runs elsewhere stay restorable (#484). On a tracking store that cannot hard-delete
  experiments, such a call now lists the named experiments in `failed_experiments`
  (`Store cannot permanently delete experiments`) instead of answering as if they were deleted.
- **Trash cleanup fails when it cannot look up its candidates.** When a lookup of trashed runs
  or experiments failed (including a later page of one), an "empty trash" call used to answer 200
  having deleted only part of the trash, and a call with `older_than` reported every run as "not
  older than". It now answers 500 (`Failed to retrieve deleted runs` or
  `Failed to retrieve deleted experiments`) and deletes nothing.
- **An empty `run_ids=` or `experiment_ids=` no longer empties the trash.** A parameter that is
  present but names nothing used to be read as absent, so `?run_ids=` emptied the whole trash.
  It now deletes nothing; only a call with neither parameter empties the trash. Repeated ids are
  handled once.
- **Trash cleanup's 500 body is `{"error": ...}`.** It was `{"detail": ...}`, unlike the
  endpoint's 400 and 404. A client that reads `detail` from a cleanup 500 should read `error`.
- **Listing deleted runs fails instead of showing part of the trash.** On a store without MLflow's
  deleted-runs lookup, `GET /oidc/trash/runs` used to show an empty or partial list when a page of
  the search failed. It now answers 500 `Failed to retrieve deleted runs`.
- **Trash cleanup failure reasons are fixed strings.** The `error` of each `failed_runs` /
  `failed_experiments` entry is now one of `Failed to delete artifacts`, `Failed to delete run`,
  `Run not found`, `Could not verify no runs remain`, `Failed to delete experiment`, or one of the
  existing lifecycle/age reasons, instead of the underlying exception text. The exception is still
  written to the server log. Automation that matched on exception text should match on these
  reasons instead.
- **Redis cache URL and some MLflow settings are no longer logged.** The cache factory no longer
  writes `CACHE_REDIS_URL` (which can carry a password) to the log, and
  `configure_mlflow_environment()` / `mlflow-oidc-server` now log only the name of each MLflow
  variable it sets, not its value. `mlflow-oidc-server --show-config` and `--dry-run` still print
  values, but mask the password of any `scheme://user:password@` URI in them.
