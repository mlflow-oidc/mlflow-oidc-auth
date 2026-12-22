# Workspaces

Workspaces provide multi-tenant resource isolation for MLflow. When enabled, each workspace acts as an independent namespace — users only see experiments, models, webhooks, and trash from the workspace they are currently working in.

> Workspaces are gated by the `MLFLOW_ENABLE_WORKSPACES` feature flag (default: `false`).

## Overview

Without workspaces, all MLflow resources exist in a single global namespace. With workspaces enabled:

- Every experiment, registered model, model version, webhook, and tag belongs to a workspace
- Users must have explicit workspace permission to access any workspace (including "default")
- Switching workspaces in the UI automatically refreshes all views
- The REST API uses the `X-MLFLOW-WORKSPACE` header to specify the active workspace

## Enabling Workspaces

```bash
# Minimum configuration
MLFLOW_ENABLE_WORKSPACES=true

# Optional: control defaults
OIDC_WORKSPACE_DEFAULT_PERMISSION=NO_PERMISSIONS
WORKSPACE_CACHE_MAX_SIZE=1024
WORKSPACE_CACHE_TTL_SECONDS=300
```

See [Configuration](configuration#workspace-settings) for all workspace-related settings.

## Workspace-Scoped Resources

When workspaces are enabled, these resources are automatically scoped to the active workspace:

| Resource | Scoping Mechanism |
|----------|-------------------|
| Experiments | MLflow's workspace-aware tracking store filters by workspace |
| Runs | Scoped through their parent experiment's workspace |
| Registered Models | MLflow's workspace-aware model registry filters by workspace |
| Model Versions | Scoped through their parent model's workspace |
| Webhooks | Treated as workspace-isolated by the model registry store |
| Deleted Experiments (Trash) | Filtered by workspace — restore and hard-delete respect workspace boundaries |
| Registered Model Tags, Aliases | Scoped through their parent model's workspace |
| Prompts | Registered models, scoped the same way |
| AI Gateway endpoints, secrets, model definitions | MLflow's tracking store keeps them per workspace |

**Not workspace-scoped:**
- Users and groups (global across all workspaces)

### Pattern (regex) grants

A pattern grant on experiments, models, prompts, scorers or AI Gateway resources applies in the
workspace it was made in: one created with a workspace named (`X-MLFLOW-WORKSPACE` — in the admin
UI, the workspace selected in the picker) matches only that workspace's resources. One created with
no workspace named (**All Workspaces**) applies in every workspace. Patterns are created by
administrators only, and each lists the workspace it applies in (`*` for every workspace).

- The same pattern may be recorded once per workspace, with a different permission in each.
- Patterns from before this release apply in every workspace, as they did.
- Deleting a workspace removes its patterns; patterns for every workspace stay.
- With workspaces disabled, patterns for every workspace apply; a pattern recorded for one
  workspace counts only if workspaces are enabled again.
- **Downgrading** keeps only patterns for every workspace — a pattern recorded for one workspace
  would otherwise apply in all of them — and logs how many were removed.

### Grants on models, prompts and gateway resources

MLflow keeps registered models, prompts, AI Gateway endpoints, secrets and model definitions, and
MCP servers unique per **workspace and name**: two workspaces can each have a model called `churn`. A grant on
one of them — to a user or a group — therefore belongs to one workspace's resource:

- A grant is recorded in the workspace the request names (`X-MLFLOW-WORKSPACE`), or in the
  `default` workspace when it names none. The admin UI sends the workspace chosen in the workspace
  picker and names it on every page listing these grants; with **All Workspaces** selected it sends
  none, so it lists `default`'s grants and does not let you change them until you choose a workspace.
- A grant applies only to requests in that workspace. A grant on `churn` in `team-a` gives nothing
  on `team-b`'s `churn`, and creating a same-named resource in another workspace grants its creator
  nothing on this one.
- Deleting or renaming a resource updates only the grants of that workspace's resource.
- The permission API lists and changes the grants of the request's workspace.
- Experiment and scorer grants are keyed by experiment id, which MLflow keeps unique across
  workspaces, so they need no workspace of their own.

With workspaces disabled every resource lives in `default`, new grants record it, and only the
`default` workspace's grants (and grants from before this release) count — for a deployment that
never enabled workspaces, that is every grant, so behaviour is unchanged. A deployment that turns
workspaces off again keeps its other workspaces' grants, but they count only if workspaces are
enabled again.

#### Upgrading: existing grants

Grants made before this release carry no workspace. They are assigned one automatically on every
start, before the server takes requests. When several workers start at once, one of them assigns
them and the others change nothing:

| Workspaces | What happens to an existing grant |
|---|---|
| Disabled | It is assigned `default`. |
| Enabled | It is kept in each workspace that has a resource of that name **and** where the grantee already has at least `READ` — when several workspaces hold the name, a copy outside `default` carries no more than the grantee's permission on that workspace. The `default` workspace is the exception: it holds the resources from before workspaces were enabled, so a grant on a name found there is kept there when the grantee reaches no workspace holding that name. A grantee who reaches another such workspace keeps the grant only there — a tenant who created a same-named resource in their own workspace does not come away owning `default`'s. |
| Enabled, no such workspace, or the resource no longer exists | It is marked **unresolved**: it matches nothing — with workspaces disabled too — and is never placed later, so a resource created afterwards does not pick it up. It is listed in a startup warning and a `permission.workspace_unresolved` audit event. Re-grant it in the right workspace. |

An old grant reached every workspace's resource of its name — including ones another tenant created
later — so a workspace's resource keeps it only where the grantee could already reach that
workspace. Where a grant for the same workspace, resource and principal already exists, the
existing one is kept.

Grants on MCP servers (MLflow 3.15+) are workspace-scoped from the start: they always record a
workspace, so nothing about them needs upgrading.

Deleting a workspace now also removes the grants on its models, prompts, gateway resources and MCP servers, so a
workspace created later under the same name starts without them. When MLflow moves a deleted
workspace's resources to `default` instead of deleting them, those resources arrive without grants
and only administrators can manage them until they are granted again.

A grant on a single model, prompt or gateway resource applies to its holder whether or not they
have a permission on the workspace itself — that is how one resource is shared with someone outside
the workspace. Removing someone's workspace permission does not remove such grants; revoke them on
the resource.

**Upgrade all replicas together.** While a replica on an older release writes grants, it writes them
without a workspace; a request touching such a grant can fail until the next restart assigns it.

**Downgrading** keeps only the `default` workspace's grants — a grant recorded for another workspace
would otherwise apply to every workspace's resource of that name — and logs how many were removed.

## Workspace Permissions

Workspace permissions use the same levels as resource permissions: `READ`, `USE`, `EDIT`, `MANAGE`, `NO_PERMISSIONS`.

| Permission | Access Level |
|------------|-------------|
| `READ` | View the workspace and its resources in search/list results |
| `USE` | Use resources within the workspace |
| `EDIT` | Modify resources within the workspace |
| `MANAGE` | Full control: create experiments/models (`EDIT` is enough with `OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`), manage workspace permissions |
| `NO_PERMISSIONS` | Explicit denial — workspace is hidden from all results |

### No Implicit Access

When workspaces are enabled, there are **no implicit grants** for any workspace. A user without a workspace permission record cannot access that workspace. This applies to all workspaces, including "default".

Admin users bypass all workspace permission checks.

### Who can create a workspace

Administrators, and users an administrator lets do so. The option is off for everyone until then. Turn it on
for a user on the **Users** page of the admin UI, or through the API, which also takes a service account:

```bash
curl -X PUT -u "admin@example.com:$ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"can_create_workspaces": true}' \
  https://mlflow.example.com/api/2.0/mlflow/users/lead@example.com/can-create-workspaces
```

- The user gets `MANAGE` on each workspace they create, and nothing on any other.
- They choose a name and a description. A request that sets anything else, such as `default_artifact_root`
  or `trace_archival_config`, is refused with 403: only administrators decide where data is stored.
- They cannot pass the option on. Only an administrator changes it, and each change is audited as
  `user.can_create_workspaces`.
- Turning it off stops new workspaces only. They keep `MANAGE` on the ones they created.
- A name that an enabled [group rule](#group-rules), in report mode too, gives to a group they are not in is
  refused: its creator would see everything that team puts there. So is a name that already has permissions
  recorded, for example ones an administrator granted before creating the workspace.
- A refusal is a 403, so these users can find out that a name is taken or reserved.
- The option stays on a user who becomes an administrator, and applies again if they stop being one.

> **Give the option to people you trust with workspace names.** A name is only protected once a group that
> maps to it exists. A user can create `finance` before the finance team's group arrives, and still has
> `MANAGE` when a rule gives that group access to it. Names that come from a
> [workspace claim or detection plugin](#workspace-detection-during-login) at login cannot be known in
> advance, so they are not protected at all: create those workspaces before giving anyone the option. Nor does
> a [pattern grant](#workspace-regex-permissions) reserve the names it matches: whoever holds one on `team-b-.*`
> gets their access to a `team-b-research` somebody else created, and its creator sees what they put there.
> There is no limit on how many workspaces a user creates.

### Where a workspace stores its data

Only administrators set `default_artifact_root` and `trace_archival_config`, when creating a workspace and
when updating it. `MANAGE` is enough to change the description and to delete the workspace. Before this
release a user with `MANAGE` could change the storage settings too; such a request now gets 403.

## Workspace Permissions as Resource Fallback

Workspace permissions serve a dual role:

1. **Workspace access control** — gate access to workspace API endpoints and filter workspace lists
2. **Resource-level fallback** — when no explicit resource permission exists (no user, group, regex, or group-regex match), the user's workspace permission is used as the baseline access level

### Resolution Chain with Workspaces

```
1. Resource-level sources (PERMISSION_SOURCE_ORDER):
   user → group → regex → group-regex
2. If no resource-level permission → workspace permission fallback
3. If no workspace permission → NO_PERMISSIONS (denied)
```

When workspaces are enabled and the request names a workspace, `DEFAULT_MLFLOW_PERMISSION` is **not** used as a resource fallback. The workspace permission takes that role, ensuring workspace boundaries are enforced. A request that names no workspace has no workspace to fall back to, so there the global `DEFAULT_MLFLOW_PERMISSION` applies (see below).

The workspace the fallback applies in is the one the request names with the `X-MLFLOW-WORKSPACE` header (or `MLFLOW_WORKSPACE`, when MLflow serves the request from it). A request without the header gets **no workspace fallback for single-resource checks or for MLflow's own lists**; MLflow serving it from its provider's default workspace does not change that. The permission-management lists (experiments, registered models, prompts and gateway resources that a user can manage) of such a request are instead gated and capped by the served workspace, as described below.

**Behaviour change.** The permission-management lists (`GET /api/2.0/mlflow/permissions/experiments`, the registered model and prompt lists, and the per-user lists) used to apply the fallback in the workspace MLflow served a header-less request from, normally `default`. They no longer do. For such a request:

- A resource that only the global default would allow is held to what MLflow's own header-less search of the served workspace allows: **hidden unless the caller can read that workspace**, and otherwise capped at the caller's permission on it (the lower of that and `DEFAULT_MLFLOW_PERMISSION`). So a list is never wider than before, and narrower whenever the global default is below the caller's workspace permission or the caller cannot read the served workspace. A resource the caller holds an explicit grant on (user, group or pattern) stays listed whatever the caller's workspace permission is, as resource grants are decided before the workspace fallback and the single check allows them. Gateway lists follow the same rules. With a raised default these lists are intentionally **narrower** than the single check, which a direct action may allow. For rows of the served workspace a list shows no more than the header-less single check allows.
- With `READ` on the served workspace, the lower of `DEFAULT_MLFLOW_PERMISSION` and the caller's permission there applies. A caller with `MANAGE` on `default`, no grant on a resource and `DEFAULT_MLFLOW_PERMISSION=NO_PERMISSIONS` no longer sees it as manageable, which is what the single action already decided. With a raised default (`READ` or `MANAGE`) a list never shows more than before: a caller with only `READ` on the served workspace sees `READ`, whatever the default.
- An experiment whose entity is in another workspace is, as before, gated on `READ` of its own workspace and judged there: by its grants (that workspace's patterns), then the caller's permission on that workspace. The header-less single check cannot reach such an experiment (MLflow serves the `default` workspace); its follow-up action succeeds when sent with that workspace's `X-MLFLOW-WORKSPACE` header.

For example, with `DEFAULT_MLFLOW_PERMISSION=MANAGE` and `READ` on the served workspace, a header-less list shows an ungranted resource capped at `READ` (not manageable), while a direct action is allowed; send `X-MLFLOW-WORKSPACE` to see it as manageable.

The `kind` of a row in these lists can differ from the single check's:

| Situation (header-less, workspaces on) | `kind` |
|---|---|
| Explicit grant (user, group, pattern) | the grant's own kind, as the single check |
| Only the global default decided, and it is not above the served permission | `fallback` |
| The served permission is strictly lower than the global default | `workspace` (the capped permission) |
| The caller cannot read the served workspace | `workspace-deny` (`NO_PERMISSIONS`) |

MLflow's own search and list endpoints (the Flask hooks) are unchanged by this change; only the plugin's permission-management lists are gated and capped.

**Behaviour change for API clients.** A client that calls the permission-management lists (experiments, registered models, prompts, gateway endpoints, secrets and model definitions) without `X-MLFLOW-WORKSPACE` can lose rows. They are rows of the served workspace that the header-less single check, the follow-up action, already refused or allowed only at a lower permission. Clients that send the header are unaffected. The web UI adds `X-MLFLOW-WORKSPACE` to every API call it makes, these list calls included, once a workspace is selected (the selection is restored from the browser's storage); before one is selected it sends no header, and these lists then show only a user's explicit grants plus what the served workspace's permission and the global default allow, as described above.

Registry membership (MCP server search, MCP server and skill creation) and skill permissions intentionally keep using the workspace MLflow serves the request from, while resource decisions do not: they decide whether a caller may use the registry the request will actually touch, and applying no workspace there would open it to any caller. A header-less caller can therefore see something it cannot use; that is expected.

### Example: Workspace Fallback

```
User: alice
Workspace: team-alpha (alice has EDIT workspace permission)
Resource: experiment_789 (in team-alpha workspace)

Resolution:
  - user permission for experiment_789: not found
  - group permission: not found
  - regex match: not found
  - group-regex match: not found
  - Workspace fallback: alice has EDIT on team-alpha
Result: EDIT permission (from workspace fallback)
```

```
User: alice
Workspace: team-beta (alice has no workspace permission)
Resource: experiment_999 (in team-beta workspace)

Resolution:
  - user permission for experiment_999: not found
  - group permission: not found
  - regex match: not found
  - group-regex match: not found
  - Workspace fallback: no permission on team-beta
Result: Access denied (NO_PERMISSIONS)
```

### Implications

- Granting `MANAGE` on a workspace means the user can manage **all resources** in that workspace that lack more specific permissions
- Granting `EDIT` on a workspace allows updating existing experiments and registered models (via workspace fallback) but **does not** allow creating new experiments or models
- To restrict access to specific resources within a workspace, assign explicit resource-level permissions (they always take priority over the workspace fallback)
- The workspace fallback only applies when `MLFLOW_ENABLE_WORKSPACES=true`

### Creation vs Update Behavior

With workspaces enabled, creation is intentionally stricter than update by default:

- `CreateExperiment` requires workspace `MANAGE` (`EDIT` with `OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`)
- `CreateRegisteredModel` requires workspace `MANAGE` (`EDIT` with `OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`)
- Updating existing experiments/models follows normal permission resolution, so workspace `EDIT` fallback is sufficient for update operations when no resource-level override exists

#### Letting `EDIT` members create

`OIDC_WORKSPACE_CREATION_PERMISSION=EDIT` lowers the creation gate to workspace `EDIT` for every
workspace-gated create (experiments, registered models, gateway resources, MCP servers and skills).
Members can then create resources, and receive `MANAGE` on what they create, without the
workspace-level rights `MANAGE` carries: they cannot update or delete the workspace or grant
workspace access. Deleting resources they did not create still needs `MANAGE` on those resources,
for example through a resource or regex grant. The default, `MANAGE`, keeps the stricter behaviour.

A creator's `MANAGE` also lets it share the resource with principals outside the workspace; set
`RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS=true` to refuse that (see
[Keeping grants within a workspace](permissions#keeping-grants-within-a-workspace)).

With `EDIT`, **every** workspace `EDIT` grant becomes a right to create — including the `EDIT` a
[group rule](#group-rules) gives (rules may grant up to `EDIT` by default, to anyone whose identity
provider group matches) and the `EDIT` that `OIDC_WORKSPACE_DEFAULT_PERMISSION=EDIT` gives every
auto-assigned user. `MANAGE` on what they create also lets them share it with users outside the
workspace. The server logs a warning at startup when the setting is `EDIT` and workspaces are enabled.

The threshold applies to the workspace a create names. A Flask create (experiments, models, gateway
resources) that sends no `X-MLFLOW-WORKSPACE` header is still let through for backward
compatibility, as described below, while the MCP server and skill registries judge such a request
against the `default` workspace; set the two settings below to treat both alike.

#### Hardening creation for clients that send no workspace context

A client that omits the `X-MLFLOW-WORKSPACE` header still creates resources — MLflow resolves such a
request to the `default` workspace. By default this path is not workspace-gated, which preserves
backward compatibility. Two opt-in settings tighten it:

- `OIDC_WORKSPACE_REQUIRE_CREATION_CONTEXT=true` rejects workspace-gated create requests that carry no
  workspace context at all, forcing clients to be explicit about their target workspace.
- `OIDC_WORKSPACE_DENY_DEFAULT_CREATION=true` rejects non-admin creates that land in the `default`
  workspace. Because a request with no workspace context lands there too, this also covers clients
  that omit the header — it cannot be bypassed by dropping the header.

Admins bypass both guards. Enabling both gives the strictest posture: every non-admin create must name
a non-default workspace on which the user holds `MANAGE` (or `EDIT`, with
`OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`).

This means the following setup allows users to edit existing resources but not create new ones in
the workspaces they are assigned to (with the default `OIDC_WORKSPACE_CREATION_PERMISSION=MANAGE`;
with `EDIT` they create there too):

```bash
MLFLOW_ENABLE_WORKSPACES=true
OIDC_WORKSPACE_DEFAULT_PERMISSION=EDIT
```

## `NO_PERMISSIONS` vs No Record

- **`NO_PERMISSIONS` assigned**: The user is explicitly denied. `can_read` is `false`. The workspace is hidden from all results.
- **No permission record**: No explicit permission exists. The workspace is also inaccessible (there is no implicit default grant).

In practice, both result in denial. The distinction matters for auditing — `NO_PERMISSIONS` is an intentional block, while no record means the user was never granted access.

Signing in never creates a `NO_PERMISSIONS` record, even with `OIDC_WORKSPACE_DEFAULT_PERMISSION=NO_PERMISSIONS`
(the default). Earlier versions did, for every workspace a login named, so an old record is not
necessarily a block someone chose. It also overrides a group's grant: remove it if it was not intended.

## Enforcement Points

| Context | Enforcement |
|---------|-------------|
| **Workspace API** | `GetWorkspace`, `UpdateWorkspace`, `DeleteWorkspace`, `CreateWorkspace`, `ListWorkspaces` are gated by workspace permission checks |
| **Resource creation** | `CreateExperiment` and `CreateRegisteredModel` require `MANAGE` on the target workspace (`EDIT` with `OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`) |
| **Search/list filtering** | `SearchExperiments`, `SearchRegisteredModels`, `SearchLoggedModels`, `ListWorkspaces` are filtered to readable workspaces |
| **Permission management** | Workspace permission CRUD endpoints require `MANAGE` on the workspace |
| **Trash** | Deleted experiments and runs are filtered by workspace. Restore and hard-delete are workspace-scoped |
| **Webhooks** | Webhook CRUD operations are scoped to the active workspace |

### Skill registry

MLflow (3.18+) keeps a skill registry per workspace, and each skill has its own user and group
grants, recorded in the skill's workspace (see [Permissions → Skill Registry](permissions#skill-registry)).
Without a grant on a skill, the caller's permission on the workspace decides; creating a skill needs
`MANAGE` on the workspace (`EDIT` with `OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`). Deleting a
workspace removes the grants on its skills.

### MCP server registry

MLflow keeps an MCP server registry per workspace, and each server has its own user and group
grants, recorded in the server's workspace (see [Permissions → MCP Server Registry](permissions#mcp-server-registry)
for every route).

- **Reading** a server needs `READ` on it; with no grant of its own, the caller's permission on the
  workspace the request names stands in (the default workspace when it names none, never
  `DEFAULT_MLFLOW_PERMISSION`). **Searching** a workspace's registry needs `READ` on that workspace,
  and lists only the servers the caller can read; a server shared with a non-member is reached by
  name.
- **Creating** a server needs `MANAGE` on the workspace (`EDIT` with `OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`); the creator is granted `MANAGE` on it.
- **Changing, deleting or sharing** a server needs `EDIT` (changes) or `MANAGE` (deletes and grants)
  on it — and someone must hold `MANAGE` on the server: one nobody manages, such as every server
  registered before this release, stays admin-only for changes until an administrator grants
  `MANAGE`.

With workspaces disabled the registry behaves as it did before per-server permissions: any
authenticated user reads it unless a grant on a server says otherwise, and only administrators
register servers.

## Workspace Detection During Login

When a user logs in via OIDC, the plugin can automatically detect and provision workspace access:

1. **Plugin detection**: If `OIDC_WORKSPACE_DETECTION_PLUGIN` is configured, the plugin extracts workspace assignments from the access token
2. **Claim-based detection**: Falls back to reading the `OIDC_WORKSPACE_CLAIM_NAME` claim from the OIDC token (default claim: `workspace`)
3. **Auto-provisioning**: Detected workspaces are created if they don't exist, and a user with no other permission there is assigned `OIDC_WORKSPACE_DEFAULT_PERMISSION` (default: `NO_PERMISSIONS`, which assigns nothing)

A name is created only if it is made of lowercase letters, digits and hyphens (MLflow's own check
lets a trailing newline through, so `default\n` would otherwise list like `default`) and passes the
checks MLflow's own create endpoint runs, including an available artifact root. One login creates at
most `OIDC_WORKSPACE_AUTO_CREATE_LIMIT` workspaces (default `10`); the rest are created at later logins. Creation
attempts that fail count too, including one another login wins by creating the same workspace first. A name is joined as the workspace store spells it, and one login
considers at most 200 names; a name holding whitespace or a control character is never looked up. The user is assigned only to a workspace that exists or that the login has just created:
a name that is refused, a workspace provider that cannot create workspaces, or a workspace store
that fails gets no assignment, and the login still succeeds. Each creation is audited as
`workspace.provisioned` with `detail.source: workspace claim` and `detail.user`.

**The default never replaces another permission.** `OIDC_WORKSPACE_DEFAULT_PERMISSION` is written as a
user-level grant, which by default takes precedence over a group's. So a login writes it only when the
user has no permission on the workspace from any source in `PERMISSION_SOURCE_ORDER`: their own grant,
a group's, or a pattern.

- `NO_PERMISSIONS` is never stored. Having no grant already denies access, and a stored one would keep
  overriding a group grant made later. Such a user does not appear in the workspace's member list
  until someone grants them access.
- The default is not a minimum: with `EDIT` as the default, a member whose group holds `READ` gets `READ`.
- If the user's permission cannot be read, nothing is written and the next login tries again.
- When a login creates a workspace, the enforcing [group rules](#group-rules) that map a group to it
  are applied first, to all such groups, so the first member gets the rule's permission. This also
  happens when a login recreates a workspace you deleted: remove it from the claim, or narrow the
  rule, before deleting it.
- An enforcing rule may map one of the user's groups to the workspace without its grant being there:
  the rule failed (`workspace_rule.failed` in the audit log), another request is still applying it, it
  skipped the group while the workspace was missing, or an administrator removed the grant. The default
  is then not written on a workspace this login created, and a warning is logged. It is written on an
  existing workspace, as it may be the user's only access. Save the rule again to grant it, before those users sign in.
- Removing a group's grant lets the default apply to its members at their next login. To deny a group, set it to `NO_PERMISSIONS` instead.
- A default that was already written stays, including a `NO_PERMISSIONS` written by an earlier version.
  It still overrides a group grant made later. Nothing marks it as a default, so remove the
  user's own permission on the workspace by hand to let the group's apply.

### Configuration

```bash
# Token claim containing workspace name(s)
OIDC_WORKSPACE_CLAIM_NAME=workspace

# Custom plugin for workspace detection
OIDC_WORKSPACE_DETECTION_PLUGIN=mypackage.workspace_detector

# Permission level for auto-detected workspaces
OIDC_WORKSPACE_DEFAULT_PERMISSION=READ
```

If you set `OIDC_WORKSPACE_DEFAULT_PERMISSION=EDIT`, newly auto-assigned users can modify existing resources in that workspace but cannot create new experiments or registered models until granted workspace `MANAGE`, unless
`OIDC_WORKSPACE_CREATION_PERMISSION=EDIT` is set.

## Workspace Permission Cache

To avoid repeated database lookups, workspace permissions are cached in memory:

```bash
# Maximum cache entries (default: 1024)
WORKSPACE_CACHE_MAX_SIZE=1024

# Cache TTL in seconds (default: 300 = 5 minutes)
WORKSPACE_CACHE_TTL_SECONDS=300
```

The cache is automatically flushed when:
- A workspace is created or deleted
- Workspace permissions are created, updated, or deleted via the API

In multi-replica deployments, each replica has its own cache. Permission changes may take up to `WORKSPACE_CACHE_TTL_SECONDS` to propagate to other replicas.

## Workspace Regex Permissions

Workspace permissions also support regex patterns, allowing pattern-based workspace access:

```
# Grant READ to all workspaces matching "team-*"
Pattern: ^team-.*
Permission: READ
```

Both user-level and group-level workspace regex permissions are supported through the `/api/3.0/mlflow/permissions/workspaces/regex/` endpoints. These are admin-only operations.

## Group rules

A group rule attaches groups to workspaces by the group's **name**, so onboarding a tenant is
"create the group in the identity provider" rather than "create the group, then attach it to its
workspace by hand". A rule grants a workspace group permission — the existing tenant boundary — and
never touches individual experiments or models.

```
Name:        tenants
Pattern:     ^team-(?P<ws>[a-z0-9-]+)-ds$
Permission:  EDIT
Mode:        enforce
```

With this rule, the group `team-acme-ds` gets `EDIT` on the workspace `acme`, and
`team-globex-ds` gets `EDIT` on `globex`.

### How a rule matches

- `pattern` is a Python regular expression matched with `re.fullmatch` — the **whole** group name
  must match, never a part of it. It must contain the named group `(?P<ws>...)`, whose match is the
  workspace name, and be at most 256 characters.
- It is matched against the **local** group name. A group from a provider other than `default`
  carries the provider's prefix — a partner provider's `team-acme-ds` is stored as
  `partner:team-acme-ds` — so a rule written for your own groups never matches a partner's. To
  cover a partner, write a rule for its namespace: `^partner:team-(?P<ws>[a-z0-9-]+)-ds$`.
- A group created by a provider other than `default` is only ever matched under its prefixed name.
- The workspace must already exist. A group whose workspace does not exist is skipped and reported —
  unless `WORKSPACE_RULES_AUTO_CREATE` is on, in which case an arriving group creates it
  ([below](#creating-workspaces-from-groups)). If a login's workspace claim or detection plugin
  creates that workspace later, the rule is applied to the skipped group then.
- The shared `default` workspace is never granted by a rule, whatever the pattern matches. Grant it
  by hand.

Whoever can create a group whose name matches a rule gets the rule's permission — in your identity
provider, that may be more people than you think. With `OIDC_WORKSPACE_CREATION_PERMISSION=EDIT`, a
rule's `EDIT` also lets them create resources there. Keep patterns narrow (anchor the workspace part to
the names you expect, e.g. `(?P<ws>acme|globex)`), and prefer a low permission. Patterns run on
every login that creates a group; avoid nested quantifiers such as `(a+)+`, which can take very long
on a long group name.

### What a rule may grant

- `READ`, `USE` or `EDIT` by default. The ceiling is `WORKSPACE_RULES_MAX_PERMISSION`; `MANAGE`
  is possible only when an operator raises it to `MANAGE`, and the server warns at startup when it
  is. The ceiling is checked when a rule is saved **and** when it is applied. After lowering it,
  restart the server: at startup, every grant held by a rule above the new ceiling is removed
  (audited as `permission.deprovisioned` by `system:workspace-rules-ceiling`); the rule stays and
  reports `skip` until you lower its permission.
- `NO_PERMISSIONS` is not a rule permission, and a rule never makes anyone an administrator.

### Who owns a grant

Every grant a rule creates records the rule (`rule_id`); a grant made by hand has none. A rule only
ever creates, changes or removes its **own** grants:

- If a manual grant already exists for the same group and workspace, the rule leaves it alone and
  reports `skip: manual grant` — whether the manual grant is higher or lower than the rule's.
- Editing a rule's grant through the workspace-permission API makes it a manual grant: no rule
  changes or removes it again. `GET /api/3.0/mlflow/permissions/workspaces/{workspace}/groups`
  shows each grant's `rule_id` (`null` for manual).
- Deleting a rule's grant by hand does not stop the rule: the next backfill grants it again. To stop
  a rule granting one group, narrow the pattern, or give the group a manual grant.

When several rules match the same group and workspace, the rule with the **lowest id** wins and the
others report `shadowed`. Only enabled `enforce` rules compete; a `report` rule never shadows one.
No rule ever writes another rule's grant: when a lower-id rule starts enforcing while a higher-id one
holds a group it wins, the higher-id rule releases its grant and the winner grants its own. When
the winner is deleted, disabled or switched to `report`, the rule it shadowed takes the group over
the same way.

### When rules run

| Event | What happens |
|---|---|
| A group arrives — SCIM `POST /Groups`, admin `POST .../permissions/groups`, or a login that creates groups | Every enabled `enforce` rule is applied to the groups that arrived, and only those. With `WORKSPACE_RULES_AUTO_CREATE`, this is also the only event on which a rule creates a missing workspace; a new user's first bearer-token request, with `OIDC_PROVISION_ON_BEARER_AUTH` on, counts as an arrival. |
| A login's workspace claim or detection plugin creates a workspace | Every enabled `enforce` rule is applied to all the groups it maps to that workspace, and to no other group. |
| A rule is created, updated or enabled | The rule is backfilled over every existing group: it grants what it matches and removes the grants it holds that it no longer matches. |
| A rule is deleted, disabled or switched to `report` | Only that rule's grants are removed; the other enforcing rules are then applied to the groups that lost one. |
| A rule is only renamed | Nothing: no grant changes. |
| A rule is saved again with a grant field, even unchanged | Backfilled, as on update — the way to retry after a failed backfill. |

If MLflow's workspace store cannot be reached, a rule writes nothing — it never reads an outage as
"the workspace does not exist", which would remove its grants. A rule saved during an outage is
saved; its response carries an `error`, and saving it again with any of its pattern, permission,
mode or enabled — even unchanged — retries. Groups that arrive any other
way are picked up by the next backfill. A rule failing on arrival is logged and audited (`workspace_rule.failed`) and never fails
the login or the SCIM request that brought the group.

### Creating workspaces from groups

> **The rule pattern becomes the access control.** With this on, whoever can create a group whose
> name matches an enforcing rule can create a workspace, not only join one. Use a prefix that only
> groups an administrator creates carry, and that your login and administrators' groups
> (`OIDC_GROUP_NAME`, `OIDC_ADMIN_GROUP_NAME`) do not share — `workspace-` below, never `mlflow-`,
> which would make workspaces `users` and `admins`. The server logs a warning at startup.

By default a rule only attaches a group to a workspace that **already exists**, so onboarding a
tenant is two steps. Set `WORKSPACE_RULES_AUTO_CREATE=true` and it is one: creating the group in your
identity provider creates the workspace and grants the group on it. With the rule

```
Pattern:     ^workspace-(?P<ws>[a-z0-9-]+)$
Permission:  EDIT
Mode:        enforce
```

the group `workspace-newco` arriving over SCIM creates the workspace `newco` and gives the group
`EDIT` on it. The setting applies to every enforcing rule.

- **Only an arrival creates**: a SCIM group create, the admin create-group endpoint, a login that
  brings a new group, or — with `OIDC_PROVISION_ON_BEARER_AUTH` — a new user's first bearer-token
  request. Saving, enabling, previewing, disabling or deleting a rule creates nothing, so a broad
  rule cannot mass-create workspaces; those groups' workspaces stay missing until you create them.
- **At most `WORKSPACE_RULES_AUTO_CREATE_LIMIT` creations tried per arrival** (default `10`; `0`
  creates none). A failed creation counts too. Rules run in id order and groups in name order, so a
  login whose groups claim names more new workspaces creates those first in that order and reports the rest as
  `skip: WORKSPACE_RULES_AUTO_CREATE_LIMIT reached for this arrival`, with a warning in the log.
  Those groups do not arrive again, so nothing retries them unless a login's workspace claim creates
  the workspace: create their workspaces and save the rule again to grant them. The same goes for a name that was refused.
- **Only where the rule would grant.** A shadowed rule, a rule above `WORKSPACE_RULES_MAX_PERMISSION`,
  a `report`-mode or disabled rule, and the `default` workspace create nothing.
- **Only plain names are created.** A name must be lowercase letters, digits and hyphens before it reaches
  MLflow — MLflow's own check lets a trailing newline through (`default\n`) — and MLflow then applies
  its own rules (2–63 characters, inner hyphens, no reserved names). A refused name is reported as
  `skip: workspace name refused`, with MLflow's error code in the log; nothing is granted and the
  directory's request still succeeds. A workspace provider that cannot create workspaces is reported
  as `skip: workspace does not exist`.
- **MLflow's create checks apply.** Creation runs what `POST /api/3.0/mlflow/workspaces` checks first,
  including that an artifact root is available: on a server started without `--default-artifact-root`
  nothing is created, and the group is reported as `skip: no artifact root for a new workspace`.
- **A workspace may be created without its grant.** Creation in MLflow and the grant in this plugin
  are two writes, and the workspace is created before the grant is decided against the database. It
  stays ungranted when that grant does not follow: MLflow's workspace store fails partway through an
  arrival (`workspace_rule.failed`), the rule is edited, disabled or deleted at that moment, or the
  group already holds a manual grant or another rule's grant there. A creation MLflow rejects for one
  name (`skip: workspace could not be created`) costs only that name; a store that is failing
  (an internal error, temporarily unavailable) fails the rule as a failed read does. Saving the rule
  again grants on whatever is left ungranted.
- **Rules never grant on a name with whitespace or a control character**, with or without this
  setting: such a name is never looked up and counts as missing. MLflow's server cannot address such a
  workspace anyway.
- **Nothing is deleted, and nobody owns it.** Deleting the group or the rule leaves the workspace.
  The group gets the rule's permission and no user gets `MANAGE`; an administrator, or someone who
  already holds `MANAGE` on it (for example through a workspace regex grant), can update or delete
  it. A deleted workspace comes back if a matching group arrives again, so narrow the rule or remove
  the group first.
- **It is audited** as `workspace.provisioned`; the grant that follows as `permission.provisioned`.

The workspace claim (`OIDC_WORKSPACE_CLAIM_NAME`) can also create a workspace at login; this setting
does not govern it.

When a login's claim (or detection plugin) creates a workspace, the enforcing rules are applied to the
groups they map to it, whether or not this setting is on. See
[Workspace Detection During Login](#workspace-detection-during-login) for how that combines with
`OIDC_WORKSPACE_DEFAULT_PERMISSION`.

### Report mode

A new rule defaults to `mode: report`: it writes nothing, and its create, update and preview
responses list what enforcing it would grant, update, keep, skip or remove. Switch it to `enforce`
once the list is what you expect. `POST /api/3.0/mlflow/workspace-rules/preview` shows the same for
a rule that is not saved yet, or — with `rule_id` — for unsaved changes to an existing rule.

### Examples

Each example shows the rule, then what it does to groups that exist or arrive. The workspaces
`acme`, `globex` and `initech` exist; `umbrella` does not.

#### One rule for every tenant

Every tenant's data-science group follows one naming convention:

```
Name:        tenant data scientists
Pattern:     ^team-(?P<ws>[a-z0-9-]+)-ds$
Permission:  EDIT
Mode:        enforce
```

| Group | Result |
|---|---|
| `team-acme-ds` | `EDIT` on `acme` |
| `team-globex-ds` | `EDIT` on `globex` |
| `team-umbrella-ds` | skip: workspace does not exist — granted automatically once the workspace is created and the rule is saved again (with [`WORKSPACE_RULES_AUTO_CREATE`](#creating-workspaces-from-groups), the group's arrival creates it instead) |
| `team-default-ds` | skip: the default workspace is never granted by a rule |
| `team-acme-ds-old` | no match — the whole name must match |
| `partner:team-acme-ds` | no match — a partner provider's group carries its prefix |

Onboarding a new tenant is now: create the workspace, create `team-<tenant>-ds` in the identity
provider. The group gets `EDIT` the moment SCIM, an admin or a member's first login brings it in.

#### Different access for different groups of a tenant

Two rules, one per suffix. They never compete, because no group matches both:

```
Name:        tenant engineers      Pattern: ^team-(?P<ws>[a-z0-9-]+)-eng$      Permission: EDIT
Name:        tenant viewers        Pattern: ^team-(?P<ws>[a-z0-9-]+)-viewers$  Permission: READ
```

`team-acme-eng` gets `EDIT` on `acme`; `team-acme-viewers` gets `READ` on `acme`. A member of both
groups gets the higher of the two, as with any group grant.

#### Only the tenants you name

A pattern that captures any name trusts whoever can create groups in the directory. To admit only
known tenants, list them in the workspace group:

```
Pattern:     ^team-(?P<ws>acme|globex)-ds$
```

`team-acme-ds` and `team-globex-ds` match; `team-initech-ds` does not, even though `initech` exists.
Add a tenant by editing the pattern — saving it backfills the new tenant's group.

#### A partner identity provider

Groups from a provider other than `default` are stored as `<provider-id>:<name>`. A rule for them
names that prefix, so it can never match your own groups, and yours never match theirs:

```
Name:        partner analysts
Pattern:     ^partner:analysts-(?P<ws>[a-z0-9-]+)$
Permission:  READ
```

`partner:analysts-acme` gets `READ` on `acme`. A group called `analysts-acme` from your own provider
does not match this rule.

#### Overlapping rules

```
Rule 1   Pattern: ^team-(?P<ws>[a-z0-9-]+)-ds$            Permission: READ
Rule 2   Pattern: ^team-(?P<ws>[a-z0-9-]+)-(ds|ml)$       Permission: EDIT
```

| Group | Result |
|---|---|
| `team-acme-ds` | `READ` from rule 1; rule 2 reports `shadowed` (the lowest id wins) |
| `team-acme-ml` | `EDIT` from rule 2 — rule 1 does not match it |

Delete or disable rule 1 and rule 2 takes `team-acme-ds` over with `EDIT`. To give one group more
than a broad rule does, a narrower rule is not enough when the broad one is older — give that group
a manual grant instead, which no rule ever overrides.

#### A single group

The rule builder in the admin UI writes this for one group and its workspace:

```
Pattern:     ^team-(?P<ws>acme)-ds$
```

It matches `team-acme-ds` and nothing else. The workspace part is still a named group, because a rule
always takes the workspace from the group's name.

#### What a rule cannot do

| You want | Why a rule cannot | Instead |
|---|---|---|
| `data-scientists` → `acme` | The group name does not contain the workspace name, so there is nothing for `(?P<ws>...)` to capture | Grant the group on the workspace's page |
| Anyone → the `default` workspace | Rules never grant it | Grant it by hand |
| A workspace created on demand | Rules do not create workspaces unless `WORKSPACE_RULES_AUTO_CREATE` is on, and then only when a group arrives | Create the workspace; save the rule again to backfill — or turn the setting on ([above](#creating-workspaces-from-groups)) |
| `MANAGE` | Above the default ceiling | Raise `WORKSPACE_RULES_MAX_PERMISSION` — and read the startup warning |

#### Rolling a rule out through the API

Create it in `report` mode, read what it would do, then enforce it:

```bash
MLFLOW=https://mlflow.example.com
AUTH="-u admin@example.com:$ADMIN_TOKEN"

# 1. Create in report mode (the default): nothing is written, the response lists the plan.
curl $AUTH -X POST "$MLFLOW/api/3.0/mlflow/workspace-rules" \
  -H "Content-Type: application/json" \
  -d '{"name": "tenant data scientists", "pattern": "^team-(?P<ws>[a-z0-9-]+)-ds$", "permission": "EDIT"}'

# 2. Preview it again later, against the groups that exist by then.
curl $AUTH "$MLFLOW/api/3.0/mlflow/workspace-rules/1/preview"

# 3. Enforce it: the response lists every grant written.
curl $AUTH -X PATCH "$MLFLOW/api/3.0/mlflow/workspace-rules/1" \
  -H "Content-Type: application/json" -d '{"mode": "enforce"}'
```

A plan line looks like
`{"action": "grant", "group": "team-acme-ds", "workspace": "acme", "permission": "EDIT", "applied": true, ...}`;
see the [API reference](api-reference#workspace-group-rules-admin-only) for every field.

### Audit

| Event | When |
|---|---|
| `workspace_rule.create` / `.update` / `.delete` | An administrator changes a rule |
| `permission.provisioned` | A rule created or changed a grant; `detail` holds `rule_id`, `workspace`, `group`, `permission` (and `previous` for a change) |
| `permission.deprovisioned` | A rule removed one of its grants |
| `workspace.provisioned` | `WORKSPACE_RULES_AUTO_CREATE` created a workspace for an arriving group; `resource_id` is the workspace |
| `workspace_rule.skipped` | An enforcing rule left a group alone; `detail.reason` says why (`manual grant`, `workspace does not exist`, `held by rule N`, a shadowing rule, the ceiling, the `default` workspace) |
| `workspace_rule.failed` | A rule could not run for groups that arrived, or a saved rule's backfill failed (`detail.operation: backfill`) |

The actor is the administrator for rule changes and backfills, and the source that brought the
group for arrivals (`scim`, `oidc:<provider>`, `saml:<provider>`, or the admin's username).

Everything here is inert, and the API answers `404`, unless `MLFLOW_ENABLE_WORKSPACES=true`. Rule
management is admin-only.

## API Reference

### Workspace CRUD (MLflow Native)

Workspace lifecycle is handled by MLflow's native workspace API. The auth plugin enforces permission checks via `before_request` / `after_request` hooks.

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| POST | `/api/3.0/mlflow/workspaces` | Admin, or [a user allowed to](#who-can-create-a-workspace) | Create workspace |
| GET | `/api/3.0/mlflow/workspaces` | Authenticated | List workspaces (filtered by permission) |
| GET | `/api/3.0/mlflow/workspaces/{workspace_name}` | Workspace READ | Get workspace details |
| PATCH | `/api/3.0/mlflow/workspaces/{workspace_name}` | Workspace MANAGE; admin for [storage settings](#where-a-workspace-stores-its-data) | Update workspace |
| DELETE | `/api/3.0/mlflow/workspaces/{workspace_name}` | Workspace MANAGE | Delete workspace |

### Workspace Permissions

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/3.0/mlflow/permissions/workspaces/{workspace}/users` | Workspace READ (MANAGE with [`RESTRICT_USER_AND_GROUP_LISTING`](permissions#restricting-user-and-group-listing)) | List user permissions |
| POST | `/api/3.0/mlflow/permissions/workspaces/{workspace}/users` | Workspace MANAGE | Create user permission |
| PATCH | `/api/3.0/mlflow/permissions/workspaces/{workspace}/users/{username}` | Workspace MANAGE | Update user permission |
| DELETE | `/api/3.0/mlflow/permissions/workspaces/{workspace}/users/{username}` | Workspace MANAGE | Delete user permission |
| GET | `/api/3.0/mlflow/permissions/workspaces/{workspace}/groups` | Workspace READ (MANAGE with [`RESTRICT_USER_AND_GROUP_LISTING`](permissions#restricting-user-and-group-listing)) | List group permissions |
| POST | `/api/3.0/mlflow/permissions/workspaces/{workspace}/groups` | Workspace MANAGE | Create group permission |
| PATCH | `/api/3.0/mlflow/permissions/workspaces/{workspace}/groups/{group_name}` | Workspace MANAGE | Update group permission |
| DELETE | `/api/3.0/mlflow/permissions/workspaces/{workspace}/groups/{group_name}` | Workspace MANAGE | Delete group permission |

A group name may contain `/` (Keycloak sends full group paths such as `/data-science`). Send it
percent-encoded as one path segment — `/groups/%2Fdata-science` — an unencoded `/` separates path
segments and does not reach the group. A reverse proxy in front of the server must pass the path
on as sent: one that decodes `%2F` (for example nginx `proxy_pass` with a URI part) turns it back
into a separator.

### Workspace Regex Permissions (Admin Only)

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/api/3.0/mlflow/permissions/workspaces/regex/user` | Create user regex permission |
| GET | `/api/3.0/mlflow/permissions/workspaces/regex/user` | List user regex permissions |
| PATCH | `/api/3.0/mlflow/permissions/workspaces/regex/user/{id}` | Update user regex permission |
| DELETE | `/api/3.0/mlflow/permissions/workspaces/regex/user/{id}` | Delete user regex permission |
| POST | `/api/3.0/mlflow/permissions/workspaces/regex/group` | Create group regex permission |
| GET | `/api/3.0/mlflow/permissions/workspaces/regex/group` | List group regex permissions |
| PATCH | `/api/3.0/mlflow/permissions/workspaces/regex/group/{id}` | Update group regex permission |
| DELETE | `/api/3.0/mlflow/permissions/workspaces/regex/group/{id}` | Delete group regex permission |

### Workspace Group Rules (Admin Only)

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/3.0/mlflow/workspace-rules` | List rules and the permission ceiling |
| POST | `/api/3.0/mlflow/workspace-rules` | Create a rule and backfill it |
| POST | `/api/3.0/mlflow/workspace-rules/preview` | Preview an unsaved rule |
| GET | `/api/3.0/mlflow/workspace-rules/{id}` | Get a rule |
| PATCH | `/api/3.0/mlflow/workspace-rules/{id}` | Update a rule and reconcile its grants |
| DELETE | `/api/3.0/mlflow/workspace-rules/{id}` | Delete a rule and its grants |
| GET | `/api/3.0/mlflow/workspace-rules/{id}/preview` | Preview a rule against current groups |

See the full [API Reference](api-reference) for request/response schemas.

## Limitations and non-goals

These are deliberate exclusions, not gaps. They are listed so you can plan around them rather
than discover them.

| Not supported | Why |
|---|---|
| Workspace hierarchy / nesting | MLflow's workspace model is flat. Nesting would make permission resolution exponentially more complex for a case MLflow itself does not represent. |
| Moving a resource between workspaces | Not supported by MLflow — an experiment or model must be recreated in the target workspace. |
| Per-workspace redefinition of RBAC levels | `READ` / `USE` / `EDIT` / `MANAGE` mean the same thing everywhere. Per-workspace semantics would make a permission audit unreadable. |
| Per-workspace artifact store management in the UI | An MLflow core responsibility. An administrator sets `default_artifact_root` when creating or updating a workspace. |
| Workspace templates | Set up each workspace explicitly, or script it against the API. |
| Workspace usage analytics | Not an authorization concern — use MLflow's own UI. |
| Cross-instance workspace federation | This plugin secures a single MLflow instance. |

Workspace CRUD always proxies through the MLflow API rather than writing to MLflow's store
directly, so MLflow's own validation and constraints continue to apply.
