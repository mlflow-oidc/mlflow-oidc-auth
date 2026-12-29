---
title: "OIDC authentication"
description: "Sign in through an OpenID Connect provider: PKCE and public clients, claims and the UserInfo endpoint, and refresh tokens without offline_access."
---

Users sign in through any OpenID Connect provider — Keycloak, Okta, Auth0,
Microsoft Entra ID, Google, or another standards-compliant IdP. Registering the
client and the minimal settings are in [Installation](installation.md#oidc-provider-setup);
every variable is in the [Configuration reference](configuration.md#oidc-authentication).
This page covers how the login itself behaves.

## How a login works

```mermaid
sequenceDiagram
  participant B as Browser
  participant P as Plugin
  participant I as Identity provider
  B->>P: GET /login[/{provider_id}]?next=/path
  Note over P: single-use state row (15 min)<br/>nonce + PKCE S256 by default
  P-->>B: 302 to the IdP authorization endpoint
  B->>I: sign in
  I-->>B: 302 to /callback[/{provider_id}]?code&state
  B->>P: GET /callback with code and state
  Note over P: state consumed (replay finds nothing)<br/>iss checked, code exchanged at this provider
  Note over P: group gate, group sync,<br/>workspace provisioning from claims
  Note over P: server-side session row created;<br/>tokens encrypted on it (Fernet),<br/>cookie carries only an opaque session id
  P-->>B: 302 to next, with the session cookie
```

The browser never holds the IdP tokens: the cookie carries an opaque session id, and the
refresh token (when enabled) and ID token are stored encrypted on the server-side session
row. Several providers can be configured side by side; `GET /providers` lists the
interactive ones for a sign-in page, and each has its own `/login/{provider_id}` and
`/callback/{provider_id}` (the un-suffixed pair is the `default` provider). SAML providers
use the same shape with a form POST to the callback instead — see
[SAML authentication](saml-auth.md#how-a-login-works).

Every later request authenticates by exactly one method, chosen by what the request
carries: an `Authorization: Basic` header (username + personal access token) if present,
else a JWT `Bearer` token, else the session cookie. A bad Basic or Bearer header does not
fall through to a valid session. See [Programmatic access](programmatic-access.md) for
which credential to use where.

## Refresh tokens from providers without `offline_access`

Some providers do not support the `offline_access` scope and ask for offline access with their own
authorization parameters. With `OIDC_USE_REFRESH_TOKEN=true` such a provider's discovery document
leaves `offline_access` out of `scopes_supported`, so the plugin does not request it, and the
provider's `authorize_params` supply what it wants instead.

Google is one. It issues a refresh token for `access_type=offline`, and only when the user consents:

```json
{
  "id": "google",
  "type": "oidc",
  "discovery_url": "https://accounts.google.com/.well-known/openid-configuration",
  "issuer": "https://accounts.google.com",
  "audience": "<client id>",
  "client_id": "<client id>",
  "authorize_params": {"access_type": "offline", "prompt": "consent"}
}
```

For the synthesised `default` provider, set `OIDC_AUTHORIZE_PARAMS='{"access_type": "offline", "prompt": "consent"}'`.

With `prompt=consent`, Google shows the consent screen on every login and issues a new refresh
token each time; it keeps a limited number per user and client and retires the oldest. Without
it, only the first login gets a refresh token. Logging out revokes the refresh token, and Google
treats that as revoking the user's whole grant to the client, so the user's other sessions can no
longer refresh and sign in again when they expire.

## PKCE

[PKCE](https://www.rfc-editor.org/rfc/rfc7636) is **enabled by default** (`S256`).

It binds the authorization code to a secret that only the login attempt that started the flow
knows, so a code intercepted on its way back — from a browser history entry, a proxy log, a
shared machine, a misconfigured redirect — cannot be exchanged for tokens by whoever intercepted
it. There is no cost to it for a provider that supports it, which is nearly all of them.

**This changed.** Earlier versions left PKCE off unless `OIDC_CODE_CHALLENGE` was set explicitly.
If your provider supports PKCE — Entra ID, Okta, Auth0, Keycloak, Google, and any provider
advertising `code_challenge_methods_supported` all do — nothing is required of you.

If your provider does **not** support it, disable it:

```bash
OIDC_CODE_CHALLENGE=none
```

`none`, `off`, `false`, `no`, `disabled`, `0` and an empty value all disable it, and doing so
logs a warning at startup — so a variable that renders blank from a Helm value or a compose file
cannot quietly turn PKCE off. `true`, `yes`, `on`, `enabled` and `1` all mean `S256`.

Any other value warns and falls back to `S256`, rather than being sent to the provider as a
challenge method it has never heard of. It falls back rather than refusing to start because this
configuration is read by the migration tooling too — a stale value would otherwise block
`mlflow-oidc db upgrade`, which is the upgrade this change asks you to perform.

**How a provider that cannot do PKCE reports itself:**

- If it advertises `code_challenge_methods_supported` in its discovery document and your method
  is not among them, login fails **before** redirecting, with a message naming the provider, the
  methods it does support, and this variable.
- If it advertises nothing (permitted by [RFC 8414](https://www.rfc-editor.org/rfc/rfc8414)) the
  login proceeds, and a rejected token exchange logs an `invalid_grant` line that names
  `OIDC_CODE_CHALLENGE=none` as the thing to try.

`plain` is **ignored, with a warning, in favour of `S256`**. RFC 7636 defines it, but the pinned
authlib emits a challenge for `S256` only, so a client configured for `plain` sends an
authorization request with no challenge at all — it reported PKCE as enabled while nothing was
bound to the code. If you have `OIDC_CODE_CHALLENGE=plain` set today, it was doing nothing; for
a provider that genuinely offers only `plain`, set `none` so the state is explicit.

> **Note:** with PKCE enabled, authlib logs the per-attempt code verifier at `DEBUG`. It is
> single-use and short-lived, but `LOG_LEVEL=DEBUG` is not a good idea in production for this
> reason among others.

### Public clients

A **public client** is one the provider issues without a client secret, because there is nowhere
to keep one. Declare it explicitly and leave the secret unset:

```bash
OIDC_CLIENT_ID=mlflow-public
OIDC_PUBLIC_CLIENT=true
# no OIDC_CLIENT_SECRET
```

For a provider in the registry, set `"public_client": true` on its entry and leave
`OIDC_CLIENT_SECRET_<PROVIDER_ID>` unset.

The client is then registered with no secret at all. authlib authenticates its token, refresh and
revocation requests with the `none` method — the `client_id` in the request body, no
`Authorization` header — and PKCE is what binds the authorization code to the login attempt. The
secret is left out of the registration rather than set blank, so the `none` method is chosen
because there is no secret, not because of how authlib happens to read an empty one.

The declaration is required. A missing secret on its own is never taken to mean "public client",
because a secret that failed to load from a secrets manager must be reported as missing, not
quietly change how the client authenticates. Registration follows these rules, and every refusal
logs an error naming the provider (never the secret) while the other providers carry on:

| Declared public | Client secret | PKCE | Result |
|-----------------|---------------|------|--------|
| no | set | any | Registered as a confidential client, as before |
| no | unset | any | **Refused**: set the client secret, or declare the client public |
| yes | unset | on | Registered as a public client |
| yes | any | off | **Refused**: a public client needs PKCE (`OIDC_CODE_CHALLENGE`) |
| yes | set | on | **Refused**: contradictory configuration — remove the secret or the declaration |

Each refusal is logged once per provider per process, not on every readiness probe.

A public client's refresh token (with `OIDC_USE_REFRESH_TOKEN`) is redeemable with the
`client_id` alone. It is kept encrypted on the server-side session row either way; if your
provider offers refresh-token rotation, enable it for a public client.

### Claims and the UserInfo endpoint

A browser login reads its claims — the username (`OIDC_USERNAME_FIELD`), the display name
(`OIDC_DISPLAY_NAME_FIELD`), the groups (`OIDC_GROUPS_ATTRIBUTE`) and, with workspaces enabled,
the workspace claim (`OIDC_WORKSPACE_CLAIM_NAME`) — from the **ID token**, after it has been
validated (signature, issuer, audience, expiry, nonce).

Some providers, many academic and eduGAIN ones among them, release email, name or groups only
from the **UserInfo endpoint**. When an **identity** claim — the username or display name — is
missing from the ID token and the provider's discovery document advertises a
`userinfo_endpoint`, the callback calls that endpoint once with the login's access token, through
the same provider's client (same TLS settings and timeouts).

The **groups and workspace claims** decide who may log in, who is an administrator and which
workspaces a user joins, so by default they come from the ID token alone: they are never read
from UserInfo, and a missing one does not cause a UserInfo call. To let UserInfo supply them, set
`OIDC_USERINFO_GROUPS=true` (or `"userinfo_groups": true` on a registry entry). Then a missing
groups claim (without `OIDC_GROUP_DETECTION_PLUGIN`) or workspace claim (with workspaces enabled
and no `OIDC_WORKSPACE_DETECTION_PLUGIN`) also triggers the call, and is filled from the response.

- **Subject binding.** The UserInfo `sub` must equal the ID token's `sub` (OpenID Connect Core
  5.3.2). A response with no `sub` or another one refuses the login. An ID token without a `sub`
  has nothing to bind a response to, so UserInfo is not used for it.
- **Precedence.** The ID token always wins. UserInfo only fills claims the ID token does not
  carry, never replaces one, and never supplies claims describing the authentication itself
  (`iss`, `aud`, `exp`, `iat`, `nbf`, `nonce`, `azp`, `at_hash`, `sid`, `auth_time`, `acr`, `amr`
  and similar). `email_verified` is taken from UserInfo only together with `email`.
- **Username stability.** When the ID token yields a username, that username is used even if
  UserInfo carries a higher-priority `OIDC_USERNAME_FIELD` claim, so completing other claims never
  moves a user to a different account.
- **Failure.** If the call fails — network error, non-2xx status, or a body that is not a JSON
  object (a signed or encrypted `application/jwt` response is not accepted) — the login continues
  with the ID token's claims, and fails as before if those are not enough.

Bearer-token authentication does not call the UserInfo endpoint; it reads the claims of the
presented token.
