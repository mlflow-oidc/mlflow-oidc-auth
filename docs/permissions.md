---
title: "Permissions"
description: "The permission model: levels, sources, resolution order, defaults, auto-grant on creation, and how search results are filtered."
---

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
- **`NO_PERMISSIONS`** is an explicit denial, not the absence of a permission record. Within its source it outranks every grant, and when its source is the first to decide, the walk stops there — but an earlier source's grant still wins over a later source's denial
- **Admin users** bypass all permission checks entirely

## Protected Resources

The permission system covers these MLflow resource types:

| Resource | Permission Scope | Notes |
|----------|-----------------|-------|
| Experiments | Per experiment ID | Includes runs within the experiment |
| Registered Models | Per model name | Includes model versions |
| Prompts | Per prompt name | Exact-name grants are shared with registered models; patterns are the prompt patterns. Every MLflow prompt call is judged this way. See [Prompts](regex-and-roles.md#prompts) |
| Scorers | Per experiment + scorer name | Compound key. A scorer with no grant of its own inherits its experiment's permission (and so, in turn, the workspace permission or `DEFAULT_MLFLOW_PERMISSION`) |
| Prompt Optimization Jobs | Per job → experiment ID | Job-level operations resolve to the parent experiment's permissions. Creating a job needs EDIT on the experiment and on the prompt in `source_prompt_uri` (`prompts:/<name>/<version>` or `prompts:/<name>@<alias>`; the job registers a new version of it), and READ on every experiment linked to `config.dataset_id` when one is given |
| Evaluation datasets, issues, label schemas, review queues, UI jobs | Per linked experiment | See [Experiment-scoped GenAI routes](resource-permissions.md#experiment-scoped-genai-routes) |
| Job API jobs (`ajax-api/3.0/jobs/…`) | Per job creator | See [Job API](resource-permissions.md#job-api) |
| Gateway Endpoints | Per endpoint name | AI Gateway routes |
| Gateway Secrets | Per secret name | AI Gateway secrets |
| Gateway Model Definitions | Per model definition name | AI Gateway model configs |
| MCP Servers | Per server name (`<namespace>/<slug>`) | MLflow 3.15+ MCP server registry. User and group grants only (no regex). See [MCP Server Registry](resource-permissions.md#mcp-server-registry) |
| Skills | Per skill key (`<name>` or `@<organization>/<name>`) | MLflow 3.18+ skill registry. User and group grants only (no regex). See [Skill Registry](resource-permissions.md#skill-registry) |
| Workspaces | Per workspace name | Only when `MLFLOW_ENABLE_WORKSPACES=true`. See [Workspaces](workspaces.md) |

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
   - If workspaces enabled → use workspace permission (see [Workspace Fallback](workspaces.md#workspace-permissions-as-resource-fallback))
   - If workspaces disabled → use `DEFAULT_MLFLOW_PERMISSION`

Within a single source type (e.g., `group`), if multiple entries match, the **strongest
permission wins**: `NO_PERMISSIONS` outranks MANAGE > EDIT > USE > READ. Pattern sources
first narrow to the lowest priority number that matches, then take the strongest level in
that tier — a priority-1 `READ` pattern beats a priority-2 `MANAGE` pattern. Roles are not
a fifth source: a user's role patterns fold into `regex`, a group's into `group-regex`
(see [Regex patterns and roles](regex-and-roles.md#roles)).

```mermaid
flowchart TD
  START["Request for a resource"] --> ADMIN{"Admin?"}
  ADMIN -->|"yes"| MANAGE["MANAGE<br/>no grant consulted"]
  ADMIN -->|"no"| WALK["Walk PERMISSION_SOURCE_ORDER<br/>default: user → group → regex → group-regex"]
  WALK --> HIT{"First source<br/>with a grant?"}
  HIT -->|"yes"| STRONG["Strongest in that source decides<br/>NO_PERMISSIONS outranks MANAGE > EDIT > USE > READ<br/>patterns: lowest priority tier first"]
  HIT -->|"no source hit"| WS{"Workspaces on and<br/>request names one?"}
  WS -->|"yes"| WSP["Workspace permission<br/>no workspace grant means deny"]
  WS -->|"no"| DEF["DEFAULT_MLFLOW_PERMISSION<br/>default NO_PERMISSIONS: deny"]
```

Two fallback details matter. With workspaces enabled but no workspace named on the
request, `DEFAULT_MLFLOW_PERMISSION` stands; with a workspace named and no grant on it,
the answer is deny, not the default. A scorer with no grant of its own inherits its
experiment's whole resolution first, and MCP servers and skills fall back to the served
workspace even on a header-less request (see
[Resource permissions](resource-permissions.md#mcp-server-registry)).

To see which source decided for a given user and resource, call the
[effective permission endpoint](api-reference.md#effective-permission).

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

Pattern grants and roles are covered in [Regex patterns and roles](regex-and-roles.md);
what each resource type requires is in [Resource permissions](resource-permissions.md).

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
- `GET /api/3.0/mlflow/mcp-servers` and `GET /api/3.0/mlflow/mcp-servers/endpoints` — remove MCP servers (and their access endpoints) the user cannot read; see [MCP Server Registry](resource-permissions.md#mcp-server-registry)
- `GET /api/3.0/mlflow/skills` — returns only skills the user can read. MLflow is handed that scope before it paginates, so pages and page tokens are exact; see [Skill Registry](resource-permissions.md#skill-registry)
- `SearchEvaluationDatasets` — removes datasets linked to any experiment the user cannot read
- Artifact-root listing (`GET /mlflow-artifacts/artifacts` with no `path`) — keeps only experiments the user can read; see [Artifact Access](resource-permissions.md#artifact-access)

The filtering preserves MLflow's pagination contract — the system continues fetching additional pages until the requested `max_results` is satisfied or no more results exist. The MCP server searches are the exception: a filtered page can hold fewer than `max_results` servers (follow `next_page_token`), which is why searching a workspace's registry needs `READ` on that workspace.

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
[Row ownership](configuration.md#group-membership).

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
