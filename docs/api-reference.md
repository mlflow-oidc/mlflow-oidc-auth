---
title: "API reference"
description: "The REST API: authentication, users, groups, permissions, workspaces, roles, SCIM tokens, webhooks, trash and health endpoints."
---

The plugin exposes ~205 REST API endpoints for authentication, permission management, workspace management, webhooks, and trash operations. This reference covers the plugin's own endpoints — MLflow's native tracking/registry API is not documented here (see [MLflow docs](https://mlflow.org/docs/latest/rest-api.html)).

## Authentication

All endpoints except health probes, login/callback, and static files require authentication. The plugin supports three authentication methods. Exactly one is used per request,
chosen by what the request carries — a bad Basic or Bearer header does not fall through
to a valid session:

1. **Basic Auth**: `Authorization: Basic base64(username:password)` — the password is one of the user's named access tokens (see [Access tokens](#access-tokens))
2. **JWT Bearer Token**: `Authorization: Bearer <jwt_token>`
3. **Session Cookie**: Set automatically after OIDC login

When workspaces are enabled, include the `X-MLFLOW-WORKSPACE` header to specify the active workspace.

With workspaces enabled, the permission APIs for registered models, prompts, AI Gateway resources
MCP servers and skills read and write the grants of the workspace the request names — the `default`
workspace when it names none — and pattern-permission responses carry a `workspace` field: the
workspace a pattern applies in, or `*` for every workspace. A pattern created with a workspace named
applies only there. See [Workspaces](workspaces.md#grants-on-models-prompts-and-gateway-resources).

## Permission Levels

Request/response bodies reference these permission values:

| Value | Description |
|-------|-------------|
| `READ` | Read-only access |
| `USE` | Read + use (e.g., invoke endpoints) |
| `EDIT` | Read + use + update |
| `MANAGE` | Full control including delete and permission management |
| `NO_PERMISSIONS` | Explicit denial |

---

## Pagination and search

Most list endpoints accept three **opt-in** query parameters. Without them an endpoint behaves
exactly as before — same full list, same order, same body, no extra header — so existing clients
are unaffected.

| Parameter | Type | Default | Meaning |
|-----------|------|---------|---------|
| `limit` | integer, 1–500 | absent | Page size. Absent returns the full list. |
| `offset` | integer, ≥ 0 | `0` | Items to skip. Ignored without `limit`. |
| `search` | string, ≤ 256 chars | absent | Case-insensitive substring match on the item's name (the field listed below). Works with or without `limit`; an empty value is ignored. |

Out-of-range values (`limit=0`, `limit=501`, `offset=-1`, non-integers) are rejected with `422`.

When `limit` or `search` is given:

- Items are ordered by their name, case-insensitively, then by id where the resource has one, and
  only then sliced, so pages are stable across requests.
- The body keeps the endpoint's usual shape — a bare array stays a bare array, `{"tokens": [...]}`
  stays that object — but holds only the requested page. An `offset` past the end returns an
  empty page.
- The `X-Total-Count` response header holds the number of matching items before slicing.

Pagination and search run **after** authorization filtering. For a non-admin, `X-Total-Count`
counts only the resources that caller may see, never the ones hidden from them.

| Endpoint | Searched field |
|----------|----------------|
| `GET /api/2.0/mlflow/permissions/experiments` | `name` (tie-break: `id`) |
| `GET /api/2.0/mlflow/permissions/registered-models` | `name` |
| `GET /api/2.0/mlflow/permissions/prompts` | `name` |
| `GET /api/2.0/mlflow/permissions/gateways/endpoints` | `name` |
| `GET /api/2.0/mlflow/permissions/gateways/secrets` | `key` |
| `GET /api/2.0/mlflow/permissions/gateways/model-definitions` | `name` |
| `GET /api/2.0/mlflow/permissions/mcp-servers` | `name` |
| `GET /api/2.0/mlflow/permissions/skills` | `name` |
| `GET /api/2.0/mlflow/permissions/groups` | the group name (`string[]`) |
| `GET /api/2.0/mlflow/permissions/groups/details` | `group_name` |
| `GET /api/2.0/mlflow/users` (also with `service=true`) | the username (`string[]`) |
| `GET /api/2.0/mlflow/users/names` (also with `service=true`) | the display name and username |
| `GET /api/2.0/mlflow/users/details` | `username` |
| `GET /api/2.0/mlflow/users/current/tokens`, `GET /api/2.0/mlflow/users/{username}/tokens` | token `name` (tie-break: `id`) |
| `GET /oidc/trash/experiments` | `name` (tie-break: `experiment_id`) |
| `GET /oidc/trash/runs` | `run_name` (tie-break: `run_id`) |
| `GET /api/2.0/mlflow/scim/tokens` | `name` (tie-break: `id`) |
| `GET /oidc/webhook` | `name` (tie-break: `webhook_id`) |

`GET /oidc/webhook` also keeps MLflow's own `max_results` / `page_token` paging. When `limit` or
`search` is given, the plugin reads every webhook (up to 100 MLflow pages of 1,000), ignores
`max_results` / `page_token`, and returns `next_page_token: null` — `limit` wins.

Per-resource permission tables (`.../{id}/users`, `.../{id}/groups`), the MLflow workspace list,
SCIM activity (which has its own cursor) and the `/scim/v2` protocol endpoints are not paged this
way.

---

## Auth Endpoints

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/providers` | Public | List the interactive identity providers for a sign-in page |
| GET | `/login` | Public | Start sign-in with the `default` provider (302 to the IdP) |
| GET | `/login/{provider_id}` | Public | Start sign-in with a named provider; 404 for an unknown or non-interactive provider |
| GET | `/callback` | Public | OIDC authorization response for the `default` provider |
| GET | `/callback/{provider_id}` | Public | OIDC authorization response for a named provider |
| POST | `/callback/{provider_id}` | Public | SAML assertion consumer service (form fields `SAMLResponse`, `RelayState`) |
| GET | `/saml/metadata/{provider_id}` | Public | SAML service-provider metadata XML to register at the IdP |
| GET | `/slo/{provider_id}` | Public | SAML single logout (HTTP-Redirect binding; GET only) |
| GET | `/logout` | Authenticated | Clear the session and redirect to the provider's logout |
| GET | `/auth/status` | Authenticated | Return the current authentication status |

`/login` and `/login/{provider_id}` accept `?next=` — a same-origin relative path to
return to after sign-in; anything else is silently dropped. The callback validates the
single-use `state`, the RFC 9207 `iss` when present, and exchanges the code at that
provider's token endpoint; see [OIDC authentication](oidc.md#how-a-login-works).
`/slo/{provider_id}` is public but message-bound: an IdP-initiated logout request must be
IdP-signed, and a response completes an SP-initiated logout. See
[SAML authentication](saml-auth.md#single-logout).

**`GET /providers` response** (interactive providers only, `Cache-Control: no-store`):

```json
{
  "providers": [
    {"id": "keycloak", "display_name": "Keycloak", "type": "oidc", "login_url": "/login/keycloak"}
  ]
}
```

**`GET /auth/status` response** — `provider` is the provider's display name, `null` when
unauthenticated:

```json
{
  "authenticated": true,
  "username": "alice@example.com",
  "provider": "Login with OIDC"
}
```

### Issue detection schedules

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/3.0/mlflow/issue-detection-schedules` | Admin | List issue-detection schedules and their guard state |
| POST | `/api/3.0/mlflow/issue-detection-schedules/check` | Admin | Run the schedule guard sweep now |

The check takes no body. It pauses schedules whose recorded writer may no longer write
them, audits the run, and answers
`{"checked": 3, "paused": [{"experiment_id": "…", "workspace": "…", "reason": "…"}], "failed": ["…"]}`.
The same routes answer under the `/ajax-api/3.0/…` alias. See
[Configuration](configuration.md#issue-detection-mlflow-318) for the feature settings.

---

## Health Endpoints

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/health` | Public | Basic health check |
| GET | `/health/live` | Public | Liveness probe |
| GET | `/health/ready` | Public | Readiness probe (OIDC configured + database reachable) |
| GET | `/health/startup` | Public | Startup probe (checks OIDC initialization) |

**`GET /health/ready` response (200):**
```json
{
  "status": "ready",
  "checks": {
    "oidc": "ok",
    "database": "ok"
  }
}
```

---

## User Management

Base path: `/api/2.0/mlflow/users`

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/users` | Authenticated | List users. Query param `service=true` to include service accounts |
| GET | `/api/2.0/mlflow/users/names` | Authenticated | The same users as `GET /api/2.0/mlflow/users`, as `{"username", "display_name"}` objects. As with that list, every signed-in user sees everyone unless `RESTRICT_USER_AND_GROUP_LISTING` is on. Query param `service=true` for service accounts |
| POST | `/api/2.0/mlflow/users` | Admin | Create a new user. A service account (`"is_service_account": true`) is internal unless `"service_account_source"` names an OIDC provider; `"subject"` binds that provider's subject now |
| DELETE | `/api/2.0/mlflow/users` | Admin | Delete a user |
| GET | `/api/2.0/mlflow/users/current` | Authenticated | Get current user's profile |
| GET | `/api/2.0/mlflow/users/{username}` | Admin | Get a specific user's profile |
| GET | `/api/2.0/mlflow/users/current/tokens` | Authenticated | List the caller's access tokens |
| POST | `/api/2.0/mlflow/users/current/tokens` | Session or IdP bearer token | Create a named access token for the caller |
| DELETE | `/api/2.0/mlflow/users/current/tokens/{token_id}` | Authenticated | Delete one of the caller's access tokens |
| GET | `/api/2.0/mlflow/users/service-account-sources` | Admin | The sources a service account can sign in through: `internal` and each OIDC provider |
| PUT | `/api/2.0/mlflow/users/{username}/service-account-source` | Admin | Set how a service account signs in: `{"source": "internal"}` or `{"source": "<provider-id>", "subject": "<optional sub>"}`. Becoming external revokes its access tokens |
| GET | `/api/2.0/mlflow/users/{username}/identities` | Admin | List the `(provider, subject)` identities bound to a user |
| DELETE | `/api/2.0/mlflow/users/{username}/identities?provider_id=…&subject=…` | Admin | Unbind one identity (the subject goes in the query: it may contain `/`), so a changed subject can be bound again |
| GET | `/api/2.0/mlflow/users/{username}/tokens` | Admin | List a user's or service account's access tokens |
| POST | `/api/2.0/mlflow/users/{username}/tokens` | Admin, session or IdP bearer token | Create a named access token for a user or service account |
| DELETE | `/api/2.0/mlflow/users/{username}/tokens/{token_id}` | Admin | Delete one of a user's access tokens |
| DELETE | `/api/2.0/mlflow/users/{username}/tokens` | Admin | Revoke every access token of a user |
| PATCH | `/api/2.0/mlflow/users/access-token` | Session or IdP bearer token | Issue a new `default` access token, replacing the previous one |

**`POST /api/2.0/mlflow/users` request:**
```json
{
  "username": "alice@example.com",
  "display_name": "Alice",
  "is_admin": false
}
```

**`GET /api/2.0/mlflow/users/current` response:**
```json
{
  "username": "alice@example.com",
  "display_name": "Alice",
  "is_admin": false,
  "groups": ["mlflow-users", "data-team"],
  "experiment_permissions": [...],
  "registered_model_permissions": [...]
}
```

`password_expiration` is no longer part of this response, or of `GET /{username}` — see
[Access tokens](#access-tokens).

### Access tokens

Access tokens are for people using the MLflow client outside the browser — a laptop, a notebook,
an exploratory script. Automation should authenticate with a workload identity (a Kubernetes
service-account token or an IdP client-credentials / workload-identity token) instead; see
[Programmatic access](programmatic-access.md) for which credential fits which use.

Each user (and service account) can hold up to 20 unexpired named access tokens. A token is used
as the password of HTTP basic auth (`username:token`) — for example `MLFLOW_TRACKING_USERNAME` /
`MLFLOW_TRACKING_PASSWORD`. A token looks like `mlf_3f9a0c1b_<secret>`: the `mlf_<prefix>_` part is
not secret and is shown in listings to tell tokens apart; only a hash of the whole value is stored,
and the plaintext is returned exactly once, at creation. Every token must expire, at most one year
(366 days) from creation, and names are unique per user (255 characters max, case-sensitive as
stored).

Issuing a token — any endpoint that returns a new one, including `PATCH /access-token` — requires
a signed-in session or a bearer token from an interactive IdP (a client-credentials token from
that IdP included). A request authenticated with a personal access token, or with a bearer token
from a non-interactive provider (a Kubernetes service
account, a provider configured `interactive: false`), gets `403`: a leaked or short-lived
credential cannot mint a year-long replacement. Listing and deleting tokens works with
any credential.

**`GET /api/2.0/mlflow/users/current/tokens` response** (own tokens; `/{username}/tokens` for an admin
listing another user's, same shape). Expired tokens are included; neither ever contains a secret:
```json
{
  "tokens": [
    {
      "id": 7,
      "name": "laptop",
      "token_prefix": "3f9a0c1b",
      "created_at": "2026-09-28T10:00:00+00:00",
      "created_by": "alice@example.com",
      "expires_at": "2027-01-01T00:00:00+00:00",
      "last_used_at": null,
      "active": true
    }
  ]
}
```

**`POST /api/2.0/mlflow/users/current/tokens` request** (`/{username}/tokens` for an admin issuing one for
another user or a service account):
```json
{
  "name": "laptop",
  "expiration": "2027-01-01T00:00:00Z"
}
```

**response (`201`)** — the same object as above, plus the plaintext:
```json
{
  "id": 7,
  "name": "laptop",
  "token_prefix": "3f9a0c1b",
  "created_at": "2026-09-28T10:00:00+00:00",
  "created_by": "alice@example.com",
  "expires_at": "2027-01-01T00:00:00+00:00",
  "last_used_at": null,
  "active": true,
  "token": "mlf_3f9a0c1b_<secret>"
}
```

`400` for a bad name or expiration, `403` when not an interactive sign-in (see above) or, on
`/{username}/tokens`, not an admin, `404` for an unknown user, `409` for a duplicate name, at the
20-token cap, or for a deactivated user, `422` for a missing field. Issuing a token also deletes the
user's expired tokens, which frees their names.

`DELETE /api/2.0/mlflow/users/current/tokens/{token_id}` (own) or `/{username}/tokens/{token_id}` (admin)
returns `{"deleted": 1}`; `404` if it is not that user's token — another user's token id reads
exactly like one that does not exist. `DELETE /api/2.0/mlflow/users/{username}/tokens` (admin,
revoke all) returns `{"revoked": <count>}`.

**`PATCH /api/2.0/mlflow/users/access-token` request** (all fields optional):
```json
{"username": "alice@example.com", "expiration": "2027-01-01T00:00:00Z"}
```

Issues a token named `default`, deleting the previous `default` token in the same transaction;
the user's other named tokens are untouched. `username` for another user is admin-only. An
omitted `expiration` now means one year from now (previously: never expires). `400` for a bad
expiration, `403` when not an interactive sign-in or for a non-admin naming another user, `404` for
an unknown user, `409` at the cap or for a deactivated user. Response:
```json
{"token": "mlf_...", "expires_at": "2027-01-01T00:00:00+00:00", "message": "Token for alice@example.com has been created"}
```

Token issuance and deletion are audited; no event ever carries a secret. `detail` per event:

| Event | When | `detail` |
|-------|------|----------|
| `user.token_create` | `POST .../tokens` | `token_id`, `token_prefix`, `name`, `expiration` |
| `user.token_rotate` | `PATCH /access-token` | `token_id`, `token_prefix`, `name`, `expiration`, `expiration_defaulted`, `replaced` |
| `user.token_delete` | `DELETE .../tokens/{token_id}` | `token_id`, `token_prefix`, `name` |
| `user.tokens_revoked` | `DELETE /{username}/tokens` | `tokens` (count), `reason: "admin_revoke_all"` |

**Upgrading.** Migration `f6a7b8c9d0e1` carries each user's existing unexpired secret over as a
token named `default` with no prefix; it keeps working unchanged, and a secret that never expired
is given an expiry one year from the upgrade. Before this release every user was created with a
random secret nobody was shown, and it cannot be told apart from one a person was issued, so
almost every user will see a `default` token labelled "Carried over" in the Tokens tab. It is
harmless — nobody knows it — and can be deleted. Breaking changes:

- `PATCH /access-token` now requires a signed-in session or an interactive IdP bearer token
  (`403` with basic auth or a workload token), so automation can no longer rotate its own token.
- Every token now expires (at most one year); a previously non-expiring secret gets a one-year
  expiry at upgrade.
- `password_expiration` is no longer returned from `GET /users/current` or `GET /users/{username}`.
- Deactivating a user now deletes all of their access tokens, rather than replacing the single
  secret with an undisclosed expired one.

---

## Effective Permission

What a user may do on one resource, and what decided it. The answer comes from the same code that
authorizes requests, so it is the one a request would get.

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/permissions/effective` | Authenticated; admin to ask about another user | Get a user's effective permission on a resource |

| Query parameter | Meaning |
|-----------------|---------|
| `resource_type` | `experiment`, `registered_model`, `prompt`, `scorer`, `gateway_endpoint`, `gateway_secret`, `gateway_model_definition`, `mcp_server`, `skill` or `workspace` |
| `resource_id` | The experiment ID for experiments and scorers, otherwise the resource's name (`@<organization>/<name>` for a skill in an organization) |
| `scorer_name` | The scorer's name; required for `scorer`, refused for anything else |
| `username` | The user to ask about; the caller when omitted. Only administrators may name someone else |

With workspaces enabled, the answer is the one a request with the same `X-MLFLOW-WORKSPACE` header, or
without one, would get.

```json
{
  "username": "alice@example.com",
  "resource_type": "registered_model",
  "resource_id": "churn",
  "scorer_name": null,
  "permission": "EDIT",
  "traces_permission": null,
  "source": "group-regex",
  "groups": ["data-science"],
  "pattern": "^churn",
  "role": null,
  "inherited_from_experiment": false,
  "workspace": null,
  "workspace_source": null
}
```

- `traces_permission` is what the user may do with an experiment's traces, after any
  [trace limit](resource-permissions.md#limiting-access-to-traces). It is `null` for every other resource.
- `source` is `user`, `group`, `regex`, `group-regex`, `workspace` (no grant on the resource itself, so
  the user's permission on `workspace` applies), `default` (`DEFAULT_MLFLOW_PERMISSION`), `admin`
  (administrators are not restricted by grants) or `deactivated` (the user cannot sign in).
- For a `workspace` source, `workspace_source` says what decided the permission on that workspace, and
  `groups` and `pattern` describe that grant.
- `groups` lists every group of the user holding the deciding grant. For `group-regex` it is the one group
  whose pattern decided, even when another group has an equal pattern.
- `pattern` is shown to users for their own patterns. The text of a group's pattern can name other tenants,
  so only administrators see it.
- `role` names the role that holds the deciding pattern, and `pattern` is then the role's. Only administrators
  see either; it is `null` for a pattern granted directly.
- `inherited_from_experiment` is true for a scorer without a grant of its own; the rest of the answer
  then describes its experiment's permission.
- For an MCP server the permission also follows the [registry's own rules](resource-permissions.md#mcp-server-registry): at most
  `USE` when nobody manages the server and the user has no grant on it, and `READ` for everyone without
  a grant when workspaces are disabled.
- `groups` and `pattern` are looked up after the decision. They are empty when the grant changed in
  between, or while a cached decision is older than the grant (`PERMISSION_CACHE_TTL_SECONDS`).

A caller who is not an administrator gets the same answer, `NO_PERMISSIONS` without a source, for a
resource that does not exist and for one they cannot read. An administrator sees what denied access, and
gets an answer for a name nothing uses too: what a resource of that name would be judged by.

---

## Resource Permission Listing

These endpoints list resources with their permission summaries. Used by the admin UI for the permission management views.

### Experiments

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/permissions/experiments` | Authenticated | List experiments with permission summary |
| GET | `/api/2.0/mlflow/permissions/experiments/{id}/users` | Experiment MANAGE | List user permissions for an experiment |
| GET | `/api/2.0/mlflow/permissions/experiments/{id}/groups` | Experiment MANAGE | List group permissions for an experiment |

### Registered Models

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/permissions/registered-models` | Authenticated | List models with permission summary |
| GET | `/api/2.0/mlflow/permissions/registered-models/{name}/users` | Model MANAGE | List user permissions for a model |
| GET | `/api/2.0/mlflow/permissions/registered-models/{name}/groups` | Model MANAGE | List group permissions for a model |

### Prompts

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/permissions/prompts` | Authenticated | List prompts with permission summary |
| GET | `/api/2.0/mlflow/permissions/prompts/{name}/users` | Prompt MANAGE | List user permissions for a prompt |
| GET | `/api/2.0/mlflow/permissions/prompts/{name}/groups` | Prompt MANAGE | List group permissions for a prompt |

### Scorers

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/3.0/mlflow/permissions/scorers/{experiment_id}` | Authenticated | List scorers for an experiment |
| GET | `/api/3.0/mlflow/permissions/scorers/{experiment_id}/{name}/users` | Scorer MANAGE | List user permissions |
| GET | `/api/3.0/mlflow/permissions/scorers/{experiment_id}/{name}/groups` | Scorer MANAGE | List group permissions |

### Gateway Endpoints

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/permissions/gateways/endpoints` | Authenticated | List gateway endpoints |
| GET | `/api/2.0/mlflow/permissions/gateways/endpoints/{name}/users` | Endpoint MANAGE | List user permissions |
| GET | `/api/2.0/mlflow/permissions/gateways/endpoints/{name}/groups` | Endpoint MANAGE | List group permissions |

### Gateway Secrets

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/permissions/gateways/secrets` | Authenticated | List gateway secrets |
| GET | `/api/2.0/mlflow/permissions/gateways/secrets/{name}/users` | Secret MANAGE | List user permissions |
| GET | `/api/2.0/mlflow/permissions/gateways/secrets/{name}/groups` | Secret MANAGE | List group permissions |

### Gateway Model Definitions

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/permissions/gateways/model-definitions` | Authenticated | List model definitions |
| GET | `/api/2.0/mlflow/permissions/gateways/model-definitions/{name}/users` | Model Def MANAGE | List user permissions |
| GET | `/api/2.0/mlflow/permissions/gateways/model-definitions/{name}/groups` | Model Def MANAGE | List group permissions |

### MCP Servers

MLflow 3.15+ MCP server registry. Names are `<namespace>/<slug>`; grants are read and written in
the request's workspace. See [Permissions → MCP Server Registry](resource-permissions.md#mcp-server-registry).

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/permissions/mcp-servers` | Authenticated | List the MCP servers the caller can manage (all for an admin) |
| GET | `/api/2.0/mlflow/permissions/mcp-servers/{name}/users` | Server MANAGE | List user permissions |
| GET | `/api/2.0/mlflow/permissions/mcp-servers/{name}/groups` | Server MANAGE | List group permissions |
| GET | `/api/2.0/mlflow/permissions/users/{username}/mcp-servers` | The user, or Admin | A user's effective permission on each MCP server of the request's workspace |
| POST / GET / PATCH / DELETE | `/api/2.0/mlflow/permissions/users/{username}/mcp-servers/{name}` | Server MANAGE | A user's grant on a server (`{"permission": "READ"}`) |
| GET | `/api/2.0/mlflow/permissions/groups/{group_name}/mcp-servers` | Admin, or server MANAGE per row | A group's grants |
| POST / GET / PATCH / DELETE | `/api/2.0/mlflow/permissions/groups/{group_name}/mcp-servers/{name}` | Server MANAGE | A group's grant on a server |

### Skills

MLflow 3.18+ skill registry. `{name}` is the skill key: `<name>`, or `@<organization>/<name>` for a
skill in an organization (URL-encode it as one segment or send it as is — both are accepted). A key
no skill could have is refused with `400`, and a grant is only created or changed on a skill that
exists (`404` otherwise). Grants are read and written in the request's workspace.
See [Permissions → Skill Registry](resource-permissions.md#skill-registry).

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/permissions/skills` | Authenticated | List the skills the caller can manage (all for an admin) |
| GET | `/api/2.0/mlflow/permissions/skills/{name}/users` | Skill MANAGE | List user permissions |
| GET | `/api/2.0/mlflow/permissions/skills/{name}/groups` | Skill MANAGE | List group permissions |
| GET | `/api/2.0/mlflow/permissions/users/{username}/skills` | The user, or Admin | A user's effective permission on each skill of the request's workspace |
| POST / GET / PATCH / DELETE | `/api/2.0/mlflow/permissions/users/{username}/skills/{name}` | Skill MANAGE | A user's grant on a skill (`{"permission": "READ"}`) |
| GET | `/api/2.0/mlflow/permissions/groups/{group_name}/skills` | Admin, or skill MANAGE per row | A group's grants |
| POST / GET / PATCH / DELETE | `/api/2.0/mlflow/permissions/groups/{group_name}/skills/{name}` | Skill MANAGE | A group's grant on a skill |

---

## User Permission CRUD

Base path: `/api/2.0/mlflow/permissions/users/{username}`

These endpoints manage per-user permissions for each resource type. The pattern is identical for all resource types.

### Direct Permissions

For each resource type, the following CRUD operations are available:

| Method | Path Pattern | Auth | Purpose |
|--------|-------------|------|---------|
| GET | `/{username}/{resource-type}` | Authenticated | List all permissions for this user |
| POST | `/{username}/{resource-type}/{resource-id}` | Resource MANAGE | Grant permission |
| GET | `/{username}/{resource-type}/{resource-id}` | Resource MANAGE | Get specific permission |
| PATCH | `/{username}/{resource-type}/{resource-id}` | Resource MANAGE | Update permission |
| DELETE | `/{username}/{resource-type}/{resource-id}` | Resource MANAGE | Revoke permission |

**Resource types and paths:**

| Resource | Path Segment | Resource ID |
|----------|-------------|-------------|
| Experiments | `experiments` | `{experiment_id}` |
| Registered Models | `registered-models` | `{name}` |
| Prompts | `prompts` | `{name}` |
| Scorers | `scorers` | `{experiment_id}/{scorer_name}` |
| Gateway Endpoints | `gateways/endpoints` | `{name}` |
| Gateway Secrets | `gateways/secrets` | `{name}` |
| Gateway Model Definitions | `gateways/model-definitions` | `{name}` |
| MCP Servers | `mcp-servers` | `{name}` (`<namespace>/<slug>`; no regex patterns) |
| Skills | `skills` | `{name}` (`<name>` or `@<organization>/<name>`; no regex patterns) |

**Request body (POST/PATCH):**
```json
{
  "permission": "EDIT"
}
```

### Regex Pattern Permissions

For each resource type, regex pattern permissions are also available:

| Method | Path Pattern | Auth | Purpose |
|--------|-------------|------|---------|
| POST | `/{username}/{resource-type}-patterns` | Admin | Create regex pattern permission |
| GET | `/{username}/{resource-type}-patterns` | Authenticated | List regex pattern permissions |
| GET | `/{username}/{resource-type}-patterns/{id}` | Admin | Get specific pattern permission |
| PATCH | `/{username}/{resource-type}-patterns/{id}` | Admin | Update pattern permission |
| DELETE | `/{username}/{resource-type}-patterns/{id}` | Admin | Delete pattern permission |

**Request body (POST/PATCH):**
```json
{
  "pattern": "^prod-.*",
  "permission": "READ",
  "priority": 1
}
```

**Trace limit:** experiment grants and experiment patterns also take an optional `traces_permission`: `INHERIT`, `READ` or `NO_PERMISSIONS`. Left out, a new grant gets `INHERIT` and an existing one keeps its value. A limit together with `MANAGE` is refused with `400`. A user's experiment list shows both what results (`traces_permission`) and the limit stored in the user's own grant (`traces_limit`, `null` without one). Any other body field with `trace` in its name, `traces_limit` included, is refused with `422`: a misspelled limit would otherwise create an unlimited grant. See [Limiting access to traces](resource-permissions.md#limiting-access-to-traces).

**Pattern path segments:** `experiment-patterns`, `registered-models-patterns`, `prompts-patterns`, `scorer-patterns`, `gateways/endpoints-patterns`, `gateways/secrets-patterns`, `gateways/model-definitions-patterns`

**Total: 80 user permission endpoints** (7 resource types x 10 operations each, plus 5 each for MCP servers and skills, which have no pattern permissions)

---

## Group Permission CRUD

Base path: `/api/2.0/mlflow/permissions/groups`

### Group Listing

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/permissions/groups` | Authenticated | List all groups |
| POST | `/api/2.0/mlflow/permissions/groups` | Admin | Create a group |
| DELETE | `/api/2.0/mlflow/permissions/groups/{group_name}` | Admin | Delete a group, its memberships and every permission granted to it |
| GET | `/api/2.0/mlflow/permissions/groups/{group_name}/users` | Admin | List group members |

**`POST /api/2.0/mlflow/permissions/groups` request:**
```json
{
  "group_name": "data-team"
}
```

Groups are otherwise created from the identity provider claims when a member signs in, so a group cannot be granted permissions before its first login. Creating a group up front lifts that ordering constraint for automated provisioning. The call is idempotent: it returns `201` when the group is created and `200` when it already exists — including a group a directory (SCIM) already owns, which keeps that ownership untouched. The name is validated with the same rules as a SCIM `displayName`: stripped, non-empty, at most 255 characters, no control characters, none of `? # %`, and not `.` or `..`. A `/` is allowed (Keycloak sends group paths such as `/data-science`); in a URL, percent-encode it as `%2F` — every group route takes the name as one encoded path segment.

**`DELETE /api/2.0/mlflow/permissions/groups/{group_name}`** removes the group, every membership in it and every grant it holds (experiments, models, prompts, scorers, gateway objects, MCP servers, skills, workspaces, and the pattern grants of each), in one transaction. The body is optional: `{"admin_override": true}` is the break glass described below. It is body-only: a query parameter `admin_override` is ignored, because a break-glass flag in a URL lands in proxy and access logs and shell history. It returns `200` with `{"message": "..."}`, `404` for an unknown group, `403` for a non-admin and `409` when the ownership guard refuses it.

It goes through the same ownership guard as SCIM's [group delete](scim.md#deleting-a-group), as `written_by="manual"`: under `MANAGED_BY_ENFORCEMENT=enforce`, a group a directory owns, or one that holds a membership another source owns (SCIM or a login), is refused with `409` unless the request says `admin_override: true`. Under the default `report` it proceeds and records each conflict as `user.ownership_conflict` (`detail.operation: "group.delete"`). A successful delete is audited as `group.delete`, with `detail.members_removed` (at most the first 100 names), `detail.members_removed_count`, `detail.members_truncated`, `detail.grants_removed` (rows per permission table) and `detail.admin_override`. Cached permissions are invalidated. A `409` is only the ownership guard's refusal; any other failure keeps its own status. If the audit event cannot be emitted after the commit, the full record is written to the application log at ERROR and the delete is still reported as done (SCIM's group delete behaves the same). Deleting a group does not stop a workspace group rule (`workspace_group_rules`) whose pattern matches its name: when a login recreates the group, the rule grants it again, so disable or remove the rule as well to cut access. Percent-encode a `/` in the name as `%2F`.

### Group Direct Permissions

Same CRUD pattern as user permissions, but scoped to groups:

| Method | Path Pattern | Auth | Purpose |
|--------|-------------|------|---------|
| GET | `/{group_name}/{resource-type}` | Authenticated | List group's permissions |
| POST | `/{group_name}/{resource-type}/{resource-id}` | Resource MANAGE or Admin | Grant permission |
| PATCH | `/{group_name}/{resource-type}/{resource-id}` | Resource MANAGE or Admin | Update permission |
| DELETE | `/{group_name}/{resource-type}/{resource-id}` | Resource MANAGE or Admin | Revoke permission |

### Group Regex Pattern Permissions

| Method | Path Pattern | Auth | Purpose |
|--------|-------------|------|---------|
| POST | `/{group_name}/{resource-type}-patterns` | Admin | Create regex pattern permission |
| GET | `/{group_name}/{resource-type}-patterns` | Authenticated | List regex pattern permissions |
| GET | `/{group_name}/{resource-type}-patterns/{id}` | Admin | Get specific pattern permission |
| PATCH | `/{group_name}/{resource-type}-patterns/{id}` | Admin | Update pattern permission |
| DELETE | `/{group_name}/{resource-type}-patterns/{id}` | Admin | Delete pattern permission |

**Total: 70 group permission endpoints** (3 group-level + 7 resource types x ~9.5 operations each)

---

## Trash Management

Base path: `/oidc/trash`

All trash endpoints require **admin** permissions.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/oidc/trash/experiments` | List deleted experiments |
| GET | `/oidc/trash/runs` | List deleted runs. Query: `experiment_ids`, `older_than` |
| POST | `/oidc/trash/cleanup` | Permanently delete trashed items. Query: `older_than`, `run_ids`, `experiment_ids` |
| POST | `/oidc/trash/permissions/sweep` | Remove grant rows of experiments that no longer exist. Query: `dry_run` (default `true`), `after` (resume cursor) |
| POST | `/oidc/trash/experiments/{experiment_id}/restore` | Restore a deleted experiment |
| POST | `/oidc/trash/runs/{run_id}/restore` | Restore a deleted run |

When workspaces are enabled, trash operations are automatically scoped to the active workspace.

`POST /oidc/trash/cleanup` deletes a run's artifacts before hard-deleting its metadata. A run
whose artifact URI uses the proxied `mlflow-artifacts:` scheme (the tracking server serves the
artifacts itself) is resolved against the server's `--artifacts-destination` root, the same way
MLflow's own server resolves proxied artifacts. If artifact deletion fails for a run, that run's
metadata is **not** deleted — it stays in the trash and is reported in the response's
`failed_runs` list with a short, fixed reason (the underlying exception is written to the
server log, not returned), so a run is never hard-deleted while its artifacts are still
known to exist. Before hard-deleting an experiment, the endpoint always checks whether it still
owns any run — for any reason a run above was kept (a failed artifact deletion, an age or
lifecycle-stage check, or a lookup failure), not only an artifact-deletion failure. If one does,
the experiment is kept too (MLflow's own run/experiment relationship cascades a hard delete onto
every run it still owns) and reported in `failed_experiments` instead, even when the experiment's
own hard-delete would otherwise have succeeded.
A run's artifact URI is judged by walking its path segments (percent-decoded, `\` counted as `/`, trailing and doubled slashes ignored): if a `..` would climb above the start of the path (including a leading `..`, as in `mlflow-artifacts:/../1/<run>/artifacts`), or resolving `.` and `..` removes or changes its `<experiment>/<run_id>/artifacts` tail (into another run's), or a `file:` URI names a host other than `localhost`, nothing is deleted and the run is kept and listed in `failed_runs` as `Refused artifact location (path escapes the run's root)` or `Refused artifact location (file host is not local)`: a refusal, distinct from `Failed to delete artifacts`, which means a deletion was attempted and failed. A `..` that stays within the run's root (`s3://bucket/a/../b/1/<run>/artifacts`) is accepted, and the repository is then opened on the resolved location (`s3://bucket/b/1/<run>/artifacts`), because an object store would take `a/..` literally. An empty URI, a URI with a query or fragment (`file:///d/x?/1/<run>/artifacts` would resolve to `/d/x`) and a relative URI that climbs are refused the same way; MLflow's stores resolve relative local locations to absolute ones when an experiment is created, so a relative one only exists if it was written to the database by hand.

Query parameters interact as follows:
- Neither `run_ids` nor `experiment_ids` (an "empty trash" call): every deleted run and every
  deleted experiment older than `older_than` (default: all of them) is a candidate. A parameter
  that is present but names nothing (`?run_ids=`) is not an "empty trash" call: it deletes nothing.
- `experiment_ids` given: those experiments and all of their runs are candidates, in addition to
  any `run_ids` also given. No trashed run of any other experiment is deleted. On a tracking
  store that cannot hard-delete experiments, neither the named experiments nor their runs are
  touched, and each is listed in `failed_experiments` (`Store cannot permanently delete experiments`).
- `run_ids` given without `experiment_ids`: **only** those runs are touched. No other trashed
  experiment, or any run other than the ones named, is read or deleted.

The response is 200 even when some candidates were kept; they are listed in `failed_runs` and
`failed_experiments`, so a client must check those lists, not only the status code.
If the server cannot look up its candidates (the trashed runs for an "empty trash" call or any
call with `older_than`, the trashed experiments, or the runs of the experiments being deleted),
it answers 500 (`Failed to retrieve deleted runs` or `Failed to retrieve deleted experiments`) and
deletes nothing. Every cleanup error, 500 included, has the body `{"error": "..."}`. Named
experiments are checked first, so an unknown or active one is always a 404 or 400.

On a tracking store that cannot hard-delete experiments, the experiments a call would delete
(named, or found by emptying the trash) are listed in `failed_experiments` (`Store cannot
permanently delete experiments`). On a store without MLflow's deleted-runs lookup, emptying the
trash finds the trashed runs by searching every experiment, and `older_than` is a 400
(`Backend store does not support older_than for runs`), since a run's deletion time cannot be read.

With `older_than`, the age of each run is checked against every trashed run on the server, even
when only a few runs or experiments are named: MLflow offers no per-experiment or per-run lookup of
deletion times.

**Permission rows.** When the cleanup permanently deletes an experiment it also deletes that
experiment's user and group experiment grants, its user and group scorer grants and its issue-detection
schedule-author row (the rows that existed before the delete, snapshotted for all target experiments up front and removed in one batched transaction after the deletes; then the permission cache is flushed once, and one audit event
`trash.permissions_cleanup` with the row count and a capped sample of experiment ids is written, none when nothing was removed). The snapshot is taken before any run or experiment is deleted; if it cannot be taken nothing at all is deleted and the call answers 500 `{"error": "Could not read permission rows; nothing was deleted"}`. Regex grants are patterns, not ids, and are kept. If the
grants cannot be removed, the experiment stays deleted (it is in `deleted_experiments`), the call is
still 200, and the experiment is listed in `failed_permission_cleanups` with the error
`Failed to remove permission rows`; run the sweep below to finish the job.

**Sweep for purges done outside the plugin.** `mlflow gc` bypasses the plugin and leaves grants
that name experiments that no longer exist. `POST /oidc/trash/permissions/sweep` (admin only)
finds those rows (the schedule-author row included) and, with `dry_run=false`, deletes them. The rows are
snapshotted before the tracking store is asked (a dry run snapshots nothing), only those rows are deleted, and the missing ids are
confirmed a second time right before the delete, so a grant created or an experiment moved in the
meantime is never removed. `dry_run` defaults to `true`: the default
call only reports `missing_experiments` and deletes nothing (`removed_rows` is 0). An experiment id is
removed only when **every** workspace answers that it does not exist, in both passes. The workspaces asked are the union of MLflow's
workspace listing at the first pass, the listing again at the confirmation pass and every workspace name this plugin records (workspace
permissions, workspace-scoped grants and patterns), so an experiment in a workspace missing from a listing is still found. If the two
listings differ, the workspace set changed during the sweep and no candidate is removed by that call (they are reported as unresolved). Any other answer or error
(tracking store unreachable, workspaces not listable, a lookup failing) keeps the rows and lists the
id in `unresolved_experiments`: the sweep never deletes on uncertainty. A trashed (soft-deleted)
experiment still exists and keeps its grants.

**When a deleting sweep is refused (409).** A sweep with `dry_run=false` answers 409 `{"error": ...}` and reads and deletes nothing in two setups
that cannot prove an experiment is gone: (1) the tracking store reads from a read replica (`MLFLOW_READ_REPLICA_BACKEND_STORE_URI`),
because MLflow's experiment lookup goes through the replica and a lagging replica reports a just-created experiment as missing, which would delete its creator's
grant; run with `dry_run=true` and remove rows from the cleanup endpoint, or run the sweep against a server without a read replica; (2) workspaces are
enabled and the workspace store is not MLflow's built-in SQL one, because a third-party provider may filter its listing by request context and an
experiment in a hidden workspace would look missing. A dry run still works in both cases; with a read replica configured its response has
`replica_reads: true`, meaning `missing_experiments` may include false positives. A default deployment (no replica, workspaces disabled) is unaffected.

**Caveat: reused ids.** On stores that reuse experiment ids (SQLite reuses an id after the highest
id was hard-deleted), an id removed by `mlflow gc` that a new experiment has already reused looks like
an existing experiment. Its stale grants cannot be told apart from the new experiment's and are kept.
Run the sweep promptly after a purge, or use the cleanup endpoint instead of `mlflow gc`. At most 1000 tracking-store lookups are made per call, walking ids in ascending order (numeric when every id is all digits, else
lexicographic). When the budget runs out `truncated` is `true` and `next_after` is the last id fully decided: run the sweep again with
`after=<next_after>` to process the ids after it, until `truncated` is `false`. Ids not yet reached are neither missing nor unresolved. The
confirmation pass has its own budget, only for the confirmed candidates, so it does not use up the next page's. The response also carries
`checked_experiments` (ids decided in this call) and `dry_run`; a sweep is audited as `trash.permissions_sweep`.

### Scheduled cleanup: `mlflow-oidc-auth trash` (use this instead of `mlflow gc`)

Stock `mlflow gc` knows nothing about this plugin: it hard-deletes the experiments but leaves their
grant rows behind, and on a store that reuses ids (SQLite) an old grant can later attach to a new
experiment. The routes above are admin-only, so a job that calls them needs a long-lived admin token
(see [Programmatic access](programmatic-access.md#when-an-admin-issued-token-for-a-service-account-is-acceptable)).
The `mlflow-oidc-auth` command runs the same code **in the process**, with no HTTP call and no token:

```bash
mlflow-oidc-auth trash cleanup [--dry-run] [--older-than 30d] [--run-ids a,b] [--experiment-ids 1,2] \
                               [--workspace NAME | --all-workspaces]
mlflow-oidc-auth trash sweep-permissions [--apply] [--max-pages 50]
```

- `trash cleanup --dry-run` reports what a cleanup would delete (`would_delete_runs` and `would_delete_experiments`, each capped at 100 ids with a `_count`, `lists_truncated`, and the runs it would keep in `failed_runs`), deletes nothing, writes no audit event and exits 0 (1 only for a bad request such as an unknown experiment).
- `trash cleanup` is `POST /oidc/trash/cleanup`: same parameters, same rules, same response body. An
  empty or zero `--older-than` (an unset `$RETENTION` expands to the empty string) is refused with exit 2
  instead of selecting the whole trash; leave the option out to mean "no age limit". The API differs on
  purpose: there `older_than=0d` is accepted (a deliberate "everything in the trash"), while an empty
  `older_than` is a 400 `Invalid time format`, as is a malformed number such as `..d` (also in the CLI, as exit 2).
  `--run-ids` and `--experiment-ids` name entities of one workspace, so with workspaces enabled they need
  `--workspace NAME`; with `--all-workspaces` they are refused (exit 2) when workspaces are enabled.
  With workspaces enabled (`MLFLOW_ENABLE_WORKSPACES`) it requires `--workspace` or `--all-workspaces`
  and runs once per workspace inside that workspace's context; the document then holds each body
  under `{"workspaces": {name: body}}`. With workspaces off, `--all-workspaces` is accepted and means the one
  unscoped cleanup (the same as no flag), so a scheduled job can always pass it and the plugin's own configuration
  (environment, secret files, cloud providers) decides the scope; `--workspace NAME` with workspaces off is refused (exit 2).
- `trash sweep-permissions` is `POST /oidc/trash/permissions/sweep`: a dry run unless `--apply`. It
  follows `next_after` page by page until the sweep is complete or `--max-pages` is reached. Every
  refusal of the route stays: `--apply` is refused with a read replica configured and, with
  workspaces enabled, when the workspace store is not MLflow's built-in one.
- **Configuration is the server's.** The config providers are applied as `mlflow-oidc-server` does;
  the tracking store comes from `MLFLOW_BACKEND_STORE_URI` (or `--backend-store-uri`) and the artifact
  destination behind `mlflow-artifacts:` URIs from `MLFLOW_ARTIFACTS_DESTINATION` (or
  `--artifacts-destination`), so a run's artifacts are found where the server would find them. The
  command refuses to run when no backend store is configured or it is not a database or file store.
- **Trust boundary.** There is no listener, no new route and no authentication: the command acts with
  the database credentials of the process running it. Whoever can exec in the pod already holds the
  tracking and auth database credentials, which is full access, so it grants nothing new. Run it with
  the same image, ConfigMap and Secret as the tracking server and nowhere else.
- **No migrations.** The command opens the auth database without migrating it and exits 2 if its schema is
  behind the code, so the job's image must match the server's; the server migrates when it starts.
- **Audit.** The events of the routes (`trash.cleanup`, `trash.permissions_cleanup`,
  `trash.permissions_sweep`) are emitted with the fixed actor `system:cli` and `"source": "cli"` in
  `detail`, plus `invoked_by` (the OS user) and `host` (`HOSTNAME`, the pod name in Kubernetes) so a
  run can be traced, and `workspace` when iterating; they go to standard error with the logs.
- **Permission cache.** Removing grant rows flushes the permission cache of the process that did it. The
  command builds that cache from the same configuration as the server, so with `CACHE_BACKEND=redis`
  (same `CACHE_REDIS_URL` and `CACHE_KEY_PREFIX`) the flush reaches the cache the tracking server reads.
  With the default `local` cache it cannot: the server keeps serving the removed grants for up to
  `PERMISSION_CACHE_TTL_SECONDS`, and the command logs a warning once when it removed rows in that case.
  A removed grant can only matter that long; the id-reuse risk (an old grant attaching to a new experiment)
  exists only on stores that reuse ids, such as SQLite.
- **Output and exit codes.** Standard output is one JSON document. Exit `0`: everything requested was
  done. Exit `1`: something failed or was refused: a non-empty `failed_runs`, `failed_experiments` or
  `failed_permission_cleanups`, a 4xx/5xx answer such as an unknown experiment or a refused sweep, or
  a sweep stopped by `--max-pages` before it finished (`stop_reason: "max_pages"`) or one that could not continue past an experiment (`stop_reason: "no_next_after"`: re-run), or a `--apply` sweep that kept experiments it
  could not settle (`unresolved_experiments` non-empty; also logged as a warning). The id lists in the sweep document are capped at 100 each, with `missing_count`, `unresolved_count` and `lists_truncated`. Exit `2`: usage or configuration error (bad
  flag, backend store missing or not a database/file store, `--workspace` without workspaces or
  no workspace flag with workspaces, an unknown `--workspace`, an empty or zero `--older-than`, or an auth database
  whose schema is behind the code, an auth schema newer than the image ("run the job with the server's image"), or an auth database that does not exist: a SQLite file is never created). Credentials in URIs are never printed.

Kubernetes CronJob (same image as the tracking server, with its ConfigMap and Secret):

```yaml
apiVersion: batch/v1
kind: CronJob
metadata:
  name: mlflow-trash-cleanup
spec:
  schedule: "17 3 * * *"
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      backoffLimit: 0
      template:
        spec:
          restartPolicy: Never
          containers:
            - name: cleanup
              image: <the tracking server image>
              envFrom:
                - configMapRef: { name: mlflow-oidc-auth }   # the server's
                - secretRef: { name: mlflow-oidc-auth }      # the server's
              command: ["/bin/sh", "-c"]
              args:
                # The sweep runs even when the cleanup failed (it is what removes the rows a partial
                # cleanup left); the job fails if either command did.
                - |
                  rc=0
                  mlflow-oidc-auth trash cleanup --older-than 30d --all-workspaces || rc=$?
                  mlflow-oidc-auth trash sweep-permissions --apply || { r=$?; [ "$rc" -eq 0 ] && rc=$r; }
                  exit "$rc"
```

`--all-workspaces` is always passed: with workspaces disabled it is the single unscoped cleanup. The job's cache is its own: with the default `local` cache backend it logs a warning when it removes rows, because the tracking server may keep serving the grants for up to `PERMISSION_CACHE_TTL_SECONDS` (set `CACHE_BACKEND=redis` with the server's URL and prefix to flush the shared cache). Do not run `mlflow gc` in the same job. The
Helm chart packages this as `trashCleanup` (mlflow-oidc/helm PR #18).


---

## Webhook Management

Base path: `/oidc/webhook`

All webhook endpoints require **admin** permissions.

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/oidc/webhook` | Create a webhook |
| GET | `/oidc/webhook` | List webhooks. Query: `max_results`, `page_token`, or `limit` / `offset` / `search` (see [Pagination and search](#pagination-and-search)) |
| GET | `/oidc/webhook/{webhook_id}` | Get webhook details |
| PUT | `/oidc/webhook/{webhook_id}` | Update a webhook |
| DELETE | `/oidc/webhook/{webhook_id}` | Delete a webhook |
| POST | `/oidc/webhook/{webhook_id}/test` | Send a test event to the webhook |

**`POST /oidc/webhook` request:**
```json
{
  "url": "https://hooks.example.com/webhook",
  "events": ["MODEL_VERSION_CREATED", "MODEL_VERSION_TRANSITIONED_STAGE"],
  "description": "Notify on model promotion"
}
```

When workspaces are enabled, webhooks are automatically scoped to the active workspace.

---

## Workspace Endpoints

These endpoints are only available when `MLFLOW_ENABLE_WORKSPACES=true`.

### Workspace CRUD (MLflow Native)

Workspace lifecycle is handled by MLflow's native workspace API. The auth plugin enforces permission checks via `before_request` / `after_request` hooks.

Base path: `/api/3.0/mlflow/workspaces`

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| POST | `/api/3.0/mlflow/workspaces` | Admin | Create workspace |
| GET | `/api/3.0/mlflow/workspaces` | Authenticated | List workspaces (filtered by permission) |
| GET | `/api/3.0/mlflow/workspaces/{workspace_name}` | Workspace READ | Get workspace details |
| PATCH | `/api/3.0/mlflow/workspaces/{workspace_name}` | Workspace MANAGE | Update workspace |
| DELETE | `/api/3.0/mlflow/workspaces/{workspace_name}` | Workspace MANAGE | Delete workspace |

### Workspace User Permissions

Base path: `/api/3.0/mlflow/permissions/workspaces/{workspace}`

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `.../users` | Workspace READ | List user permissions for workspace |
| POST | `.../users` | Workspace MANAGE | Grant user workspace permission |
| PATCH | `.../users/{username}` | Workspace MANAGE | Update user workspace permission |
| DELETE | `.../users/{username}` | Workspace MANAGE | Revoke user workspace permission |

### Workspace Group Permissions

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `.../groups` | Workspace READ | List group permissions for workspace |
| POST | `.../groups` | Workspace MANAGE | Grant group workspace permission |
| PATCH | `.../groups/{group_name}` | Workspace MANAGE | Update group workspace permission |
| DELETE | `.../groups/{group_name}` | Workspace MANAGE | Revoke group workspace permission |

### Workspace Regex Permissions (Admin Only)

Base path: `/api/3.0/mlflow/permissions/workspaces/regex`

| Method | Path | Purpose |
|--------|------|---------|
| POST | `.../regex/user` | Create user regex workspace permission |
| GET | `.../regex/user` | List user regex workspace permissions |
| PATCH | `.../regex/user/{id}` | Update user regex workspace permission |
| DELETE | `.../regex/user/{id}` | Delete user regex workspace permission |
| POST | `.../regex/group` | Create group regex workspace permission |
| GET | `.../regex/group` | List group regex workspace permissions |
| PATCH | `.../regex/group/{id}` | Update group regex workspace permission |
| DELETE | `.../regex/group/{id}` | Delete group regex workspace permission |

> **Behaviour change:** `group_name` in the `GET .../regex/group` response used to carry the group's internal id (for example `"7"`). It now carries the group's name, as the field says and as the create and update responses already did. A client that mapped the id back to a group must read the name instead.

### Roles (Admin Only)

Base path: `/api/3.0/mlflow/permissions/roles` (and its `/ajax-api` twin). A role is a named set of
pattern grants that users and groups can be given; see [Permissions → Roles](regex-and-roles.md#roles). Every
endpoint returns `403` to a non-admin.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/` | List roles with their `grants`, `users` and `groups`; `?username=` or `?group_name=` lists the roles given to one user directly or to one group |
| POST | `/` | Create a role (`201`): `name`, optional `description`, and `workspace`, a workspace name or `*` for every workspace. `workspace` is required while workspaces are enabled |
| GET | `/{id}` | Get a role |
| PATCH | `/{id}` | Change `name` or `description` |
| DELETE | `/{id}` | Delete a role with its grants, and take it from everyone. Returns what it was |
| POST | `/{id}/grants` | Add a grant (`201`): `resource_type`, `regex`, `priority`, `permission`, and for experiments an optional `traces_permission` |
| PATCH | `/{id}/grants/{grant_id}` | Change a grant; fields left out keep their value |
| DELETE | `/{id}/grants/{grant_id}` | Remove a grant |
| POST | `/{id}/holders` | Give the role to one holder (`201`): `username` or `group_name` |
| DELETE | `/{id}/holders?username=` or `?group_name=` | Take the role from one holder |

`resource_type` is one of `experiment`, `registered_model`, `prompt`, `scorer`, `gateway_endpoint`,
`gateway_model_definition` and `gateway_secret`. A name, pattern or holder that is already there is a `409`.

### Workspace Group Rules (Admin Only)

Base path: `/api/3.0/mlflow/workspace-rules` (and its `/ajax-api` twin). Rules attach groups to
workspaces by group name; see [Workspaces → Group rules](workspaces.md#group-rules). Every endpoint
returns `403` to a non-admin and `404` to everyone while `MLFLOW_ENABLE_WORKSPACES` is off.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/` | List rules, lowest id first, with `max_permission` and `allowed_permissions` |
| POST | `/` | Create a rule (`201`); an `enforce` rule is backfilled now |
| POST | `/preview` | What an unsaved `{pattern, permission}` would do if enforced; with `rule_id`, unsaved changes to that rule (keeping its precedence and grants). Writes nothing; `503` if MLflow's workspace store is unavailable |
| GET | `/{id}` | Get a rule |
| PATCH | `/{id}` | Update a rule; reconciles its grants (see below) |
| DELETE | `/{id}` | Delete a rule and every grant it created |
| GET | `/{id}/preview` | What enforcing the rule now would do; writes nothing |

Create body (`PATCH` takes any subset):

```json
{"name": "tenants", "pattern": "^team-(?P<ws>[a-z0-9-]+)$", "permission": "EDIT", "mode": "report", "enabled": true}
```

`mode` defaults to `report`, `enabled` to `true`. `400` when the pattern does not compile, lacks
`(?P<ws>...)` or is longer than 256 characters, when `permission` is not `READ`/`USE`/`EDIT`/`MANAGE`
or is above `WORKSPACE_RULES_MAX_PERMISSION`, or when `mode` is neither `report` nor `enforce`.
`409` for a duplicate name, `422` for a blank one.

Create, update, delete and both previews return the rule (null after a delete) and its plan:

```json
{
  "rule": {"id": 1, "name": "tenants", "pattern": "...", "permission": "EDIT", "mode": "enforce", "enabled": true,
           "created_by": "admin@example.com", "created_at": "...", "updated_at": "..."},
  "changes": [
    {"action": "grant", "group": "team-acme", "workspace": "acme", "permission": "EDIT", "reason": null, "previous": null, "applied": true, "rule_id": 1},
    {"action": "skip", "group": "team-beta", "workspace": "beta", "permission": "EDIT", "reason": "manual grant", "previous": null, "applied": false, "rule_id": 1}
  ]
}
```

`action` is `grant`, `update`, `keep`, `remove`, `skip` or `shadowed`; `applied` says whether it was
written (always `false` for a preview and a `report`-mode rule); `rule_id` is the rule the line
belongs to — a delete or disable also lists the grants a previously shadowed rule took over. A
`PATCH` that leaves the rule enabled and enforcing backfills it; one that disables it or switches it
to `report` removes its grants in the same transaction; one that only renames it changes no grant.
When a rule is saved but its grants cannot be brought in line (MLflow's workspace store is
unavailable), the save stands, nothing else is written, and the response carries `error`; a `PATCH`
carrying any of `pattern`, `permission`, `mode` or `enabled` — even unchanged — retries. A preview
shows a group a higher-id enforcing rule holds as `grant` with the reason `takes over from rule N`.

---

## SCIM

SCIM 2.0 provisioning and the lifecycle endpoints the admin UI uses. See
[SCIM Provisioning](scim.md) for behaviour.

### SCIM 2.0 endpoint

Base path: `/scim/v2`. It accepts **only** a SCIM bearer token (`Authorization: Bearer scim_...`).
Sessions, user tokens and OIDC tokens are refused with `401` and `WWW-Authenticate: Bearer`.
Repeated failures from one client IP get `429`. A write the ownership guard refuses gets
`409 mutability`.
Responses use `application/scim+json`, and errors use the RFC 7644 error schema.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/scim/v2/ServiceProviderConfig` | Capabilities |
| GET | `/scim/v2/ResourceTypes`, `/scim/v2/ResourceTypes/{User,Group}` | Resource types |
| GET | `/scim/v2/Schemas`, `/scim/v2/Schemas/{urn}` | User and Group schemas |
| GET | `/scim/v2/Users` | List users; `filter=userName eq "..."` or `externalId eq "..."`, `startIndex`, `count` |
| POST | `/scim/v2/Users` | Provision a user |
| GET | `/scim/v2/Users/{id}` | Get a user (`id` is the username; an `externalId` does not resolve, use the filter) |
| PUT | `/scim/v2/Users/{id}` | Replace a user |
| PATCH | `/scim/v2/Users/{id}` | Modify a user; `active: false` deprovisions |
| DELETE | `/scim/v2/Users/{id}` | Hard-delete a user |
| GET | `/scim/v2/Groups` | List groups; `filter=displayName eq "..."` or `externalId eq "..."`, `startIndex`, `count`, `excludedAttributes=members` |
| POST | `/scim/v2/Groups` | Provision a group, optionally with members |
| GET | `/scim/v2/Groups/{id}` | Get a group (`id` is the group name) |
| PUT | `/scim/v2/Groups/{id}` | Replace a group; `members` replaces SCIM's membership (Okta) |
| PATCH | `/scim/v2/Groups/{id}` | Add/remove members, including `members[value eq "..."]` (Entra) |
| DELETE | `/scim/v2/Groups/{id}` | Delete a group, its memberships and its grants |

### SCIM token administration

Base path: `/api/2.0/mlflow/scim/tokens`. All endpoints are admin-only.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/2.0/mlflow/scim/tokens` | List tokens (no hashes, no plaintexts) |
| POST | `/api/2.0/mlflow/scim/tokens` | Issue a token. Body `{"name": str, "expires_at": ISO-8601?}`. Returns `201` with `token` (plaintext, shown once) |
| POST | `/api/2.0/mlflow/scim/tokens/{id}/rotate` | Issue a replacement (`201`, with `token` and `replaces`); the old token expires after the overlap window |
| DELETE | `/api/2.0/mlflow/scim/tokens/{id}` | Revoke immediately |

Token object:

```json
{
  "id": 1,
  "name": "entra-prod",
  "token_prefix": "3f9a0c1b",
  "created_at": "2026-09-22T10:00:00+00:00",
  "created_by": "admin@example.com",
  "last_used_at": "2026-09-22T10:05:00+00:00",
  "expires_at": null,
  "revoked_at": null,
  "active": true
}
```

### Provisioning status and activity

Admin-only. See [Provisioning status and activity](scim.md#provisioning-status-and-activity) for what
is recorded.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/api/2.0/mlflow/scim/status` | Provisioning health, overall and per token |
| GET | `/api/2.0/mlflow/scim/activity` | Recorded SCIM requests, newest first. Query: `limit` (1 to 200, default 50), `before` (an activity `id`: only older rows), `outcome` (`ok`, `client_error`, `server_error`, `auth_failed`; anything else is `400`), `token_id` |

**`GET /api/2.0/mlflow/scim/status` response:**
```json
{
  "provisioning_healthy": true,
  "last_success_at": "2026-09-23T10:05:00+00:00",
  "last_error_at": "2026-09-23T09:00:00+00:00",
  "last_error": "uniqueness: User 'alice@example.com' already exists",
  "requests_24h": 120,
  "errors_24h": 2,
  "auth_failures_24h": 1,
  "last_auth_failure_at": "2026-09-23T08:00:00+00:00",
  "healthy_window_seconds": 86400,
  "retention_days": 30,
  "tokens": [
    {
      "token_id": 1,
      "name": "entra-prod",
      "active": true,
      "last_used_at": "2026-09-23T10:05:00+00:00",
      "last_success_at": "2026-09-23T10:05:00+00:00",
      "last_error_at": "2026-09-23T09:00:00+00:00",
      "last_error": "uniqueness: User 'alice@example.com' already exists",
      "last_error_status": 409,
      "requests_24h": 119,
      "errors_24h": 1
    }
  ]
}
```

`provisioning_healthy` is `null` when SCIM has never been used.

**`GET /api/2.0/mlflow/scim/activity` response.** `next_before` is the value to pass as `before`
for the next page, or `null` when this page was the last:
```json
{
  "activity": [
    {
      "id": 42,
      "at": "2026-09-23T10:05:00+00:00",
      "token_id": 1,
      "token_name": "entra-prod",
      "method": "PATCH",
      "path": "/Users/{user_id}",
      "resource_id": "alice@example.com",
      "status": 200,
      "outcome": "ok",
      "error": null,
      "duration_ms": 12
    }
  ],
  "next_before": null
}
```

### User and group lifecycle state

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/api/2.0/mlflow/users/details` | Admin | Users with lifecycle state. Optional `service=true\|false` filter; omit it for both |
| PATCH | `/api/2.0/mlflow/users/{username}/active` | Admin | Deactivate or reactivate a user |
| PUT | `/api/2.0/mlflow/users/{username}/can-create-workspaces` | Admin | Let a user [create workspaces](workspaces.md#who-can-create-a-workspace), or stop letting them: `{"can_create_workspaces": true}` |
| GET | `/api/2.0/mlflow/users/{username}/sessions` | Admin | The user's live sessions |
| DELETE | `/api/2.0/mlflow/users/{username}/sessions/{pk}` | Admin | Revoke one of the user's sessions |
| DELETE | `/api/2.0/mlflow/users/{username}/sessions` | Admin | Revoke all of the user's sessions |
| GET | `/api/2.0/mlflow/permissions/groups/details` | Admin | Groups with external id and member count |

`GET /api/2.0/mlflow/users` and `GET /api/2.0/mlflow/permissions/groups` are unchanged and still
return `string[]` — also when paged (see [Pagination and search](#pagination-and-search)).

**`GET /api/2.0/mlflow/users/details` response** (ordered by creation). `PATCH .../active`
and `PUT .../can-create-workspaces` return one such object:
```json
[
  {
    "username": "alice@example.com",
    "display_name": "Alice",
    "is_admin": false,
    "is_service_account": false,
    "active": true,
    "managed_by": "scim",
    "service_account_source": null,
    "can_create_workspaces": false
  }
]
```

**`PATCH /api/2.0/mlflow/users/{username}/active` request:**
```json
{"active": false, "admin_override": false}
```

`admin_override` is the break-glass flag for a user whose row another source owns under
`MANAGED_BY_ENFORCEMENT=enforce`. The override is always audited. Responses:

- `404` if there is no such user.
- `409` if the ownership guard refuses the change, or it would leave no active administrator.
- `403` if the caller is not an administrator.

**`DELETE /api/2.0/mlflow/users` request:**
```json
{"username": "alice@example.com", "admin_override": false}
```

The hard delete goes through the same ownership guard. `admin_override` is optional and
defaults to `false`. Under `enforce`, deleting a user whose row another source owns is refused
with `409` and audited as `user.ownership_conflict` (`detail.operation = "delete"`), unless
`admin_override` is `true`. The override is always audited. The flag is body-only: a query
parameter `admin_override` is ignored.

**`GET /api/2.0/mlflow/users/{username}/sessions` response** (newest first, `Cache-Control:
no-store`):
```json
{
  "sessions": [
    {
      "pk": 17,
      "session_id_prefix": "Xk3v9QpA",
      "provider_id": "default",
      "created_at": "2026-09-23T08:00:00+00:00",
      "last_seen_at": null,
      "expires_at": "2026-09-23T16:00:00+00:00"
    }
  ]
}
```

The full session id is a bearer credential and is never returned. `session_id_prefix` tells
sessions apart; `pk` addresses one for `DELETE`. `last_seen_at` is `null` unless something records
it; the per-request authentication path deliberately does not write to the session row.

Both `DELETE`s return `{"revoked": <count>}` and emit `session.revoked` with
`detail.source = "admin"`. The session stops working on its next request. The account, its grants
and its access token are unchanged. Responses:

- `404` for an unknown user, or a `pk` that is not a live session of **this** user. Another user's
  session reads exactly like one that does not exist, and is not revoked.
- `403` if the caller is not an administrator.

**`PATCH /api/2.0/mlflow/users/ownership` request** (admin, break glass):
```json
{"username": "alice@example.com", "managed_by": "manual", "memberships": false}
```

This sets the user row's `managed_by` to `manual`, `scim`, `oidc:<id>` or `saml:<id>`. With
`"memberships": true` it also hands every group membership of the user to the new owner, in the
same transaction: if either half fails, nothing changes, the response is `500`, and a
`user.ownership_set` event with `status: "error"` is recorded. The response then lists the memberships that changed as
`"memberships": [{"group": "...", "from": "..."}]`. The change is audited as `user.ownership_set`.
See [Row ownership](configuration.md#group-membership).

**`GET /api/2.0/mlflow/permissions/groups/details` response** (ordered by name):
```json
[{"group_name": "data-team", "external_id": null, "member_count": 3, "directory_managed": false}]
```

`directory_managed` is true when the group, or any of its memberships, is owned by a source other than `manual` (SCIM or a login): deleting such a group needs `admin_override` under `enforce`.

The list reports no per-group `managed_by`; only this aggregate flag.

---

## Admin UI

| Method | Path | Auth | Purpose |
|--------|------|------|---------|
| GET | `/oidc/ui/config.json` | Authenticated | Runtime configuration for the React SPA |
| GET | `/oidc/ui/` | Public | Serve the admin UI (React SPA) |
| GET | `/oidc/ui/{path}` | Public | Serve static files or SPA fallback |

---

## Error Responses

All API errors follow this format:

```json
{
  "error_code": "RESOURCE_DOES_NOT_EXIST",
  "message": "User 'unknown@example.com' not found"
}
```

The plugin's refusals on MLflow's own routes use the same shape, so the MLflow client reports
the real status rather than `INTERNAL_ERROR` (500):

| Refusal | Body |
|---------|------|
| Unauthenticated call to `/api`, `/ajax-api` or a FastAPI-served MLflow route | `401`, `{"error_code": "UNAUTHENTICATED", "message": "Authentication required", "detail": "Authentication required"}` |
| Permission check failed (Flask routes, AI Gateway, OTel, MCP server and skill registries) | `403`, `{"error_code": "PERMISSION_DENIED", "message": "Permission denied"}` (earlier releases answered the FastAPI-served routes with the plain text `Permission denied`) |
| Ambiguous request (one field spelled two ways, or a `GET` with a body) | `400`, `{"error_code": "INVALID_PARAMETER_VALUE", "message": ...}` |
| A response the plugin could not filter or authorize | `500`, `{"error_code": "INTERNAL_ERROR", "message": ..., "detail": ...}` |

The `401` carries no `WWW-Authenticate: Basic` challenge on `/api` and `/ajax-api`, which the
plugin's own UI calls: a browser would answer it with its native login dialog. Validation errors
from the plugin's own endpoints (`/api/2.0/mlflow/permissions/...`, `/oidc/...`) keep FastAPI's
`{"detail": ...}` body; the SCIM API answers with SCIM errors.

Common HTTP status codes:

| Status | Meaning |
|--------|---------|
| 401 | Authentication required (no valid credentials) |
| 403 | Forbidden (authenticated but insufficient permissions) |
| 404 | Resource not found |
| 409 | Conflict (resource already exists) |
| 503 | Service unavailable (health check failure), or the request could not be judged (see below) |

**503 on an authenticated request.** `503` with `error_code: TEMPORARILY_UNAVAILABLE` and `Retry-After` means the credential was not judged (identity provider keys or the user store unavailable, or a token the held signing keys reject inside the 5-second key refresh window). For the key-refresh window only, clients should cap their retries: a token that keeps getting this `503` for longer than one window is answered `401`. For an identity provider key-fetch outage or an unavailable user store, clients should keep retrying with back-off and must not discard the token
