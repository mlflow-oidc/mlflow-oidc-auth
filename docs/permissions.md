# Permission System

The plugin enforces role-based access control (RBAC) on all MLflow resources. Every API request is checked against the permission system before reaching MLflow.

## Permission Levels

Five permission levels form a hierarchy:

| Level | Priority | can_read | can_use | can_update | can_delete | can_manage |
|-------|----------|----------|---------|------------|------------|------------|
| `READ` | 1 | Yes | - | - | - | - |
| `USE` | 2 | Yes | Yes | - | - | - |
| `EDIT` | 3 | Yes | Yes | Yes | - | - |
| `MANAGE` | 4 | Yes | Yes | Yes | Yes | Yes |
| `NO_PERMISSIONS` | 100 | - | - | - | - | - |

- **Higher priority wins** when multiple permissions exist (e.g., group A grants READ, group B grants MANAGE — the user gets MANAGE)
- **`NO_PERMISSIONS`** is an explicit denial, not the absence of a permission record. It actively blocks access regardless of other sources
- **Admin users** bypass all permission checks entirely

## Protected Resources

The permission system covers these MLflow resource types:

| Resource | Permission Scope | Notes |
|----------|-----------------|-------|
| Experiments | Per experiment ID | Includes runs within the experiment |
| Registered Models | Per model name | Includes model versions |
| Prompts | Per prompt name | Exact-name grants are shared with registered models; patterns are the prompt patterns. Every MLflow prompt call is judged this way. See [Prompts](#prompts) |
| Scorers | Per experiment + scorer name | Compound key. A scorer with no grant of its own inherits its experiment's permission (and so, in turn, the workspace permission or `DEFAULT_MLFLOW_PERMISSION`) |
| Prompt Optimization Jobs | Per job → experiment ID | Job-level operations resolve to the parent experiment's permissions. Creating a job needs EDIT on the experiment and on the prompt in `source_prompt_uri` (`prompts:/<name>/<version>` or `prompts:/<name>@<alias>`; the job registers a new version of it), and READ on every experiment linked to `config.dataset_id` when one is given |
| Evaluation datasets, issues, label schemas, review queues, UI jobs | Per linked experiment | See [Experiment-scoped GenAI routes](#experiment-scoped-genai-routes) |
| Job API jobs (`ajax-api/3.0/jobs/…`) | Per job creator | See [Job API](#job-api) |
| Gateway Endpoints | Per endpoint name | AI Gateway routes |
| Gateway Secrets | Per secret name | AI Gateway secrets |
| Gateway Model Definitions | Per model definition name | AI Gateway model configs |
| MCP Servers | Per server name (`<namespace>/<slug>`) | MLflow 3.15+ MCP server registry. User and group grants only (no regex). See [MCP Server Registry](#mcp-server-registry) |
| Skills | Per skill key (`<name>` or `@<organization>/<name>`) | MLflow 3.18+ skill registry. User and group grants only (no regex). See [Skill Registry](#skill-registry) |
| Workspaces | Per workspace name | Only when `MLFLOW_ENABLE_WORKSPACES=true`. See [Workspaces](workspaces) |

## Permission Sources

Permissions can come from four sources. Each source is checked in the order configured by `PERMISSION_SOURCE_ORDER`.

### Source Types

| Source | Key | Description |
|--------|-----|-------------|
| User permission | `user` | Direct permission assigned to a specific user for a specific resource |
| Group permission | `group` | Permission assigned to a group — inherited by all members. When a user belongs to multiple groups, the highest permission wins |
| Regex permission | `regex` | User-specific regex pattern that matches resource names. Patterns are evaluated by priority (lower number = checked first) |
| Group regex permission | `group-regex` | Group-level regex pattern — inherited by all members. Evaluated by priority like user regex |

### Resolution Order

```
PERMISSION_SOURCE_ORDER=user,group,regex,group-regex
```

The system checks each source in order and uses the **first permission found**:

1. Check `user` — is there a direct permission for this user + resource?
2. Check `group` — does any of the user's groups have a permission for this resource?
3. Check `regex` — does any of the user's regex patterns match this resource name?
4. Check `group-regex` — does any group regex pattern match?
5. **Fallback**:
   - If workspaces enabled → use workspace permission (see [Workspace Fallback](workspaces#workspace-permissions-as-resource-fallback))
   - If workspaces disabled → use `DEFAULT_MLFLOW_PERMISSION`

Within a single source type (e.g., `group`), if multiple entries match, the **highest permission level wins** (MANAGE > EDIT > USE > READ).

To see which source decided for a given user and resource, call the
[effective permission endpoint](api-reference#effective-permission).

### Which request source is authorized

A resource id can reach MLflow in the URL path, the query string, or the request body.
The plugin reads the id from the same place MLflow will: on a protobuf API route that is
the path parameter if there is one, otherwise the query string for a `GET` that has one
and the JSON body for every other request (the query string is ignored on `POST`,
`PATCH` and `DELETE`). `/ajax-api/2.0/mlflow/upload-artifact` uses the query string only.
It authorizes every `run_id` and `run_uuid` value there: MLflow 3.18 writes into `run_id`
(falling back to `run_uuid`), and earlier versions into `run_uuid`. `gateway-proxy` uses the
query string on `GET` and the body otherwise.

Every other value the request carries for that field — in any source, under either the
`snake_case` or the `camelCase` spelling — is authorized as well. If a request names two
different resources for one field, the caller needs the permission on both, or the
request is denied with `403`. A request that is missing the id where MLflow reads it is
refused (`400` or `403`); the id is never taken from a source MLflow ignores instead.
Ordinary clients send each id once, or the same id in two places, so they are not
affected.

## Regex Permissions

Regex permissions use Python regular expression syntax to match resource names by pattern rather than by individual resource ID.

### How They Work

1. Patterns are ordered by **priority** (lower number = checked first)
2. The matching pattern with the **best priority** determines the permission; if several match at
   that priority, see [Ties at Equal Priority](#ties-at-equal-priority)
3. Both user-level and group-level regex permissions are supported
4. With workspaces enabled, a pattern applies in the workspace it was made in, or in every
   workspace when made with none selected (see [Workspaces](workspaces#pattern-regex-grants))

### Ties at Equal Priority

Several patterns can match at the same priority, for example a broad `.*` pattern from one group and
a narrower `^team-.*` pattern from another. They are resolved by **permission rank**, the same rule
used when a user's groups hold different direct grants on one resource:

1. **Priority decides first.** Only matches at the best (lowest-number) priority count; a better
   priority wins even over a more capable permission.
2. **`NO_PERMISSIONS` wins the tie.** If any match at that priority is `NO_PERMISSIONS`, the result is
   `NO_PERMISSIONS`.
3. **Otherwise the most capable permission wins:** `MANAGE` > `EDIT` > `USE` > `READ`.

| Grants | Tie-break at equal priority |
|---|---|
| Resource patterns (experiments, registered models, prompts, scorers, AI Gateway resources), user and group | Permission rank, `NO_PERMISSIONS` first |
| Direct group grants on one resource | Permission rank, `NO_PERMISSIONS` first |
| Workspace patterns (user and group) | Most permissive of the best-priority matches. This ranks `NO_PERMISSIONS` highest too, so the outcome is the same |

Patterns are always read in `(priority, id)` order. The id never changes the outcome, but it does
decide which of several equally ranked patterns is reported in the debug log.

Before issue #459, a tie between resource patterns went to whichever pattern the database returned
first, so the result could vary. To make one pattern win regardless of rank, give it a lower priority
number.

### Prompts

MLflow stores a prompt as a registered model tagged `mlflow.prompt.is_prompt = "true"`, and its
versions as model versions, so every prompt call is a registered-model or model-version request.
The plugin decides it with the grants of the target's kind:

| | A registered model | A prompt |
|---|---|---|
| Exact-name grants (user, group) | shared | shared |
| Patterns (user, group) | model patterns | prompt patterns |

This applies to every registry call (get, update, rename, tags, aliases, delete, model versions,
`models:/` copy sources), to search results, to GraphQL, and to the prompt grant APIs. A prompt-pattern
`NO_PERMISSIONS` therefore denies a prompt even when a model pattern grants it, and a model pattern
alone gives nothing on a prompt. The kind is read from MLflow, at most once per name per request: a
search result row carries its own tags; on a create, the request's tags decide (as in MLflow). A
name MLflow does not know is treated as a registered model. If the kind cannot be read for any other
reason, the request is denied.

Before #479, MLflow's prompt calls were judged with model patterns, and prompt patterns only applied
to the group prompt grant APIs, the prompt lists and prompt optimization jobs.

### Pattern Examples

| Pattern | Matches |
|---------|---------|
| `.*` | Any resource name |
| `^prod-.*` | Names starting with "prod-" |
| `.*-test$` | Names ending with "-test" |
| `^(dev\|staging)-.*` | Names starting with "dev-" or "staging-" |
| `^team-alpha/.*` | Names under the "team-alpha/" namespace |

### Regex Resolution Example

```
User regex permissions for experiments:
  Priority 1: "^prod-.*"      → NO_PERMISSIONS
  Priority 2: "^dev-.*"       → MANAGE
  Priority 3: ".*"            → READ

For experiment "dev-ml-model":
  1. Check "^prod-.*"   → no match
  2. Check "^dev-.*"    → match → MANAGE
  Result: MANAGE permission
```

### Regex Safety (ReDoS Protection)

Regex patterns are validated on creation/update to prevent Regular Expression Denial of Service (ReDoS) attacks:

- **Maximum pattern length**: 1024 characters. Patterns exceeding this limit are rejected
- **Nested quantifier detection**: Patterns containing nested quantifiers (e.g., `(a+)+`, `(a*)*b`, `(a{2,}){3,}`) are rejected because they can cause catastrophic backtracking
- **Validation errors**: When a pattern is rejected, the server returns an HTTP 400 response with a descriptive error message (e.g., "Pattern exceeds maximum length of 1024 characters" or "Potentially unsafe regex pattern detected: nested quantifiers")

These limits are hardcoded and cannot be configured via environment variables.

## Roles

A role is a named set of patterns that you can give to several users and groups, so that 20 teams
needing the same five patterns take five grants instead of 100. Only administrators can see, define
and assign roles.

- **What it can grant:** patterns on experiments, registered models, prompts, scorers and AI Gateway
  resources, with the same levels as any pattern and, for experiments, a
  [trace limit](#limiting-access-to-traces). MCP servers and skills have no patterns, and access to
  workspaces is given by [workspace rules](workspaces), so a role cannot hold either.
- **Where it applies:** in one workspace, or in every workspace. This is chosen when the role is
  created and cannot be changed later. Deleting a workspace deletes its roles.
- **How it is resolved:** a role adds no permission source. Given to a user, its patterns count as that user's
  own (`regex`); given to a group, as the group's (`group-regex`). They compete with the other patterns there by
  [priority, then rank](#ties-at-equal-priority), so a direct user or group grant still comes first under the
  default order.
- **Changes apply to every holder at once.** Deleting a role, or taking it away, also ends what it
  denied or limited. A matching pattern is used instead of the workspace permission or the default, so people may
  gain access when a `NO_PERMISSIONS` pattern goes, a trace limit, or a pattern with a level below theirs.

The API is `/api/3.0/mlflow/permissions/roles`. Every change is in the audit log as `role.create`,
`role.update`, `role.delete`, `role.grant.create`, `role.grant.update`, `role.grant.delete`,
`role.assign` or `role.unassign`. A role deleted with its workspace is logged as `role.delete` too.

[Check access](admin-ui#check-access) names the role that decided a permission to administrators only.

> **Upgrading:** finish the upgrade on every replica before you create the first role. A replica on an older
> version does not know roles and ignores them, `NO_PERMISSIONS` patterns included. **Downgrading** deletes all
> roles; the log names those that could have limited someone.

## Auto-Grant on Resource Creation

When a user creates a resource, the plugin automatically grants them `MANAGE` permission on it. This applies to:

- `CreateExperiment` → MANAGE on the new experiment
- `CreateRegisteredModel` → MANAGE on the new model
- `RegisterScorer` → MANAGE on the new scorer (its first version only; registering a new version of an existing scorer grants nothing, and a grant the creator already held on the name keeps its level)
- `CreateGatewayEndpoint` → MANAGE on the new endpoint
- `CreateGatewaySecret` → MANAGE on the new secret
- `CreateGatewayModelDefinition` → MANAGE on the new model definition
- `POST /api/3.0/mlflow/mcp-servers` (and a version created on a server that did not exist yet) → MANAGE on the new MCP server, once MLflow returned success
- `POST /api/3.0/mlflow/skills`, and a version or bulk registration that creates a skill → MANAGE on the new skill, once MLflow returned success
- `CreateWorkspace` → MANAGE workspace permission (when workspaces enabled)

## Search Result Filtering

For non-admin users, search and list results are filtered to only include resources the user can read:

- `SearchExperiments` — removes experiments the user cannot read
- `SearchRegisteredModels` — removes models the user cannot read
- `SearchModelVersions` — removes model versions whose parent model is unreadable
- `SearchLoggedModels` — removes logged models whose parent experiment is unreadable
- `ListGatewayEndpoints` — removes unreadable gateway endpoints
- `GET gateway-proxy` (the deployments server's endpoint listing) — removes endpoints the caller cannot `USE`
- `ListGatewaySecretInfos` — removes unreadable gateway secrets
- `ListGatewayModelDefinitions` — removes unreadable model definitions
- `ListWorkspaces` — removes workspaces the user has no READ permission for
- `GET /api/3.0/mlflow/mcp-servers` and `GET /api/3.0/mlflow/mcp-servers/endpoints` — remove MCP servers (and their access endpoints) the user cannot read; see [MCP Server Registry](#mcp-server-registry)
- `GET /api/3.0/mlflow/skills` — returns only skills the user can read. MLflow is handed that scope before it paginates, so pages and page tokens are exact; see [Skill Registry](#skill-registry)
- `SearchEvaluationDatasets` — removes datasets linked to any experiment the user cannot read
- Artifact-root listing (`GET /mlflow-artifacts/artifacts` with no `path`) — keeps only experiments the user can read; see [Artifact Access](#artifact-access)

The filtering preserves MLflow's pagination contract — the system continues fetching additional pages until the requested `max_results` is satisfied or no more results exist. The MCP server searches are the exception: a filtered page can hold fewer than `max_results` servers (follow `next_page_token`), which is why searching a workspace's registry needs `READ` on that workspace.

## Artifact Access

Artifacts inherit their experiment's permissions. On the artifact proxy
(`/{api,ajax-api}/2.0/mlflow-artifacts/{artifacts,mpu,presigned}/…`) the experiment is the
first segment of the artifact path (`<experiment_id>/<run_id>/artifacts/…`, or
`workspaces/<ws>/<experiment_id>/…`), normalised exactly as MLflow normalises it before
serving: repeated percent-decoding, a `file:` scheme, `./` and repeated slashes are all
resolved first. Reads need READ, uploads and multipart uploads need EDIT, deletes need
MANAGE.

**A path that names no experiment is denied** with `403` for every method, whatever
`DEFAULT_MLFLOW_PERMISSION` is. That covers the artifact root (`.`, `%2e`, `./.`, `.//`, an
empty path), a workspace root (`workspaces/<ws>`) and any path whose first segment is not an
experiment id (`models/…`, `workspaces`, …). An experiment id is ASCII decimal digits in
canonical form, so `012` is not experiment `12`. It must name an experiment that exists in the
tracking store, and a failed store lookup denies. A soft-deleted experiment
still exists, so its owner keeps access. A directory with no experiment behind it (for
example what is left after an experiment is garbage-collected) is denied. Only an
administrator can download, upload to or delete the root or such leftovers, since the root
holds every tenant's artifacts.

This assumes MLflow's default layout, where experiment locations sit directly under the
proxy root. If the artifact root or a workspace's `default_artifact_root` adds a prefix
(`mlflow-artifacts:/mlartifacts/<experiment_id>`), the first segment is not an experiment id,
so non-admin requests to those paths are denied.

**Listing the root is filtered, not denied.** `GET /mlflow-artifacts/artifacts` with no
`path`, an empty `path`, or a root-shaped `path` (including `workspaces/<ws>`) is allowed.
MLflow lists only the first `path` value, and so does this check. Every other `path` value
must name an experiment the caller can read, and a root-shaped value that is not first is
denied. The response keeps only entries that name an existing, active experiment the caller
can read. Soft-deleted experiments and directories with no experiment behind them are left
out. With
workspaces enabled, the experiment must also belong to the listed workspace (the one the
path names, otherwise the request's workspace), and the caller needs READ on that workspace.
A `HEAD` on the list route is filtered the same way. Listing a path inside an experiment
still needs READ on that experiment and is not filtered.

Artifact routes outside the proxy:

| Route | Requires |
|-------|----------|
| `GET /get-artifact`, `/{api,ajax-api}/2.0/mlflow/artifacts/list` | READ on the run's experiment |
| `POST /ajax-api/2.0/mlflow/upload-artifact` | EDIT on every run the query string names under `run_id` or `run_uuid` |
| `GET /ajax-api/2.0/mlflow/logged-models/<model_id>/artifacts/files` | READ on the logged model's experiment |
| `GET /{api,ajax-api}/2.0/mlflow/logged-models/<model_id>/artifacts/directories` | READ on the logged model's experiment |
| `POST /{api,ajax-api}/2.0/mlflow/artifacts/presigned-upload-url` | EDIT on the experiment of the run (`run_id`) or logged model (`model_id`); a request naming neither is refused |
| `POST /{api,ajax-api}/2.0/mlflow/artifacts/presigned-download-url` | READ on the run's experiment |

Every run or model id the request carries is authorized, in any source (see
[Which request source is authorized](#which-request-source-is-authorized)).

## Resources a request references

Some requests act on one resource but draw on another. The caller then needs a grant on both,
as in MLflow's own auth plugin. Admins are not checked. A referenced resource that does not
exist, or an id that is present but empty, is refused with `403`.

| Request | Target check | Also required |
|---|---|---|
| `model-versions/create` | EDIT on the registered model (`name`) | See [Creating a model version](#creating-a-model-version) |
| `logged-models` (create) | EDIT on the experiment | EDIT on the experiment of the source run in `source_run_id`, if given (an empty value names none) |
| `POST /v1/traces` | EDIT on the experiment in `X-Mlflow-Experiment-Id` | EDIT on the experiment of the run in `X-Mlflow-Run-Id`, if given, and of every trace in the export that already exists |
| `traces/link-to-run` | EDIT on the run's experiment | READ on the experiment of every trace in `trace_ids`; one that does not exist is ignored, as MLflow does, and more than 100 are refused |
| `runs/log-metric` | EDIT on the run's experiment | EDIT on the experiment of the logged model in `model_id` |
| `runs/log-batch` | EDIT on the run's experiment | EDIT on the experiment of every logged model in `metrics[].model_id` |
| `artifacts/presigned-upload-url` | — | EDIT on the experiment of the run (`run_id`) or logged model (`model_id`) |
| `gateway/model-definitions/create` | — (open to authenticated users) | USE on the secret in `secret_id` |
| `gateway/model-definitions/update` | EDIT on the model definition | USE on the secret in `secret_id`, if given |
| `gateway/endpoints/create` | — (open to authenticated users) | USE on every model definition in `model_configs[].model_definition_id`; EDIT on the experiment in `experiment_id` (where usage traces are logged), if given |
| `gateway/endpoints/update` | EDIT on the endpoint | USE on every model definition in `model_configs[].model_definition_id`; EDIT on the experiment in `experiment_id`, if given |
| `gateway/endpoints/models/attach` | EDIT on the endpoint | USE on the model definition in `model_config.model_definition_id` |

Every value is read under both spellings (`model_id` / `modelId`) and from every request
source, as described in [Which request source is authorized](#which-request-source-is-authorized).

### Creating a model version

Reading a model version's artifacts (`model-versions/get-artifact`, the download URI) needs
only READ on its registered model. So creating a version needs a grant on everything the
version points at, not only EDIT on the registered model it is created in. For each `source`
value:

| `source` | Also required |
|---|---|
| `models:/<name>/<version>`, `@<alias>`, `/<stage>`, `/latest` (a copy, as `copy_model_version` makes) | READ on registered model `<name>`. `run_id` is not checked. A `model_id` equal to the source version's own `model_id` needs READ on that logged model's experiment; any other `model_id` needs EDIT on its logged model's experiment, because MLflow tags that logged model with the new version. |
| `models:/<model_id>` | READ on the logged model's experiment |
| `runs:/<run_id>/…` | READ on the run's experiment |
| `mlflow-artifacts:/…`, or `http(s)://…/api/2.0/mlflow-artifacts/artifacts/…` | READ on the experiment the artifact path names (`<experiment_id>/…` or `workspaces/<ws>/<experiment_id>/…`). A path naming no existing experiment is refused. |
| `dummy-source` or `prompt-template` on a prompt version (MLflow's placeholder sources) | nothing more |
| anything else (`s3://`, `gs://`, `abfss://`, a local path, another URL) | the location must be the artifact root, or lie beneath it, of a run (`run_id`) or logged model (`model_id`) the request names. With neither id, the request is admin-only. |

Outside the copy case, READ on the experiment of every `run_id` and `model_id` is required as
well. A source with a `..` segment (after decoding) or one that cannot be parsed is refused.
MLflow's own clients satisfy these rules: `mlflow.register_model("runs:/…")`,
`log_model(registered_model_name=…)`, `register_model("models:/<model_id>")` and
`copy_model_version` all send a source under the run or logged model they also name, or a
`runs:/`, `models:/` URI.

## HEAD Requests and Route Coverage

A `HEAD` request is authorized exactly like the `GET` it mirrors. werkzeug serves `HEAD` through the `GET` view and keeps the `Content-Length` header, so it gets the same validator and the same search filtering as its `GET` twin. A caller who cannot read a resource cannot use `HEAD` to learn whether it exists or how large it is. Coverage of MLflow's API is checked by a test, `mlflow_oidc_auth/tests/hooks/test_validator_coverage_sweep.py`. It walks every route and method in MLflow's Flask routing table, with `HEAD` folded onto `GET`, and every protobuf message MLflow registers. The test fails on any route, or any mutating message (`Log*`, `Set*`, `Delete*`, `Create*`, …), that does not fall into one of these groups: mapped to a validator, filtered after the request, admin-only, on the documented list of open routes, or on a list of routes still awaiting a validator. That last list can only shrink, and follow-up changes are emptying it. A route MLflow adds later therefore fails the test until it is classified. MLflow's own registry webhook API is admin-only. Its deliveries are not scoped to a tenant, so it is gated the same way as the plugin's own webhook API.

### Routes without a validator

A route that MLflow serves but that has no validator is refused to non-admin users with
`403`. It is not served unchecked. The exceptions are a short list of routes that carry no
tenant data and are open to any authenticated user: the web UI shell and its static assets,
`/version`, `server-info`, `ui-telemetry`, `/graphql` (authorized per field) and the routes
MLflow answers with `501`. Search and list routes whose results are filtered for the caller
are also exempt. The list is `LEGITIMATELY_OPEN` in `mlflow_oidc_auth/hooks/route_policy.py`,
and the coverage sweep reads the same list. Admins are not affected. Adding a validator for a
new MLflow route restores access for non-admins who hold the grant it requires.

The same holds for MLflow's FastAPI routes (gateway, OTel ingestion, jobs, assistant, MCP
server and skill registries), which never pass through the Flask hook. A route in one of those
routers that falls outside the paths the plugin's validators cover is refused to non-admin users
with `403` (`401` when anonymous, even on an otherwise unprotected path), as is any other
sub-application mounted beside MLflow's Flask app. Every websocket handshake is refused, because
the plugin's authentication and permission layers cannot see websockets (neither MLflow nor the
plugin serves one today). The plugin's own routes authorize in
their dependencies and are not affected, nor are FastAPI's API docs when `ENABLE_API_DOCS` is
set. The server logs a warning naming every refused route at startup, and again the first time
each one is refused. If the plugin ever cannot read the application's routes (a FastAPI layout it
does not understand), it logs an error and falls back to a degraded rule until it can: requests
served by the plugin's own routes, by MLflow's Flask app (which authorizes them itself) or by the
API docs keep working, and every other non-admin request is refused. Only when the route serving a
request cannot be determined at all does an unprotected path (login, callbacks, health probes and
anything else under those prefixes) behave as it did before this check existed. Coverage is by path
family: a route under `/ajax-api/3.0/mlflow/assistant` needs only a signed-in user here, except
that:

- changing the assistant's settings (`PUT …/assistant/config`) and installing a skill
  (`POST …/assistant/skills/install`) are admin-only, because both apply to the whole server, as
  is any change other than sending a message or acting on a session;
- reads stay open, except that naming a `base_url` when listing a provider's models is admin-only,
  as part of setting a provider up, and
  `GET …/assistant/config` shows a non-admin only the projects of experiments they can read,
  without their paths on the server. The assistant's list of gateway models holds only the
  endpoints they may USE;
- `POST …/assistant/message` needs READ on the experiment in `experiment_id`, if given: the
  assistant's file and shell tools work in the project directory configured for it. READ is enough
  even though those tools can change files there, so configure a project directory only for an
  experiment whose readers you trust with it.

The permission is checked when a message names the experiment. A conversation started before READ
was taken away keeps working in that project directory until its session expires.

A conversation can only be continued by the user who started it on an MLflow that records its owner:
3.19 does, 3.16 does not. There, whoever knows the random session id can use the session.

MLflow itself refuses its assistant's routes to callers that are not on localhost unless
`MLFLOW_ENABLE_REMOTE_ASSISTANT` is set and the selected provider allows remote use.

## Limiting access to traces

Traces often hold prompts, answers and user data. An experiment grant can give people the experiment
without its traces. Each of the four kinds of experiment grant (user, group, user pattern, group
pattern) carries a **Traces** setting, `traces_permission` in the API:

| Value | In the admin UI | What the grant allows on traces |
|---|---|---|
| `INHERIT` (default) | Follows experiment | The same as on the experiment |
| `READ` | Read only | At most `READ`, even with `EDIT` on the experiment |
| `NO_PERMISSIONS` | No access | Nothing: they can neither open nor log traces |

- **It only narrows.** Nobody gets the traces of an experiment they cannot read.
- **`MANAGE` cannot be limited**, because a manager could remove the limit. The API refuses a limit on
  a `MANAGE` grant. Administrators are never limited either. Where one of a
  user's groups gives `MANAGE`, a limit in another group does not apply.
- **An update that leaves the setting out keeps it**, so a client that does not know it cannot reopen
  traces. A limit kept this way on a grant raised to `MANAGE` has no effect until it is lowered again.
- **The limit comes from the [source](#permission-sources) that decides the experiment.** If several
  groups or equal-priority patterns decide together, the trace level follows the same rule as the
  permission: `NO_PERMISSIONS` wins, otherwise the most capable. With `EDIT` limited to `READ` through
  one group and unlimited `EDIT` through another, a user can edit traces.
- **To limit someone whose access comes from the workspace**, give their group a pattern grant on `.*`
  in that workspace. It replaces the workspace permission on those experiments, so give it the
  experiment level they should keep.

> **What it does not hide.** Text copied out of traces follows the experiment: evaluation result files
> saved with a run, evaluation dataset records, and issues found in traces. A model version made from
> trace files before the limit was set stays readable too.

> **Finish an upgrade before setting the first limit.** A server still on an older version ignores
> limits. Downgrading the database below the release that added them turns every limited grant into
> `NO_PERMISSIONS` on the whole experiment, rather than reopening its traces. `MANAGE` grants stay as
> they are.

## Experiment-scoped GenAI routes

These MLflow routes have no permission record of their own. They take their permission from
the experiment the resource belongs to, under both the `/api` and the `/ajax-api` prefix. As
everywhere else, a request that names more than one resource needs the permission on every
one, and a resource that cannot be resolved is refused, never granted by
`DEFAULT_MLFLOW_PERMISSION`.

The plugin also sets `g.mlflow_authenticated_user` to the caller before MLflow handles a
request, so MLflow records the caller, not a client-supplied name, as a review queue's owner
and as the reviewer of an item.

| Route family | Operation | Permission required |
|---|---|---|
| Evaluation datasets (`3.0/mlflow/datasets/…`) | get, records `GET`, `experiment-ids` | READ on every linked experiment |
| | tags `PATCH` / `DELETE`, records `POST` / `DELETE` | EDIT on every linked experiment |
| | `DELETE datasets/<id>` | MANAGE on every linked experiment |
| | `create` | EDIT on every experiment in `experiment_ids` (at least one) |
| | `search` | READ on every experiment in `experiment_ids` (at least one); results filtered as above |
| | `add-experiments`, `remove-experiments` | EDIT on every linked experiment and on every experiment named |
| | a dataset linked to no experiment | admin only |
| Issues (`3.0/mlflow/issues…`) | `GET issues/<id>`, `issues/search` | READ on the experiment (search must name one) |
| | `POST issues`, `PATCH issues/<id>` | EDIT on the experiment, plus READ on `source_run_id` if given; `created_by`, if given, must be the caller |
| `issues/invoke` (removed in MLflow 3.19), `genai/evaluate/invoke` | start an issue-detection or evaluation job | EDIT on the experiment and on the experiment of every trace in `trace_ids`, because the job writes its findings to those traces; for `issues/invoke`, USE on a named gateway secret (`secret_id`) or endpoint (`endpoint_name`) |
| `experiments/set-experiment-tag`, `delete-experiment-tag`, `create` with a tag MLflow records about a schedule | `mlflow.issueDetection.scheduleOwner` (the user a scheduled run acts as) and, on MLflow 3.19+, `…scheduleState` | admin only |
| `issues/detect` (MLflow 3.19+) | start an issue detection run | EDIT on `experiment_id` and on the experiment of every trace in `trace_ids`; USE on the gateway endpoint when `model` is `gateway:/<endpoint>`, and on the gateway secret in `secret_id`, which must carry the provider's credentials itself, as for `issues/invoke` |
| `issues/detection-runs/<run_id>`, `…/cancel` (MLflow 3.19+) | read a detection run, or cancel it and its job | READ on the run's experiment to read, EDIT to cancel |
| `scorers/update-tags` (MLflow 3.19+) | set or delete a registered scorer's tags | EDIT on the scorer (its own grant, else its experiment's) |
| `issues/schedule/state` (MLflow 3.18+) | recompute an experiment's issue-detection schedule state and write it back | EDIT on `experiment_id`; naming none is admin only |
| `experiments/set-experiment-tag`, `experiments/create` with the `mlflow.issueDetection.schedule` tag (MLflow 3.18+) | save a recurring issue-detection schedule, which MLflow's scheduler runs on the model it names | as for any experiment tag or creation, plus USE on the gateway endpoint (`model.endpointName`, or `model.provider` `gateway`) or stored secret (`model.secretId`) the schedule names, as for `issues/invoke`; a value that is not a JSON object is refused |
| Label schemas (`3.0/mlflow/label-schemas/…`) | `get`, `get-by-name`, `list` | READ on the experiment |
| | `create`, `update`, `delete` | MANAGE on the experiment |
| | a schema with no experiment | readable by any authenticated user; writable by admins only |
| Review queues (`3.0/mlflow/review-queues/…`) | `create` | EDIT on the experiment; the caller becomes the queue's owner. A custom queue's name may not be a registered username (see below); a user queue's name must be an existing, active, non-service account |
| | `get`, `get-by-name`, `items/list` | READ on the experiment, and one of: MANAGE on the experiment, being an assigned user of the queue, or EDIT and owning the queue |
| | `list` | READ on the experiment; a caller without EDIT sees only the queues they are assigned to |
| | `update` | MANAGE on the experiment, or EDIT and owning the queue. A custom queue may not be renamed to a registered username |
| | `update` with `new_owner` | MANAGE on the experiment |
| | `delete`, `items/remove` | MANAGE on the experiment, or EDIT and owning the queue if it is a custom queue (a user queue needs MANAGE) |
| | `items/add` | EDIT on the experiment |
| | `get-or-create-user` | EDIT on the experiment; `user` must be an existing, active, non-service account (it may be a teammate) |
| | `items/set-status` | EDIT on the experiment and being an assigned user of the queue (MANAGE alone is not enough); `completed_by` must be the caller, and is required for `COMPLETE` / `DECLINED` |
| UI jobs (`ajax-api/3.0/mlflow/jobs/<id>`, `jobs/cancel/<id>`) | read / cancel | READ / EDIT on the experiment recorded in the job, or else on the experiment of the run it records; admin only if neither resolves |
| Run a scorer (`3.0/mlflow/scorer/invoke`) | `POST` | READ on the experiment and on the experiment of every trace in `trace_ids`; EDIT on both with `log_assessments` |
| Scorer online scoring (`3.0/mlflow/scorers/online-config(s)`) | `PUT online-config` | EDIT on the experiment and on the scorer (`name`) |
| | `GET online-configs` | READ on the experiment and on the scorer of every configuration returned for `scorer_ids` |
| Scorer list (`3.0/mlflow/scorers/list`) | with `experiment_id` | READ on the experiment; the result then omits every scorer the caller holds `NO_PERMISSIONS` on |
| | without `experiment_id` (all active experiments) | any authenticated user; each scorer is listed only with READ on its experiment and READ on the scorer (its own grant, or its experiment's when it has none). A scorer whose permission cannot be resolved is omitted |
| Gateway budgets (`3.0/mlflow/gateway/budgets/get`, `list`, `windows`) | read | admin only (writes already were) |
| Demo data (`ajax-api/3.0/mlflow/demo/generate`, `demo/delete`) | `POST` | admin only |

Review queues and label schemas follow the rules of MLflow's own auth plugin. A queue's owner
is its `created_by` and its assigned users are its `users`, both as MLflow stores them, and
both are compared case-insensitively. A queue with no owner recorded is owned by nobody. Owning
a queue adds to EDIT; it never stands in for it.

A custom review queue may not use a registered username (a user or service account, compared
case-insensitively) as its name, on create or on rename, because user queues are named after
their user. This applies to administrators too. A request that breaks the rule gets `400`; a
non-admin without the permission for the operation gets `403` first.

## AI Gateway invocations

MLflow serves these routes from FastAPI, not Flask. Each requires `USE` on the gateway endpoint it
calls; administrators are not checked.

| Route | Endpoint taken from |
|---|---|
| `POST /gateway/{endpoint}/mlflow/invocations` | the path |
| `POST /gateway/mlflow/v1/chat/completions`, `/gateway/openai/v1/chat/completions`, `/gateway/openai/v1/embeddings`, `/gateway/openai/v1/responses`, `/gateway/anthropic/v1/messages`, `/gateway/typesafe/v1/systemone` (MLflow 3.17+) | `model` in the request body |
| `POST /gateway/gemini/v1beta/models/{endpoint}:generateContent`, `:streamGenerateContent` | the path |
| `POST /gateway/proxy/{endpoint}/{provider-path}` | the path — the body is forwarded to the provider unread |

`GET /gateway/mlflow/v1/models` (MLflow 3.17+), OpenAI-compatible model discovery, names no
endpoint: any authenticated user may call it, and the list is narrowed to the endpoints the caller
may `USE` — each model's `id` is the endpoint name the routes above take in `model`. With
workspaces enabled, an endpoint with no grant of its own counts through the caller's permission on
the request's workspace. A model whose permission lookup fails is left out; a response that cannot
be filtered is an error, never the full list. Administrators see every endpoint.

Any other gateway route is refused to non-administrators.

### The deployments proxy

`gateway-proxy` (the MLflow deployments server proxy) forwards a `POST` to the endpoint named in
`gateway_path` and needs `EDIT` on it. A `GET` can only be the endpoint listing, which names no
endpoint. It needs `USE` on at least one endpoint. The permission counted is the effective one, as
on a named endpoint: user, group and pattern grants, the workspace permission and the default
permission. The candidates are the endpoint names the caller or one of the caller's groups holds a
grant on (the deployments server's endpoints are not in the tracking store), then the tracking
store's endpoints. The listing that comes back is narrowed to the endpoints the caller may `USE`;
administrators see all of it. If the deployments server answers anything but a listing, MLflow
fails the request with a 500 that quotes the server's reply; for non-administrators that message
is replaced with `Deployments proxy request failed`.

When `MLFLOW_DEPLOYMENTS_TARGET` is not set, MLflow answers every `gateway-proxy` request itself
with an empty endpoint list and proxies nothing. A `GET` is then allowed to any authenticated user,
so the MLflow runs page, which requests the listing, shows no permission error. A `POST` is still
checked.

## AI Gateway credentials

MLflow's AI gateway copies the caller's request headers onto the request it sends to an endpoint's
provider on its passthrough routes (`/gateway/openai/v1/…`, `/gateway/anthropic/v1/messages`,
`/gateway/gemini/…`) and on the raw proxy (`/gateway/proxy/…`). So that this plugin's credentials
never reach a provider, every `/gateway/` request loses them once it is authorized — for
administrators too:

| Route | Session cookie | `Authorization` |
|---|---|---|
| `/gateway/{endpoint}/mlflow/invocations`, `/gateway/mlflow/v1/chat/completions` | removed | kept — these routes never forward headers, and a sanitize guardrail needs it |
| every other `/gateway/` route | removed | removed |

MLflow authenticates to providers with the secret stored on the endpoint, so nothing is lost for
ordinary use. One limitation: a **sanitize** guardrail makes MLflow call back into its own
invocations route with the caller's `Authorization`; on a passthrough or proxy route that header is
gone, so such a guardrail rejects the request. Use the invocations or MLflow chat route for
endpoints with sanitize guardrails. A client that sends its own provider key in `Authorization`
(some CLI tools do) cannot use that key through this plugin, which reads `Authorization` as its own
credential.

### Guardrails with a gateway judge

A guardrail whose judge uses a `gateway:/<endpoint>` model makes MLflow call its own gateway from
inside the server. Up to and including MLflow 3.19.0 that call carries no caller credentials, so every
request to the guarded endpoint fails. The fix,
[mlflow/mlflow#29595](https://github.com/mlflow/mlflow/pull/29595), was merged after 3.19.0; check the
MLflow release notes for the first version that has it. On older versions, use a judge that calls its provider directly, such as `openai:/<model>`.

With the fix, the judge runs as the caller of the guarded endpoint:

- The caller needs `USE` on the judge endpoint as well as the guarded one.
- Callers using Basic auth or a Bearer token on the two routes that keep `Authorization` (see the
  table above) work. Browser sessions, and every caller on the other `/gateway/` routes, still fail,
  because this plugin removes the credentials the judge would need
  ([#499](https://github.com/mlflow-oidc/mlflow-oidc-auth/issues/499)).
- Run the server on uvloop. On Python's standard asyncio loop, a burst of guarded requests can hang
  the worker's gateway requests, unguarded ones included
  ([mlflow/mlflow#29611](https://github.com/mlflow/mlflow/issues/29611)). See
  [installation](installation#with-ai-gateway-guardrails).

## Job API

MLflow's FastAPI job API (`/ajax-api/3.0/jobs/…`) records the user who submitted a job as its
creator. Jobs on this API carry no experiment, so the creator is the boundary, as in MLflow's own
auth plugin. Admins are not restricted.

| Route | Permission required |
|---|---|
| `POST jobs/` (submit) | depends on the job function in `job_name`, see below; the caller is recorded as the creator |
| `GET jobs/<job_id>` | the caller is the job's creator and can still read the experiment whose traces it worked on; a job that does not exist or has no recorded creator is refused |
| `PATCH jobs/cancel/<job_id>` | the caller is the job's creator |
| `POST jobs/search` | any authenticated user; the results contain only the jobs the caller created and can still read, as above |

A submission is authorized against the resources its `params` name. Every experiment the job
acts on needs EDIT, whether named directly or through a run or trace in the params. A trace,
run or dataset that cannot be resolved is refused.

| `job_name` | Permission required |
|---|---|
| `invoke_scorer` | EDIT on `experiment_id` and on the experiment of every trace in `trace_ids`; `username`, if given, must be the caller |
| `run_online_trace_scorer`, `run_online_session_scorer` | EDIT on `experiment_id` and on every scorer named in `online_scorers` |
| `invoke_issue_detection` | EDIT on `experiment_id`, on the experiment of `run_id` and of every trace in `trace_ids`; USE on the endpoint when `model` is a gateway model (`gateway:/<endpoint>`; leading slashes in the name are ignored, as MLflow ignores them); a malformed `model` is refused. `instructions` (MLflow 3.18+) is free text and names no resource. MLflow 3.19 adds `filter_string`, which selects among the experiment's own traces and may replace `trace_ids`, and `username`, which must be absent or the caller |
| `scheduled_issue_detection` (MLflow 3.18+) | admin only: MLflow's scheduler submits it from an experiment's stored detection schedule |
| `invoke_genai_evaluate` | EDIT on the experiment of `run_id`, of every trace in `trace_ids`, and on `experiment_id` if given; `username`, if given, must be the caller |
| `optimize_prompts` | EDIT on `experiment_id` and on the experiment of `run_id`; EDIT on the prompt in `prompt_uri` (`prompts:/<name>/<version>` or `prompts:/<name>@<alias>`), which the job registers a new version of; READ on every experiment linked to `dataset_id`, if given |
| any other job function | admin only |

A parameter the job function does not declare, or a value of the wrong type, is refused.

**Recurring issue detection (MLflow 3.18+).** A schedule saved in the `mlflow.issueDetection.schedule`
experiment tag is checked when it is written: USE on the endpoint or secret it names. Rewriting a
schedule (to pause it or change its cadence) needs USE on its model again; anyone with EDIT can
delete it.

MLflow's scheduler then runs the schedule on the server with no user identity. So the plugin records
who wrote each schedule, and the *schedule guard* re-checks every running schedule against that
writer, as if they were writing it again now. It pauses the schedule (MLflow's own `paused` flag,
so its settings are kept) when:

- no writer was recorded for it, which includes every schedule saved before this check existed;
- its model is not the one its recorded writer saved;
- the writer was deleted or deactivated;
- the writer can no longer edit the experiment, or use the endpoint or secret it names;
- it names a provider secret that does not itself carry that provider's credentials;
- it runs on the server's own credentials, the writer is not an administrator, and
  `ISSUE_DETECTION_SERVER_CREDENTIALS_ADMIN_ONLY` is on.

An administrator's schedule is kept running unless the administrator was deleted or deactivated.
The guard runs in each server process every `ISSUE_DETECTION_SCHEDULE_GUARD_INTERVAL_SECONDS`
(default 300), soon after a permission change made in that process (at most once a minute), and
on demand. Each pass is idempotent, so running it on every replica is safe. If MLflow's schedule
parser cannot be loaded (its internals moved), every schedule is checked as stored, which pauses
them rather than leaving them unchecked. A check that errors without an answer (the database or
secret store briefly unavailable) is retried on the next pass rather than pausing the schedule; the
admin page shows it as **Check failed**. A pause made while its writer was saving the schedule
replaces that save; the audit event says so, and the schedule must be saved again. A revoke can therefore leave a
schedule running for at most one interval. Resuming a paused schedule is an ordinary write: whoever
resumes it needs USE on its model and becomes its recorded writer.

Administrators see every schedule, its recorded writer and the guard's verdict under **Detection
schedules** in the admin UI, and can run the check there
(`GET`/`POST /api/3.0/mlflow/issue-detection-schedules[/check]`, administrators only).

A schedule that names no endpoint or secret runs on MLflow's default detection model, using the
provider credentials in the server's environment. So does a provider model with no secret, and
`issues/invoke` without one. With `ISSUE_DETECTION_SERVER_CREDENTIALS_ADMIN_ONLY=true`, only
administrators may do that: for `issues/invoke`, for an `invoke_issue_detection` job (which must
then name a `gateway:/` model), and for a schedule. Everyone else must name an endpoint or secret
they have USE on. The setting does not cover scorers, evaluation or prompt optimization, which can
also run judges on the server's credentials.

Endpoint calls made by MLflow's job workers go back through this server, authenticated as
`MLFLOW_TRACKING_USERNAME`/`MLFLOW_TRACKING_PASSWORD` from the server's environment. They are
therefore authorized as that account, not as the schedule's writer. Do not make that account an
administrator; grant it USE only on the endpoints jobs are meant to call.

The UI jobs under `ajax-api/3.0/mlflow/jobs/…` are a separate family, authorized through their
experiment (see [Experiment-scoped GenAI routes](#experiment-scoped-genai-routes)).

## Permission Cascade on Delete/Rename

When resources are deleted or renamed, associated permissions are automatically updated:

| Event | Action |
|-------|--------|
| Delete registered model | All user and group permissions for that model are deleted |
| Delete scorer | All scorer permissions are deleted once the scorer has no version left. Deleting a single version keeps them |
| Delete gateway endpoint/secret/model definition | All associated permissions are deleted |
| Rename registered model | All permission records are updated to the new name |
| Rename gateway endpoint | All endpoint permission records are updated to the new name |
| Delete MCP server | All user and group permissions for that server (in the request's workspace) are deleted — also when an admin deletes it |
| Delete skill | All user and group permissions for that skill (in the request's workspace) are deleted — also when an admin deletes it |
| Delete workspace | All workspace permissions are deleted, cache is flushed |

With workspaces enabled, deleting or renaming a registered model, prompt or gateway resource changes
only the grants of the resource in the request's workspace; a same-named resource in another
workspace keeps its grants. See [Workspaces → Grants on models, prompts and gateway resources](workspaces#grants-on-models-prompts-and-gateway-resources).

## Gateway Permissions

AI Gateway resources (endpoints, secrets, model definitions) use the same permission system as experiments and models. Permission sources (user, group, regex, group-regex) are evaluated in the same order; a user's group grant is the most permissive grant any of their groups holds on the resource.

> **Upgrade note:** before this release, group grants on AI Gateway resources were never consulted,
> so a group grant on an endpoint, secret or model definition had no effect. They take effect now,
> with or without workspaces. Review existing gateway group grants before upgrading.

Gateway permissions are managed through:
- **Admin UI**: The gateway section (when `OIDC_GEN_AI_GATEWAY_ENABLED=true`)
- **REST API**: `/api/2.0/mlflow/permissions/gateways/` endpoints
- **Before-request hooks**: Enforce permissions on all gateway operations

### MLflow's gateway page for non-admins

MLflow's own AI Gateway page (`/#/gateway` in the MLflow UI, not this plugin's admin UI) calls
the routes below on load and in its create forms. All are readable by any authenticated user;
none returns a secret value or a resource belonging to anyone else:

| Route | What MLflow returns | What a non-admin receives |
|---|---|---|
| `GET /ajax-api/3.0/mlflow/gateway/supported-providers`, `GET /ajax-api/3.0/mlflow/gateway/supported-models?provider=…` | MLflow's packaged provider and model catalogue, narrowed only by the server's provider allowlist. Reads no stored data and names no endpoint. | Unchanged. Needed to fill in the create-endpoint form, which anyone may submit; before #496 they needed `USE` on an existing endpoint, which refused the first endpoint's creator. |
| `GET /ajax-api/3.0/mlflow/gateway/provider-config?provider=…` | A static catalogue for one provider: its auth modes and the *names* of the secret and config fields it needs. Built from LiteLLM metadata; reads no stored data. | Unchanged. Needed to render the create-secret form, and creating gateway resources is already open to authenticated users. |
| `GET /ajax-api/3.0/mlflow/gateway/secrets/config` | Two server-wide flags: `secrets_available` and `using_default_passphrase`. No per-secret data. | `{"secrets_available": …}` only. `using_default_passphrase` says whether stored secrets are encrypted under MLflow's well-known default passphrase — operator information the page does not use — so it is removed, as is any field a future MLflow release adds. |

The page shows only its setup guide unless `secrets_available` is `true`, so returning 403
(or an empty body) here left the page blank for non-admins. With these routes readable, the
page lists exactly the endpoints `ListGatewayEndpoints` returns for the user — the ones they
hold `READ` or better on, from any source. Which secrets and model definitions they see is
still decided per resource by the list filters and `Get*` validators above.

Admins receive both responses unchanged. **Configuration writes stay admin-only:**
`POST`, `PUT`, `PATCH` and `DELETE` on either path return 403 for non-admins. MLflow registers
these routes as `GET` only today; the write bindings exist so that a writer added by a future
MLflow release is denied by default instead of being reachable by every authenticated user.

## MCP Server Registry

MLflow 3.15 added an MCP server registry, served from FastAPI under `/api/3.0/mlflow/mcp-servers`
and `/ajax-api/3.0/mlflow/mcp-servers` (behind `--static-prefix` when one is set). MLflow keeps MCP
servers unique per `(workspace, name)`; a name is `<reverse-dns namespace>/<slug>`, e.g.
`com.example/weather`. Each server has its own permissions, mirroring MLflow's own auth plugin:

| Route | Permission required |
|---|---|
| `POST mcp-servers` (create) | create rights, see below; the creator is granted `MANAGE` once MLflow returns success |
| `GET mcp-servers` (search), `GET mcp-servers/endpoints` | `READ` on the request's workspace (any authenticated user with workspaces disabled); the results contain only servers the caller can `READ`. A server shared with a non-member is reached by name |
| `GET mcp-servers/<name>` and every `GET` under it (versions, aliases, access endpoints) | `READ` on the server |
| `PATCH mcp-servers/<name>`, `POST`/`PATCH` on its tags, aliases, versions and access endpoints | `EDIT` on the server |
| `POST mcp-servers/<name>/versions` on a server that does not exist yet | create rights — MLflow creates the server — and the creator is granted `MANAGE` |
| `DELETE mcp-servers/<name>` and every `DELETE` under it (tags, aliases, versions, access endpoints) | `MANAGE` on the server (as in MLflow, where any `DELETE` needs `can_delete`) |

**Resolution.** The caller's user grant on the server, then their groups' grants (most permissive
wins), in `PERMISSION_SOURCE_ORDER`. There are no regex sources for MCP servers. With no grant on
the server:

- with workspaces enabled, the caller's permission on the request's workspace decides — on the
  default workspace when the request names none (not `DEFAULT_MLFLOW_PERMISSION`, so a permissive
  global default never opens the registry);
- with workspaces disabled, `DEFAULT_MLFLOW_PERMISSION` decides, as for every resource.

A grant on a server applies whether or not the grantee is a member of its workspace: sharing a
server with a non-member is what a resource grant is for, as for every other resource type.

With workspaces disabled, only a grant on a server changes it — never `DEFAULT_MLFLOW_PERMISSION`.

**Servers nobody manages stay admin-only for changes.** A permission that comes only from the
workspace (or, with workspaces disabled, from `DEFAULT_MLFLOW_PERMISSION`) lets its holder read a
server, but changing, deleting or sharing one needs a user or group to hold `MANAGE` on it first —
a lesser grant, such as `READ` for one contractor or `NO_PERMISSIONS` to shut someone out, does not
open it to everyone else. That keeps servers registered before this release, when only
administrators could change them, admin-only until an administrator grants someone `MANAGE`.
`allowed_actions` reflects this. A server created since carries its
creator's `MANAGE` grant, so the normal rules apply to it at once.

**Create rights.** With workspaces enabled: `MANAGE` (or `EDIT`, with
`OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`) on the workspace MLflow serves the request
from (the one named in `X-MLFLOW-WORKSPACE`, else `default`), subject to
`OIDC_WORKSPACE_REQUIRE_CREATION_CONTEXT` and `OIDC_WORKSPACE_DENY_DEFAULT_CREATION` — the same
threshold as creating experiments, models and gateway resources. With workspaces disabled: any
authenticated user, as in MLflow — unless `RESTRICT_RESOURCE_CREATION` is set, in which
case `DEFAULT_MLFLOW_PERMISSION` must grant `EDIT`.

Search results and single servers carry MLflow's `allowed_actions` (`USE`, `UPDATE`, `DELETE`,
`MANAGE`), which MLflow's UI uses to enable its edit and delete controls. A filtered page can hold
fewer than `max_results` servers; follow `next_page_token` as usual. Admins are not restricted.

> **Upgrade note:** before this release, registry writes were admin-only and reads needed only
> `READ` on the workspace. Now any user with `MANAGE` on a workspace (any authenticated user with
> workspaces disabled) can create servers and manages the ones they create. Existing servers stay
> admin-only for changes until an administrator grants someone `MANAGE` on them. Reading a server needs
> `READ` on it, which workspace members keep through the workspace fallback. With workspaces
> disabled and the shipped `NO_PERMISSIONS` default, existing servers are no longer readable by
> non-admins until they are granted.

MCP server permissions are managed through:

- **Admin UI**: *MCP Servers* in the sidebar, and the *MCP Servers* tab on users, groups and service accounts
- **REST API** (`MANAGE` on the server, or admin; grants are read and written in the request's workspace):

| Endpoint | Purpose |
|---|---|
| `GET /api/2.0/mlflow/permissions/mcp-servers` | Servers of the request's workspace the caller can manage (all for an admin) |
| `GET /api/2.0/mlflow/permissions/mcp-servers/<name>/users` · `…/groups` | Who holds a grant on a server |
| `GET /api/2.0/mlflow/permissions/users/<username>/mcp-servers` | A user's effective permissions |
| `POST`/`GET`/`PATCH`/`DELETE /api/2.0/mlflow/permissions/users/<username>/mcp-servers/<name>` | A user's grant (`{"permission": "READ"}`) |
| `GET /api/2.0/mlflow/permissions/groups/<group>/mcp-servers` | A group's grants |
| `POST`/`GET`/`PATCH`/`DELETE /api/2.0/mlflow/permissions/groups/<group>/mcp-servers/<name>` | A group's grant |

## Skill Registry

MLflow 3.18 added a skill registry, served from FastAPI under `/api/3.0/mlflow/skills` and
`/ajax-api/3.0/mlflow/skills` (behind `--static-prefix` when one is set). On an older MLflow the
routes do not exist. MLflow keeps skills unique per workspace, organization and name; a permission
names a skill by its **key**: `<name>`, or `@<organization>/<name>`. An organization name grants
nothing by itself — there is no grant for "every skill of an organization".

| Request | Requires |
|---|---|
| `POST skills` (create) | create rights, see below; the creator is granted `MANAGE` once MLflow returns success |
| `GET skills` (search) | authentication; the results contain only skills the caller can `READ` |
| `GET skills/<skill>` and every `GET` under it (versions, aliases) | `READ` on the skill |
| `PATCH skills/<skill>`, `POST` on its tags, aliases and version tags, `DELETE skills/<skill>/tags/<key>`, `PATCH` of a version's status to `draft`, `active` or `deprecated` | `EDIT` on the skill |
| `POST skills/<skill>/versions`, `POST skills/bulk-register` | `EDIT` on each skill named; for a skill that does not exist yet create rights — MLflow creates it — and the creator is granted `MANAGE`. A bulk registration is refused as a whole if any one of its skills is refused |
| `DELETE skills/<skill>`, `DELETE` of a version, a version tag or an alias, `PATCH` of a version's status to `deleted` | `MANAGE` on the skill |

`<skill>` is `<name>` or `@<organization>/<name>`. This is the mapping MLflow's own auth plugin uses.

**Resolution.** A user's permission on a skill is their own grant, then their groups' grants (the
most permissive wins), in `PERMISSION_SOURCE_ORDER`. There are no regex sources for skills. With no
grant on the skill:

- workspaces enabled — the user's permission on the workspace MLflow serves the request from (the
  one it names, else the default workspace); a user with none is denied;
- workspaces disabled — `DEFAULT_MLFLOW_PERMISSION`, as for registered models and prompts.

A grant on a skill applies whether or not the grantee is a member of its workspace: sharing one
skill with a non-member is what a resource grant is for. `NO_PERMISSIONS` on a skill shuts a
workspace member out of it.

**Creating a skill.**

- workspaces enabled — `MANAGE` on the workspace (`EDIT` with
  `OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`), subject to
  `OIDC_WORKSPACE_REQUIRE_CREATION_CONTEXT` and `OIDC_WORKSPACE_DENY_DEFAULT_CREATION`: the same
  threshold as creating experiments, models, gateway resources and MCP servers;
- workspaces disabled — any authenticated user, unless `RESTRICT_RESOURCE_CREATION` is set. That
  setting admits creations through pattern grants, which skills do not have, so with it set only
  administrators create skills.

A grant can only be written on a skill that exists (the permission API answers `404` otherwise),
so the only grants a new skill's key can already hold are leftovers of a deleted skill of the same
name whose cleanup failed. One that does not let the caller edit (`READ`, `NO_PERMISSIONS`)
refuses the creation: creating the skill must not turn it into `MANAGE`. Every other leftover is
removed when the skill is created — by anyone, administrators included — so the new skill never
inherits an old one's grants and a non-admin creator starts as its only grantee.

**Search.** MLflow's search takes the set of skills the caller may read and applies it before
paginating, so a page holds `max_results` readable skills and a page token says nothing about
hidden ones. The response is held item by item to the same set again before it is returned.

**Skill content.** Uploaded skill content is stored by MLflow's server under
`skills/[@<organization>/]<name>/…` of the artifact store, and `mlflow.genai.pull` reads it through
the artifact proxy. Reading or listing those paths needs `READ` on the skill, which must exist.
Inside one upload directory (`skills/<skill>/<token>/…`) only content a current version of the
skill records is served: what a deleted version or skill left behind — MLflow reclaims it
best-effort — stays unreadable even to someone who holds `READ` on a skill of that name now.
Only the workspace-relative spelling is recognized; `workspaces/<ws>/skills/…` is refused.
Nothing but an administrator writes or deletes there through the proxy — MLflow's server stores and
reclaims skill content itself when a version is registered or deleted. A skill whose source is an
external location (git, OCI, a ZIP URL) is fetched by the client with the user's own credentials
for that location; this plugin only governs the registry entry.

**Deleting a skill** deletes its user and group grants in the request's workspace, so a skill later
created under the same name starts with none. The cleanup runs after MLflow has deleted the skill;
if the name was taken again in between, only the new creator's own grant is kept.

Skill permissions are managed through:

- **Admin UI**: *Skills* in the sidebar, and the *Skills* tab on users, groups and service accounts
- **REST API** (all in the request's workspace):

| Endpoint | Purpose |
|---|---|
| `GET /api/2.0/mlflow/permissions/skills` | Skills of the request's workspace the caller can manage (all for an admin) |
| `GET /api/2.0/mlflow/permissions/skills/<skill>/users` · `…/groups` | Who holds a grant on a skill |
| `GET /api/2.0/mlflow/permissions/users/<username>/skills` | A user's effective permissions |
| `POST`/`GET`/`PATCH`/`DELETE /api/2.0/mlflow/permissions/users/<username>/skills/<skill>` | A user's grant (`{"permission": "READ"}`); `POST` and `PATCH` need the skill to exist |
| `GET /api/2.0/mlflow/permissions/groups/<group>/skills` | A group's grants |
| `POST`/`GET`/`PATCH`/`DELETE /api/2.0/mlflow/permissions/groups/<group>/skills/<skill>` | A group's grant; `POST` and `PATCH` need the skill to exist |

Errors on the registry routes come back as MLflow itself returns them (`{"error_code", "message"}`
with MLflow's status code), which MLflow's skill clients parse.

MLflow marks the skill registry as experimental: its routes may change in a minor release. A route
this plugin does not recognise is refused to everyone but administrators until it is mapped.

## GraphQL Authorization

The plugin enforces permissions on MLflow's GraphQL API (`/graphql`) through a custom middleware:

- **Protected operations**: `mlflowGetExperiment`, `mlflowGetRun`, `mlflowListArtifacts`, `mlflowSearchRuns`, `mlflowSearchDatasets`, `mlflowSearchModelVersions`, and related fields
- **Behavior**: Returns `null` for unauthorized fields (does not raise errors)
- **Nested model versions**: `modelVersions` on a run (and on a model-version search response) lists only the versions whose registered model the caller can READ. The run's experiment must also be readable. A version whose model permission cannot be resolved is left out
- **Admin users**: Bypass all GraphQL authorization checks

## Workspace Permissions

For workspace-specific permission behavior, see [Workspaces](workspaces).

Key points:
- Workspace permissions serve a dual role: workspace access control **and** resource-level fallback
- When workspaces are enabled, `DEFAULT_MLFLOW_PERMISSION` is not used as a resource fallback for a request that names a workspace — workspace permissions take that role. A request that names none (no `X-MLFLOW-WORKSPACE` header) keeps the global default in single checks; the permission-management lists of such a request are held to the served workspace (hidden without `READ` there, else capped at the caller's permission on it), so they can be narrower than the single check. This covers the experiment, registered model, prompt, gateway endpoint, gateway secret and gateway model definition lists; clients that send `X-MLFLOW-WORKSPACE` are unaffected. The registry membership checks and skill permissions are exceptions, see [Workspace Fallback](workspaces#workspace-permissions-as-resource-fallback).
- With `MLFLOW_ENABLE_WORKSPACES=true` and `OIDC_WORKSPACE_DEFAULT_PERMISSION=EDIT`, users can update existing experiments/models through workspace fallback but cannot create new experiments/models (creation requires workspace `MANAGE`, unless `OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`)
- All workspace-isolated resources (experiments, models, webhooks, trash) are automatically scoped to the active workspace
- Grants on a registered model, prompt or gateway resource belong to that resource's workspace, as MLflow keeps those names unique per workspace ([details](workspaces#grants-on-models-prompts-and-gateway-resources))

## Keeping grants within a workspace

With workspaces enabled, the creator of a resource holds `MANAGE` on it, and `MANAGE` lets a
non-admin grant the resource to **any** user or group. A resource grant is decided before the
workspace fallback, so a tenant can share its experiment with a principal that has no access to its
workspace. `RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS=true` (default `false`) closes that:

- A **non-admin** who creates or updates a user or group grant on a workspace-scoped resource is
  refused with `403` (`PERMISSION_DENIED`, "Grant refused: the grantee cannot be granted access in this
  workspace") unless the grantee holds at least `READ` on **the resource's workspace**. Nothing is written, and the
  refusal is audited (`status: denied`).
- The refusal text is the same whatever the reason (no access, a grantee that does not exist, or a
  lookup that failed) and names neither the grantee nor the workspace; the reason is in the server log and
  in the audit event only. A non-admin therefore cannot tell a principal that does not exist from one
  outside the workspace, so the refusal does not enumerate users and groups. What remains is inherent to
  the check: a grant that succeeds shows the grantee can read the workspace, so a `MANAGE` holder can test
  whether a principal they name is a member of the workspace their resource is in (every attempt is
  audited). Admins are not restricted and still get the `404`.
- A create is refused for an outsider whatever the permission, `NO_PERMISSIONS` included, and looks exactly like
  a missing grantee. So a deny grant for an outsider can only be created by an admin.
- An update (`PATCH`) that does not raise a grant (lowering it, keeping its level, or setting
  `NO_PERMISSIONS`) is allowed even for a grantee outside the workspace, so an owner can narrow a grant
  that already reaches beyond it. Raising it, or loosening its [trace limit](#limiting-access-to-traces), stays
  refused. This only reveals principals that already hold a
  grant on that resource, which the `MANAGE` holder can list anyway.
- It covers experiments, scorers, registered models, prompts, MCP servers and skills, for users and
  groups, on both create (`POST`) and update (`PATCH`). Admins are not restricted, deletes are never
  refused, and regex (pattern) and gateway grants are admin-only already.
- It has no effect unless `MLFLOW_ENABLE_WORKSPACES=true`. With it off, nothing changes.

"Holds `READ` on the workspace" is what actually gives access, read through the same resolution the
workspace fallback uses, in `PERMISSION_SOURCE_ORDER`: for a user, its own workspace grant, its groups'
grants, its workspace patterns and its groups' patterns (`OIDC_WORKSPACE_DEFAULT_PERMISSION`, when above
`NO_PERMISSIONS`, is written as a workspace grant at sign-in when the user has no other, so it counts); for a group, the group's own workspace grant and
its workspace patterns (`group` and `group-regex`). An admin grantee always passes, and an explicit
`NO_PERMISSIONS` does not. The resource's workspace is the workspace the grant is written in
(`X-MLFLOW-WORKSPACE`, else the default workspace) for registered models, prompts, MCP servers and
skills, and the workspace the experiment itself lives in for experiments and scorers, whichever
workspace the request names. If it cannot be determined, or the grantee's workspace permission cannot
be read, the grant is refused.

The check reads the database on every call: it does **not** use the workspace permission cache, so a
workspace grant revoked a moment ago is not honoured, whatever `WORKSPACE_CACHE_TTL_SECONDS` and
`PERMISSION_CACHE_TTL_SECONDS` say.

For a **group** grantee the check is on the group's own workspace access (its workspace grant or
workspace patterns), not on each member's: a group passes even when some of its members are explicitly
denied on the workspace (for example a user `NO_PERMISSIONS` grant, with `user` first in
`PERMISSION_SOURCE_ORDER`), and those members keep being denied by their own grant.

**Residual limits.** A holder of `MANAGE` on the workspace can still grant an outsider access to the
workspace itself (the tenant-manager role, by design), and then grant that principal resources; the
setting only stops a resource owner without workspace `MANAGE` from sharing beyond the workspace.

**Known limitation: write time only.** Grants that exist before the setting is switched on keep
working, and are only refused when someone next updates them. To find them, list who holds a grant on
each resource (`GET /api/2.0/mlflow/permissions/experiments/{id}/users` and `/groups`, and the
equivalents for registered models, prompts, scorers, MCP servers and skills) and compare with the
workspace's members (`GET /api/3.0/mlflow/permissions/workspaces/...`); revoke the ones that reach
beyond the workspace.

## Restricting user and group listing

By default any signed-in user can list every user, service account and group, which the grant
dialogs use to offer names. Deployments that host several tenants on one server can set
`RESTRICT_USER_AND_GROUP_LISTING=true` so that a non-admin is listed only principals it can already see:

- itself, and the groups it belongs to;
- with workspaces enabled, the users, service accounts and groups granted on the workspaces it
  holds `MANAGE` on through a grant of its own or of one of its groups. (`MANAGE` that comes
  only from a regex grant is not looked for; type those names.)

Admins always see everyone. The setting affects `GET /api/2.0/mlflow/users` (with and without
`?service=true`), `GET /api/2.0/mlflow/permissions/groups` and the Users and Groups pages; `X-Total-Count`
counts only what the caller sees. It also raises the workspace member lists
(`GET /api/3.0/mlflow/permissions/workspaces/{workspace}/users` and `/groups`) from `READ` to
`MANAGE`: a reader of a workspace no longer sees who else is in it.

**Sharing.** With the setting on, the grant dialogs take a typed name, with the listed names as
suggestions. Grants still need `MANAGE` on the resource and fail for a name that does not exist.

**What it does not hide.** The setting hides the directory, not every name:

- **Who has access to what you manage.** The "who has access" lists of an experiment, model,
  prompt, scorer, gateway resource, MCP server, skill or workspace name every principal granted
  on it, and need `MANAGE` on it. Any user holds `MANAGE` on what it creates.
- **Grants on your resources by name.** `GET /api/2.0/mlflow/permissions/users/{username}/…` and the
  group equivalents show that principal's grants on the resources the caller manages.
- **Whether a typed name exists.** A grant to a name that does not exist fails with 404, one to a
  name that exists succeeds (and gives that principal access) or reports a duplicate. So a user
  who can grant on anything, which is every user, can confirm a guessed name, one guess per
  request; it cannot list names. Every grant is recorded in the audit log.
- **A review queue named after a user.** Creating or renaming a custom review queue to a
  registered username or service account name is refused, naming that user, so it too confirms
  a guessed name, one guess per request.
- **Members of your own workspaces, when everyone manages them.** With
  `OIDC_WORKSPACE_DEFAULT_PERMISSION=MANAGE`, every user a token places in a workspace where
  they hold nothing else is granted `MANAGE` on it at sign-in, and so is listed that workspace's members. Nobody sees
  another tenant's members this way.
- **Names MLflow records.** Run `user_id`, the `mlflow.user` tag and similar fields are shown on the
  resources a caller can read, as MLflow shows them (see [Search Result Filtering](#search-result-filtering)).

Setting it off restores the full lists and the `READ`-level workspace member lists.

## De-provisioning

Deactivating a user — through SCIM (`PATCH active:false`) or the admin API
(`PATCH /api/2.0/mlflow/users/{username}/active`) — does not touch their permission grants.
`users.active` is set to false, every live session is revoked, and **all of the user's access
tokens are deleted**, all in the same transaction. The account row and **every permission grant
are kept**. Reactivation does not bring the deleted tokens back; it restores access with no
re-granting once the user signs in again or is issued a new access token, and their prior grants
apply exactly as before.

On deactivation and on hard delete, the plugin looks for resources where the departing user was
the **last holder of `MANAGE`** across experiments, registered models, prompts, scorers, gateway
endpoints, model definitions, secrets, and workspaces, and emits a `resource.orphaned` audit event
per resource.

The departing user's resources are the ones they hold `MANAGE` on **directly** or **through a
group**; `detail.via` on the event says which (`"direct"` or `"group:<name>"`). A resource they could
manage only through a regex grant is not enumerated: a pattern matches resources in MLflow, including
ones that do not exist yet.

Another user still holds the resource, so it is **not** orphaned, when that user is active, is not
the departing user, and their permission on it resolves to `MANAGE`. That permission is resolved the
way it is at request time, by replaying `PERMISSION_SOURCE_ORDER`: the first source that has an answer
decides. The sources are:

| Source | Answer |
|---|---|
| `user` | the user's direct grant on the resource |
| `group` | the most permissive grant any of the user's groups holds on it |
| `regex` | the user's own patterns |
| `group-regex` | the patterns of the user's groups |

Some consequences under the default order (`user,group,regex,group-regex`):

- A colleague with a direct `READ` grant is **not** a holder, even if one of their groups holds
  `MANAGE`, or one of their patterns says `MANAGE`.
- A colleague with a direct `MANAGE` grant is a holder, even if one of their groups only reads.
- A group in which the departing user was the **last active member** holds nothing. Resources the
  departing user managed only through that group are reported as `via: "group:<name>"`.

Patterns resolve as they do at request time: the best priority decides, and a tie at that priority
goes by permission rank (see [Ties at Equal Priority](#ties-at-equal-priority)). Each pattern is matched
against the same value the resolver uses:

- experiments: the experiment **name**
- registered models and prompts: the name, using model patterns for models and prompt patterns for
  prompts
- scorers: the scorer name
- gateway resources and workspaces: their name

Experiment names and the model-or-prompt distinction come from MLflow. With workspaces enabled, each
lookup is tried in every workspace, and a registered model, prompt or gateway resource is identified
by its workspace and name: it is reported as `<workspace>/<name>` (for example `team-a/churn`), and
the hand-over grants `MANAGE` on that workspace's resource. A name that is a model in one workspace and a prompt in another
must be held as both. At most 1000 store calls are made per resource type. When the answer depends on
a lookup that fails, the resource is reported with `via: "unresolved"` and a warning is logged, and it
is **never** handed over. Administrators are not counted, because an administrator can always recover
a resource.

When `ORPHAN_FALLBACK_PRINCIPAL` names an active user, a hard delete also grants that user `MANAGE`
on each orphaned resource, except unresolved ones. Deactivation never transfers, since a deactivated
user may come back. Orphan detection never blocks the deprovisioning itself: a failure there is
logged, not raised.

See [SCIM Provisioning](scim#deprovisioning) for the full mechanics and [Admin UI](admin-ui#user-and-group-lifecycle)
for the UI actions.

## Configuration

```bash
# Permission source evaluation order (default)
PERMISSION_SOURCE_ORDER=user,group,regex,group-regex

# Default permission when no explicit permission found (workspaces disabled)
DEFAULT_MLFLOW_PERMISSION=NO_PERMISSIONS
```

### Common Configurations

```bash
# Security-first: deny by default, require explicit grants
DEFAULT_MLFLOW_PERMISSION=NO_PERMISSIONS
PERMISSION_SOURCE_ORDER=user,group,regex,group-regex

# Group-priority: check group permissions first
PERMISSION_SOURCE_ORDER=group,user,group-regex,regex
DEFAULT_MLFLOW_PERMISSION=READ

# Regex-first: pattern-based permissions take priority
PERMISSION_SOURCE_ORDER=regex,group-regex,user,group
DEFAULT_MLFLOW_PERMISSION=READ
```

## Migrating to deny-by-default

> **Since v7.6.0 the shipped `DEFAULT_MLFLOW_PERMISSION` is `NO_PERMISSIONS`; it was `MANAGE` before** ([#293](https://github.com/mlflow-oidc/mlflow-oidc-auth/issues/293)). This section is for deployments upgrading from an earlier version.

### What changed, and for whom

`DEFAULT_MLFLOW_PERMISSION` decides access when a resource has **no** user, group, regex or group-regex grant. Before v7.6.0 it shipped as `MANAGE`, so a fresh install was open by default: every authenticated user could read, edit and delete every experiment and registered model until grants existed.

Upgrading from an earlier version affects you only if **all** of the following hold:

- you do **not** set `DEFAULT_MLFLOW_PERMISSION` explicitly, **and**
- workspaces are disabled (`MLFLOW_ENABLE_WORKSPACES=false`), **and**
- some users reach resources through the fallback rather than through a grant

With workspaces enabled the global default is not used as a resource fallback for requests that name a workspace — workspace permissions take that role — so such requests are unaffected. A request that names none still gets the global default in single checks; its permission-management lists are narrower (served-workspace gate and cap), see [Workspace Fallback](workspaces#workspace-permissions-as-resource-fallback).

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

## Examples

### Direct User Permission

```
User: alice
Resource: experiment_123
Sources checked (in PERMISSION_SOURCE_ORDER):
  1. user: EDIT permission found → stop
Result: EDIT
```

### Group Inheritance

```
User: bob (member of dev-team, qa-team)
Resource: experiment_456
Sources checked:
  1. user: no permission found
  2. group: dev-team has MANAGE, qa-team has READ → highest wins
Result: MANAGE
```

Where a membership came from does not affect resolution. A user can be in one group because
the directory put them there (SCIM), in another because their login's claims say so, and in a
third because an administrator added them. Each group grants what it grants. The source is
recorded on the membership only to decide who may remove it. See
[Row ownership](configuration#group-membership).

### Regex Pattern Match

```
User: charlie
Resource: prod-model-v1
Sources checked:
  1. user: no permission found
  2. group: no permission found
  3. regex: pattern "^prod-.*" → NO_PERMISSIONS (priority 1, matches first)
Result: NO_PERMISSIONS (access denied)
```

### Fallback to Default (Workspaces Disabled)

```
User: diana
Resource: new-experiment
Sources checked:
  1. user: not found
  2. group: not found
  3. regex: no matching patterns
  4. group-regex: no matching patterns
  5. Fallback: DEFAULT_MLFLOW_PERMISSION
Result: NO_PERMISSIONS (the default; MANAGE if DEFAULT_MLFLOW_PERMISSION=MANAGE)
```

### Workspace Fallback (Workspaces Enabled)

```
User: diana
Resource: new-experiment (in workspace "data-team")
Diana has READ permission on workspace "data-team"
Sources checked:
  1. user: not found
  2. group: not found
  3. regex: no matching patterns
  4. group-regex: no matching patterns
  5. Workspace fallback: diana has READ on "data-team"
Result: READ (from workspace fallback)
```

## Resource Creation Authorization

By default, any authenticated user can create experiments and registered models — this matches upstream MLflow. Because the resource does not exist yet at creation time, the usual per-resource permission (keyed by experiment id or model name) cannot apply, so creation was historically unguarded.

Set `RESTRICT_RESOURCE_CREATION=true` to require **EDIT** (`can_update`) or higher to create a resource. Since the resource is new, only **name-based** sources are consulted:

1. `regex` — the user's own regex patterns matched against the new resource name
2. `group-regex` — the user's groups' regex patterns matched against the new resource name
3. Fallback when neither matches:
   - **Workspaces disabled** → the global `DEFAULT_MLFLOW_PERMISSION`
   - **Workspaces enabled** → the user's permission on the request workspace (deny if they have none)

> ⚠️ **`DEFAULT_MLFLOW_PERMISSION` must stay below `EDIT` for this to restrict anything.** The default, `NO_PERMISSIONS`, does. If it is set to `EDIT` or `MANAGE` (as it shipped before v7.6.0), then in a non-workspace deployment enabling `RESTRICT_RESOURCE_CREATION` does **nothing**: a name that matches no regex falls back to that level and creation is still allowed. Either keep the default below `EDIT`, so only regex/group-regex matches can create, or rely on the workspace gate. Setting the flag without doing one of these gives a false sense of lockdown.

This closes a real gap in non-workspace deployments: with a project-prefix scheme like `<project>/<name>`, a user granted `^team-a/.*` could still create `team-b/whatever` (e.g. via a typo) and end up owning a resource they cannot subsequently access.

### Interaction with workspaces

When workspaces are enabled, creation is *also* subject to the workspace creation gate (workspace `MANAGE`, or `EDIT` with `OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`, plus `OIDC_WORKSPACE_REQUIRE_CREATION_CONTEXT` / `OIDC_WORKSPACE_DENY_DEFAULT_CREATION`). The two checks compose as **AND** — a create must satisfy *both*. Enabling `RESTRICT_RESOURCE_CREATION` therefore never grants more than the workspace gate alone; it only ever adds restriction. If you run with workspaces, the workspace gate is the primary control and `RESTRICT_RESOURCE_CREATION` is optional.

### Affected endpoints

| Endpoint | Effect when restricted |
|----------|------------------------|
| `CreateExperiment` | Requires EDIT+ for the new experiment name |
| `CreateRegisteredModel` | Requires EDIT+ for the new model name |

Child resources (`CreateRun`, `CreateModelVersion`, …) are unaffected — they inherit permission from their parent.
