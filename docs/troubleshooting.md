---
title: "Troubleshooting"
description: "Fixes for login failures at the callback, Entra ID setup, proxy and cookie problems, JWKS and bearer-token errors."
---

## Large responses fail behind a proxy with a response size limit

**Symptom.** Opening a large experiment, run comparison, metric chart or trace, or downloading a
large artifact, fails with a 5xx from the proxy, while smaller ones work. Cloud Run, for one,
refuses non-streamed HTTP/1 responses over [32 MiB](https://docs.cloud.google.com/run/quotas).

**Cause.** MLflow pages its reads by item count, not by size, so one page of runs with many tags,
or a single large trace, can go past the limit.

**What the plugin does.** A successful (`200`) response from MLflow that declares more than
16 MiB is sent without `Content-Length`, on any route, so [Uvicorn sends it chunked](https://uvicorn.dev/server-behavior/#http-headers)
and the proxy streams it through. The header is removed after the plugin's response filtering
has run, so the body, page token and authorization are unchanged. Smaller responses, `HEAD`,
range replies (`206`) and errors keep their length. A large download therefore shows no total
size in the browser while it runs.

MLflow still builds the whole page in memory; lower `max_results` if the server, not the proxy,
is the limit. A proxy that buffers whole responses rather than streaming chunks needs its own
limit raised.

## Login fails after returning from the identity provider

**Symptom.** Signing in at the identity provider works, but back on MLflow the login fails. The log
shows `OIDC token exchange error`, and the error may name `mismatching_state` ("CSRF Warning! State
not equal in request and response").

**Why.** The login is bound to the browser that started it. When MLflow redirects to the provider it
stores the per-login secrets — the PKCE verifier, the nonce, the redirect URI — in the session cookie.
When the browser comes back to `/callback`, those secrets must come back with it. If the cookie does
not arrive, or arrives for a different login, the exchange cannot be completed and the error is
`mismatching_state`.

Check, in this order:

1. **Start and finish on the same origin.** The browser must reach `/callback` on exactly the scheme,
   host and port it started the login on. `http://localhost:8080` and `http://127.0.0.1:8080` are
   different origins to a browser, and so are `http` and `https`. Browse MLflow at the same address
   that `OIDC_REDIRECT_URI` names, and register that same URI with the provider.
2. **Behind a reverse proxy**, either set `OIDC_REDIRECT_URI` to the public URL users browse, or
   leave it unset and set `TRUSTED_PROXIES` to the proxy's address so the callback URL is built
   from the forwarded host and scheme. Without `TRUSTED_PROXIES` the forwarded headers are ignored and
   the callback URL names the internal address. See [Reverse proxies](configuration.md#reverse-proxies).
3. **The cookie must be allowed back.**
   - With `SESSION_COOKIE_SECURE=true` the browser keeps the cookie only over `https`. Use it only
     when MLflow is served over `https`.
   - Keep `SESSION_COOKIE_SAMESITE=lax` (the default). The return from the provider is a cross-site
     navigation, and `strict` withholds the cookie on it.
4. **Every replica must share `SECRET_KEY`.** A cookie signed by one replica cannot be read by
   another. Without `SECRET_KEY` each process generates its own at startup and logs a warning.
5. **Each login can be completed once.** Refreshing the `/callback` page, or going back to it,
   replays an authorization code the provider has already accepted. Start the login again.

:::caution
**Upgrade first if you run a version older than 7.14.0.** Older versions retried a failed code
exchange, and the retry always ended in `mismatching_state`. That hid the real error — for
example the provider rejecting the code, or a signing key not being found. Current versions report
the original error.
:::

## Microsoft Entra ID (Azure AD)

A working minimal configuration, with groups from the ID token's *groups* claim (see *Groups* below
for names instead of IDs, which changes the last three lines):

```bash
OIDC_DISCOVERY_URL=https://login.microsoftonline.com/<tenant-id>/v2.0/.well-known/openid-configuration
OIDC_CLIENT_ID=<application (client) id>
OIDC_CLIENT_SECRET=<client secret>
OIDC_REDIRECT_URI=https://mlflow.example.com/callback
OIDC_SCOPE=openid profile email
OIDC_GROUP_NAME=<object id of the group allowed to log in>
OIDC_ADMIN_GROUP_NAME=<object id of the admin group>
```

- **Use the tenant-specific v2.0 discovery URL.** Put your tenant ID in the URL, not `common` or
  `organizations`. The multi-tenant endpoints publish an issuer template and a key set that do not
  line up with the tokens a single tenant issues, and the login fails with a key or issuer error.
- **Register the redirect URI under the "Web" platform** of the app registration, exactly as
  `OIDC_REDIRECT_URI` spells it. A "Single-page application" registration is for public clients; see
  [Public clients](oidc.md#public-clients) if you run without a client secret. Entra accepts
  `http://localhost` for development only.
- **Scopes** may be space- or comma-separated; both are sent to Entra space-separated (since 7.4.3).
- **Groups: by object ID or by name.** `OIDC_GROUP_NAME` and `OIDC_ADMIN_GROUP_NAME` must hold
  whatever the plugin receives, and that depends on where the groups come from:

  | Groups come from | Put in `OIDC_GROUP_NAME` and `OIDC_ADMIN_GROUP_NAME` |
  |---|---|
  | The ID token's *groups* claim (*Token configuration*) | Object IDs (GUIDs), which is what Entra sends. The local groups are then named by ID too |
  | The bundled Microsoft Graph plugin | Display names, exactly as Entra shows them. Object IDs never match |

  To use the plugin, grant the app two **delegated** Microsoft Graph permissions, `User.Read` and
  `GroupMember.Read.All` (this one needs admin consent), and request both in `OIDC_SCOPE`:

  ```bash
  OIDC_GROUP_DETECTION_PLUGIN=mlflow_oidc_auth.plugins.group_detection_microsoft_entra_id
  OIDC_SCOPE="openid profile email User.Read GroupMember.Read.All"
  OIDC_GROUP_NAME="MLflow Users"
  OIDC_ADMIN_GROUP_NAME="MLflow Admins"
  ```

  :::caution
  **Entra group names are not unique.** Anyone who can create a group in your tenant can create
  another one called "MLflow Users" or "MLflow Admins", join it, and sign in, in the second case as
  an MLflow administrator. The same goes for any name `OIDC_GROUP_NAME_PATTERN` matches, and for
  any group with permissions in MLflow. With this plugin, restrict group creation in Entra to
  people you trust with that. If you cannot, use the *groups* claim with object IDs instead.
  :::

  Switching an existing deployment from one source to the other changes the names of the local
  groups. Permissions granted to the old ones no longer reach anyone, so grant them again to the new
  ones.

  The plugin reads the signed-in user's groups from Microsoft Graph (`/me/memberOf`, all pages) with
  the login's access token. If Graph refuses, usually because a permission is not granted, not
  consented to or not in `OIDC_SCOPE`, the login fails with "Failed to update user/groups" and the
  server logs `Group detection plugin error`. A group whose name Graph does not return is skipped.
- **More than 200 groups.** Entra leaves the groups claim out of the ID token for users in too many
  groups and sends only a pointer to Graph. Those users fail the group check unless the Graph plugin
  above is configured.
- **Username.** The default `OIDC_USERNAME_FIELD=email,preferred_username` uses `email` when the
  account has one and falls back to the UPN in `preferred_username`. Accounts without a mailbox
  therefore log in under their UPN.

## Basic-auth requests are refused with 401

The client always receives the same generic 401, whatever went wrong, so a caller cannot tell a
wrong secret from an unknown account. The operator can: every rejected access-token credential is
logged at INFO (`Basic auth credentials rejected for '<username>' (<reason>)`) and recorded as an
`auth.denied_bad_credentials` audit event with `detail.reason` set to one of:

| Reason | Meaning |
|---|---|
| `unknown_user` | No such account |
| `unknown_token` | The account exists but holds no token with the presented prefix |
| `hash_mismatch` | The prefix matched a token of that user, but the secret is wrong |
| `expired` | The token matched but has expired |
| `malformed` | An empty or non-string secret |
| `invalid` | The store returned a plain failure with no reason (a store that predates the reasons) |

The username is the one the caller claimed; it may not exist or may belong to someone else, so
it is recorded as `detail.claimed_username` only when the store says the name is a real account. For an unknown account, or an empty secret (`malformed`), the field is `redacted(len=<16)`, `redacted(len=16-63)` or `redacted(len=64+)` — a length bucket only; no hash (a digest of a short string is a verifier) and no leading characters — in the log as well as the audit event. People paste passwords and tokens into the username field and no text heuristic can tell those from a name, so the rule is by fact; it costs no query, because the account lookup already happens in the credential check. The value is recorded in `detail`, never as the event's actor (which is `anonymous`) or
resource. `detail.client` carries the caller's address when known: the address forwarded by a trusted proxy when `TRUSTED_PROXIES` is configured and the connection comes from one, otherwise the direct peer (which behind a proxy is the proxy itself). The secret is never logged.

Audit events are rate-limited, separately from the other `auth.denied_*` events
(`auth.denied_unknown_user`, `auth.denied_inactive`, `auth.denied_lookup_error`,
`auth.denied_service_account_source`) so that rotating usernames cannot push those out: at most
one event per (claimed username, reason) per 60 seconds (the next event for that key carries `detail.repeats`, the number of failures suppressed since the previous one, so the volume of a guessing run against one account stays visible), and at most 30 events per 60 seconds in
total across all names. Failures for real accounts (300 events per window) and for made-up names (30) have separate budgets and
separate memory (`detail.accounts` on a suppression marker says which), so a flood of invented
usernames cannot hide repeated failures against a real account. The INFO log line is written only when an event is emitted; suppressed
repeats are logged at DEBUG.

The total cap exists so that rotating through made-up usernames cannot flood the log, but it could
also hide a real brute force among them. So when the cap is first exceeded in a window, one
`auth.denied_bad_credentials_suppressed` event (`detail.state` = `budget_exceeded`) is written with a
WARNING, and a second one (`detail.state` = `window_closed`, `detail.suppressed` = how many events were
dropped) is written by the first failed credential *after* that window has closed (there is no
timer, so on a quiet system it appears only when the next failure does). Seeing either means failed credentials
exceeded the budget: check the request log and the identity of the client addresses, not just the
audit trail.

## Bearer requests fail with 503 TEMPORARILY_UNAVAILABLE

The token was not judged, so nothing was granted and the client should retry (the response carries
`Retry-After`). An expired or malformed token is a 401, and so is a bad signature, except inside the 5-second key refresh window under the conditions stated below, where the token is not judged yet. The 503 means the identity
provider's signing keys could not be had, for one of these reasons:

- the discovery or JWKS fetch failed transiently (a connection error, a timeout, a handshake reset or broken body, a 5xx, 408, 425 or 429 answer from the key source, or a 200 whose body is not JSON or not the expected shape) — and callers fail
  fast with that error for up to 5 seconds afterwards rather than each retrying against an IdP
  that is down;
- a request waited longer than `2 * OIDC_HTTP_TIMEOUT_SECONDS + 5` seconds on a fetch already in
  progress;
- the bounded pool that performs fetches is full;
- only if you set them (both default to `0`, unbounded): the basic-auth verification queue (`BASIC_AUTH_MAX_QUEUED`) or the database-lookup queue (`AUTH_DB_MAX_QUEUED`) is full. A flood of bad credentials is what fills the first; under one, set `BASIC_AUTH_MAX_QUEUED` (for example `512`) so excess requests are shed with a 503 instead of queueing.

A key source that is misconfigured (an invalid URL, a certificate that does not verify or a hostname mismatch, a proxy authentication fault, a JSON discovery document without `jwks_uri`, or an answer with a 3xx status or a 4xx status other than 401, 403, 404, 408, 425 and 429, which is what a wrong URL looks like) is not retryable: tokens are refused with a 401 and an ERROR line (once a minute per source) names the provider; for a status answer it reads `the key source for ... answered <status>; check the URL`. Fix the provider's discovery or JWKS URL. A 5xx, 408, 425 or 429 answer, a connection failure and a 200 whose body is not JSON (an HTML page from a gateway in front of the source) stay retryable: a 503. A 401, 403 or 404 from a key source is also a 503 for the first 3 consecutive answers of that source (a gateway or an API server can answer them while its backend restarts or a route is not yet registered); from the 4th on, until the source serves a key set once, it is treated as a wrong URL (a 401 and the ERROR line above).

**An identity provider outage longer than `OIDC_JWKS_CACHE_TTL_SECONDS`** stops bearer traffic with `503` (not a `401`): when the cached keys expire and the source cannot be reached, no key is granted, because honouring keys past their time to live would keep accepting tokens signed by a key the provider may have retired. Clients that retry recover when the provider does. To ride out longer outages, raise `OIDC_JWKS_CACHE_TTL_SECONDS`; a larger value also delays how soon a retired signing key stops being accepted.

Tokens whose keys are already cached are unaffected, and the keys are refreshed at most once per key per 5 seconds (whether the fetch succeeded or failed). A token is a 401 only when a key set fetched after the request began still rejects it. The request whose own refresh fetch fails is not judged (503). Inside the window a token the held keys reject is answered `503` with `Retry-After` only if it could have been signed by a key rotated since they were fetched: its `iat`/`nbf` is within 60 seconds of the fetch or later, or its `kid` is unknown to them and it has no readable `iat`/`nbf`. A token whose time claims are all from before the fetch (with an unknown `kid`, a retired key), or a known `kid` with no `iat`/`nbf`, is a `401` at once. Clients should cap their retries on a `503` with `TEMPORARILY_UNAVAILABLE`: a token that keeps getting `503` for longer than one window (about 5 seconds) is answered `401`. A token signed with a newly rotated key can therefore wait up to 5 seconds after a previous refresh, and retries succeed. The window starts only when a refresh fetch actually runs (a refused attempt never renews it), so a sustained probe with tampered tokens delays a just-rotated key by at most one window (about 5 seconds) plus one fetch. Check that the IdP's discovery and JWKS URLs
are reachable from the server and `OIDC_HTTP_TIMEOUT_SECONDS`.

## Artifact downloads are slow

Check the MLflow version first. MLflow before 3.8 streamed proxied (`--serve-artifacts`) downloads
line by line, in chunks of a few hundred bytes. Under uvicorn, which this plugin always uses, a
100 MB model took around 40 seconds. The same server under gunicorn took a few seconds, so the
slowdown looked like it came from the plugin. MLflow 3.8.0 fixed it, and every plugin release
since 6.0.0 requires a fixed MLflow (issue #152).

On a current release, large downloads run at the same speed with and without the plugin.
Requests for many small files each pay the authentication and permission check. Give the server
enough `--workers` for the traffic you expect. For very large models, `--no-serve-artifacts` lets
clients read the bucket directly, at the cost of governing access through the bucket rather than
through this plugin. See [Performance baseline](performance-baseline.md#artifact-downloads) for the
measurements and the benchmark script.

## Links lose the path prefix behind a reverse proxy

**Symptom.** MLflow is served under a prefix (`https://example.com/mlflow/`), the proxy strips
it, and sign-in redirects, callback URLs or admin-UI links come back without the prefix — or
name the internal host instead of the public one.

**Cause.** `X-Forwarded-Prefix` (and `-Proto`, `-Host`, `-Port`, `-For`) are honoured only
from a connecting client inside `TRUSTED_PROXIES`. The default is empty: no proxy is trusted
and every forwarded header is ignored. A `TRUSTED_PROXIES` that names the wrong CIDR — the
load balancer's address as the server sees it, not the public one — has the same effect.

**Fix.** Set `TRUSTED_PROXIES` to the proxy's CIDR range and make the proxy send
`X-Forwarded-Prefix` with the prefix it strips. Auth and permission decisions then run on
the routed path (prefix removed), while login URLs and the dynamic redirect URI include
the prefix. `OIDC_REDIRECT_URI` overrides the callback URL for the `default` provider only;
named providers always derive theirs from the request. See
[Reverse proxies](configuration.md#reverse-proxies) and [Deployment](deployment.md).

A related trap: MLflow's own `--static-prefix` puts the prefix in the path instead. If it
covers a plugin route (`/oidc` covers `/oidc/ui`), that route starts requiring sign-in and
the server logs an error at startup naming it. Keep the static prefix off plugin paths.

## SAML sign-in fails at the callback

**Symptom.** The IdP posts back to `/callback/{provider_id}` and sign-in fails, while OIDC
providers on the same server work.

The SAML return is a cross-site form POST, so it never reads the session cookie —
`SESSION_COOKIE_SAMESITE` is not the knob here. Correlation uses a per-attempt binding
cookie (`HttpOnly; Secure; SameSite=None`, ten minutes, only its hash stored), gated by
`SAML_LOGIN_BINDING`: `auto` (the default) enables it only when `SESSION_COOKIE_SECURE` is
on. A binding-missing failure therefore usually means the deployment is not really on
`https` end to end — `SESSION_COOKIE_SECURE=true` while users browse over `http`, a proxy
terminating TLS without the server knowing, or a browser blocking the cookie. Fix the
scheme story first; `SAML_LOGIN_BINDING=off` exists for IdPs that cannot return the cookie,
at the cost of that binding check. See [SAML authentication](saml-auth.md#browser-binding).

## Works in the UI, denied from the API (workspaces)

**Symptom.** With workspaces enabled, a user sees an experiment in the UI but an API or SDK
call for it is denied — or the reverse.

The API selects the workspace with the `X-MLFLOW-WORKSPACE` header. A request that names a
workspace gets the workspace-permission fallback; a header-less request does not — it falls
back to `DEFAULT_MLFLOW_PERMISSION` (deny by default) for ordinary resources, even though
MLflow still serves it from the default workspace. So a client that forgets the header is
judged differently from the UI, which always sends it. Set the header in the client (the
MLflow client reads it from its workspace configuration), and check the answer with
[Check access](admin-ui.md#check-access) in the workspace the request names. The header is
ignored entirely when `MLFLOW_ENABLE_WORKSPACES` is off.

## Users are signed out sooner than the cookie lifetime

**Symptom.** Sessions end after an hour (or whatever the IdP's token lifetime is) although
`SESSION_COOKIE_MAX_AGE_SECONDS` defaults to 14 days.

A session dies at the earliest of: the cookie/session-row expiry, the IdP token's
`expires_at` (minus `OIDC_SESSION_EXPIRY_LEEWAY_SECONDS`, default 30), revocation, logout
or deactivation. Without a refresh token there is nothing to renew with, so the IdP's
lifetime wins. Set `OIDC_USE_REFRESH_TOKEN=true` (and make sure the provider issues refresh
tokens — see [Refresh tokens](oidc.md#refresh-tokens-from-providers-without-offline_access))
for silent renewal. The same symptom appears after rotating `SECRET_KEY` without setting
`SESSION_TOKEN_ENCRYPTION_KEY`: stored tokens become unreadable and the next IdP expiry
forces a fresh sign-in. That is fail-closed by design; set a stable
`SESSION_TOKEN_ENCRYPTION_KEY` before rotating `SECRET_KEY`.
