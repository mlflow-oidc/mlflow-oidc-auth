---
title: "Security hardening"
description: "A production checklist: deny by default, trusted proxies, JWT audience, session cookies, SECRET_KEY, webhook encryption, ReDoS limits, and the RESTRICT flags."
---

The defaults are chosen to fail closed; this page is the checklist for the settings that
depend on your deployment, and the exact places where "deny by default" has edges you
should know about. Every variable is defined in the
[Configuration reference](configuration.md).

## Deny by default, precisely

- `DEFAULT_MLFLOW_PERMISSION` defaults to `NO_PERMISSIONS`: a resource with no grant
  from any source is denied. Setting it to `READ`/`EDIT`/`MANAGE` re-opens the server to
  every signed-in user for ungranted resources — the server logs a warning when it is
  configured to grant. Migrating an older deployment is covered in
  [Upgrading](upgrading.md#migrating-to-deny-by-default).
- **Admins bypass permission checks entirely** and get `MANAGE`. The admin group
  (`OIDC_ADMIN_GROUP_NAME`, or a provider allowed to confer admin) is therefore the most
  sensitive group in your directory. Deactivated users are denied before that matters.
- Resolution is first-hit by source (`PERMISSION_SOURCE_ORDER`, default
  `user,group,regex,group-regex`): an earlier source's grant beats a later source's
  explicit `NO_PERMISSIONS`, and the reverse. Order sources deliberately; see
  [Permissions](permissions.md#resolution-order).
- A small set of routes is unauthenticated by design: health probes, `/login`,
  `/callback`, `/providers`, SAML metadata/logout, and the admin UI's static files (its
  API calls are authenticated). `/scim/v2` bypasses the normal chain but requires its own
  SCIM bearer token, which authenticates nowhere else. The full list and the
  `--static-prefix` interaction are in [Architecture](architecture.md#unprotected-routes).
- An unmapped MLflow route is an unauthorized route: requests the plugin cannot map to a
  validator are refused to non-admins rather than passed through.

## Checklist

### Secrets and keys

- [ ] **`SECRET_KEY` set, stable, shared by every replica.** Unset, each process
  generates a random key and logs a warning — sessions break across replicas and
  restarts. It signs the session cookie and, unless overridden, derives the key that
  encrypts stored IdP tokens.
- [ ] **`SESSION_TOKEN_ENCRYPTION_KEY` set** if you ever plan to rotate `SECRET_KEY`:
  comma-separated Fernet keys, first encrypts, all decrypt, so rotation is add-then-remove.
  Without it, rotating `SECRET_KEY` makes stored tokens unreadable and forces re-login
  (fail-closed, but a surprise).
- [ ] **`MLFLOW_WEBHOOK_SECRET_ENCRYPTION_KEY` set before creating webhooks with
  secrets**, and kept stable across restarts and replicas. Losing or changing it makes
  stored webhook secrets undecryptable and webhook listing fail until it is restored.
- [ ] Secrets come from a [configuration provider](configuration-providers.md) or your
  platform's secret store, not from a committed `.env`.

### Behind a proxy

- [ ] **`TRUSTED_PROXIES` lists exactly your proxy/load-balancer CIDRs.** Forwarded
  headers (`X-Forwarded-For/-Proto/-Host/-Port/-Prefix`) are honoured only from those
  addresses; the default trusts nobody and ignores them all. Never set it to a range
  clients can connect from directly — that lets a client spoof its address, scheme and
  path prefix. See [Reverse proxies](configuration.md#reverse-proxies).
- [ ] TLS terminates in front of the server and users browse over `https`.

### Cookies and sessions

- [ ] **`SESSION_COOKIE_SECURE=true`** on an https deployment (the default is `false`
  so local http development works). It also enables the SAML login binding cookie under
  `SAML_LOGIN_BINDING=auto`.
- [ ] **`SESSION_COOKIE_SAMESITE=lax`** (the default). `strict` withholds the cookie on
  the cross-site return from the IdP and breaks sign-in; an invalid value refuses to
  start rather than silently weakening the check.
- [ ] Session lifetime reviewed: `SESSION_COOKIE_MAX_AGE_SECONDS` defaults to 14 days,
  but the IdP token expiry ends sessions sooner unless refresh tokens are enabled
  (`OIDC_USE_REFRESH_TOKEN`). The cookie itself is signed and carries only an opaque
  session id; tokens live encrypted server-side.

### Tokens

- [ ] **`OIDC_AUDIENCE` set** to your client ID (and issuer where required) so JWT
  bearer tokens minted for another service are refused — token-confusion protection for
  the service-to-service path. See [Programmatic access](programmatic-access.md).
- [ ] Personal access tokens are per-person, named and short-lived; automation uses
  workload identity (Kubernetes service accounts, IdP client credentials) instead of a
  shared admin-issued token.
- [ ] SCIM tokens are treated as directory credentials: rotate them from the
  [admin UI](admin-ui.md#scim-page), revoke on suspicion. A SCIM token can provision and
  deprovision users; it cannot sign in.

### Restriction flags (all default off, matching upstream MLflow)

- [ ] `RESTRICT_RESOURCE_CREATION=true` — creating experiments/models needs EDIT+ via
  pattern grants (ineffective if `DEFAULT_MLFLOW_PERMISSION` already grants EDIT+).
- [ ] `RESTRICT_USER_AND_GROUP_LISTING=true` — non-admins see only themselves, their
  groups and members of workspaces they manage, instead of the whole directory.
- [ ] `RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS=true` (workspaces on) — non-admins can grant
  only to users/groups holding at least `READ` on the resource's workspace.

### Patterns

Regex grants are validated against ReDoS: patterns over 1,024 characters and nested
quantifiers are rejected (the storage columns cap patterns at 255 characters, which is
the effective ceiling), so a grant cannot turn every permission check into a
backtracking denial of service. Prefer anchored patterns (`^prod-.*`) — they are both
safer and clearer about what they grant. See
[Regex patterns and roles](regex-and-roles.md#regex-safety-redos-protection).

### Visibility

- [ ] [Audit log](audit.md) shipped somewhere you will actually read it, with alerts on
  `auth.denied_*` volume and on audit-emit failures in the application log.
- [ ] Health probes wired to `/health/live` and `/health/ready` — readiness checks
  that OIDC is configured and the database answers (it does not call the IdP).
