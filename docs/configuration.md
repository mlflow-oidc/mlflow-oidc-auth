# Configuration Reference

The application is configured through environment variables, `.env` files, or pluggable secret providers (AWS, Azure, Vault, Kubernetes). See [Configuration Providers](configuration-providers) for cloud-specific setup.

## Environment Variables

### OIDC Authentication

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `OIDC_DISCOVERY_URL` | String | *Required* | OIDC discovery endpoint URL (e.g., `https://idp.example.com/.well-known/openid-configuration`) |
| `OIDC_CLIENT_ID` | String | *Required* | Client ID registered with your OIDC provider |
| `OIDC_CLIENT_SECRET` | String | *Required unless `OIDC_PUBLIC_CLIENT`* | Client secret for your OIDC application. Leave it unset only for a client declared public with `OIDC_PUBLIC_CLIENT=true` — see [Public clients](#public-clients). Unset without that declaration, the client is not registered and an error names it |
| `OIDC_PUBLIC_CLIENT` | Boolean | `false` | Declare the client a **public client**: one the provider issued without a client secret. It is registered with no secret, and PKCE (`OIDC_CODE_CHALLENGE`, on by default) authenticates the token exchange instead. Requires PKCE, and refuses an `OIDC_CLIENT_SECRET` set alongside it — both are errors that leave the client unregistered. See [Public clients](#public-clients) |
| `OIDC_POST_LOGOUT_REDIRECT` | Boolean | `true` | Whether RP-initiated logout sends `post_logout_redirect_uri` (the `/oidc/ui/auth` page) to the provider's `end_session_endpoint`. `client_id` and `id_token_hint` are sent either way. Set `false` for providers that offer no way to register a post-logout redirect URI and show an error page for an unregistered one: under OIDC RP-Initiated Logout 1.0 the parameter is optional, so the provider ends its session and shows its own logged-out page. Applies to the default and every named OIDC provider unless the provider sets `post_logout_redirect` itself (see [Provider registry fields](#provider-registry-fields)). The MLflow session is cleared in both modes. Parsing is deliberate for a default-on flag: `true`, `1`, `t` keep it on; `false`, `0`, `f`, `no`, `off`, `n` turn it off (all case-insensitive, surrounding whitespace ignored); unset or an empty value keeps it on silently; any other value keeps it on and logs one startup warning naming the key and only the value's length, never the value |
| `OIDC_REDIRECT_URI` | String | Auto-detected | Redirect URI for the OIDC callback (`/callback`). If not set, calculated dynamically from proxy headers, which works correctly behind reverse proxies once `TRUSTED_PROXIES` is set. Users must browse MLflow on the same origin as this URI, or login fails at the callback — see [Troubleshooting](troubleshooting#login-fails-after-returning-from-the-identity-provider) |
| `OIDC_SCOPE` | String | `openid,email,profile` | Comma-separated list of OIDC scopes to request |
| `OIDC_AUTHORIZE_PARAMS` | JSON object | unset | Extra parameters sent on every authorization request of the synthesised `default` provider, as a JSON object of string values, e.g. `{"access_type": "offline", "prompt": "consent"}`. The same as the registry field [`authorize_params`](#provider-registry-fields), with the same refused names. Unlike a registry entry, an invalid value does not disable the provider: the parameters are dropped and an error is logged |
| `OIDC_AUDIENCE` | String | None | Expected JWT `aud` claim value (e.g., your client ID or API identifier). When set, bearer tokens are rejected if the `aud` claim doesn't match. Recommended for production to prevent token confusion attacks |
| `OIDC_ISSUER` | String | None | Expected JWT `iss` claim value. When set, tokens whose issuer does not match are rejected. Also a required precondition for `OIDC_PROVISION_ON_BEARER_AUTH` |
| `OIDC_PROVISION_ON_BEARER_AUTH` | Boolean | `false` | Auto-create a permission record on first bearer-token authentication for API-first users who never logged in via the browser (fixes ownerless resources, issue #262). Requires **both** `OIDC_AUDIENCE` and `OIDC_ISSUER` set. Provisioned users are **non-admin** and are treated as interactive login from the same provider would treat them: the same group-authorization gate (an admin group name admits only through a provider with `admin_source: claims`), no account for a provider whose `provisioning` is not `jit`, and the same group membership — namespaced as `<provider-id>:<group>` for any provider but `default`, and none for `group_sync: none`. **Note:** unlike browser login (which reads groups from the ID token, or from the UserInfo endpoint with `OIDC_USERINFO_GROUPS` — see [Claims and the UserInfo endpoint](#claims-and-the-userinfo-endpoint)), the bearer path resolves groups from the token itself — the access token must carry the groups claim (or `OIDC_GROUP_DETECTION_PLUGIN` must accept the presented JWT), otherwise the user fails the group gate and is not provisioned (they continue to be denied creation, never silently over-granted) |
| `OIDC_TRUST_BEARER_GROUP_CLAIMS` | Boolean | `false` | Whether a bearer token may confer **admin** (via `OIDC_ADMIN_GROUP_NAME` membership in its group claim). Default false: admin is never granted from a token. Only enable if the IdP — not the token subject — controls the groups claim on audience-restricted tokens |
| `OIDC_PROVIDER_DISPLAY_NAME` | String | `Login with OIDC` | Display name shown on the login page button |
| `OIDC_GROUPS_ATTRIBUTE` | String | `groups` | Claim that contains the user's group memberships, read from the ID token — or, with `OIDC_USERINFO_GROUPS`, from the UserInfo response when the ID token lacks it (see [Claims and the UserInfo endpoint](#claims-and-the-userinfo-endpoint)) |
| `OIDC_USERINFO_GROUPS` | Boolean | `false` | Let the groups claim (`OIDC_GROUPS_ATTRIBUTE`) and the workspace claim (`OIDC_WORKSPACE_CLAIM_NAME`) be read from the provider's UserInfo endpoint when the ID token lacks them. Off by default: those claims decide who may log in, who is an administrator and which workspaces a user joins, so they come from the ID token alone unless you opt in. Identity claims are completed from UserInfo either way. Registry equivalent: `userinfo_groups`. See [Claims and the UserInfo endpoint](#claims-and-the-userinfo-endpoint) |
| `OIDC_USERNAME_FIELD` | String | `email,preferred_username` | Comma-separated list of userinfo/token claim names tried in order to resolve the login identity. The first non-empty string field wins and is lowercased. Use this when your IdP shouldn't be identified by email (e.g. it may be reassigned) or when you want a stable claim like `sub` instead. **Note:** leaving this effectively empty logs a startup warning — no login or bearer-token authentication could ever resolve a username |
| `OIDC_DISPLAY_NAME_FIELD` | String | `name` | Comma-separated list of userinfo/token claim names tried in order to resolve the human-readable display name shown in the UI. The first non-empty string field wins. **Note:** leaving this effectively empty logs a startup warning — no login could ever resolve a display name |
| `OIDC_SESSION_EXPIRY_LEEWAY_SECONDS` | Integer | `30` | Clock-skew leeway applied to the IdP-issued token expiry. Sessions are rejected once `now >= expires_at - leeway`, forcing the user back through the OIDC login flow so IdP-side changes (deactivation, group changes, MFA enrollment) take effect within the token's lifetime instead of waiting for the cookie TTL |
| `OIDC_USE_REFRESH_TOKEN` | Boolean | `false` | When `true`, request `offline_access` and persist the refresh token in the session so expired sessions are silently refreshed against the IdP without forcing a visible login. `offline_access` is left out for a provider whose discovery document lists `scopes_supported` without it — such a provider rejects the scope — and a warning is logged once; a provider that asks for offline access its own way gets it through `authorize_params` (see [Refresh tokens from providers without `offline_access`](#refresh-tokens-from-providers-without-offline_access)). An `offline_access` written into `OIDC_SCOPE` is always sent. Disabled by default because many enterprises require additional approval for `offline_access`. The refresh token is kept encrypted on the server-side session row, never in the cookie (see [Sessions](#sessions)), and concurrent requests on an expired session exchange it exactly once, so IdPs with refresh-token rotation and reuse detection do not end the session |

### Provider registry fields

Per-provider fields set on an entry in `AUTH_PROVIDERS` / `AUTH_PROVIDERS_FILE` (a JSON array of provider objects). The flat `OIDC_*` variables above describe a single synthesised `default` provider.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `authorize_params` | Object | `{}` | `oidc` providers only. Extra parameters sent on every authorization request to this provider, as a JSON object of string values — for what a provider needs beyond the standard request, such as `access_type`, `prompt`, `login_hint`, `domain_hint` or `acr_values`. Refused at load, together with the whole entry: a non-string value, and any parameter the login flow sets itself (`state`, `nonce`, `redirect_uri`, `client_id`, `response_type`, `response_mode`, `scope`, `code_challenge`, `code_challenge_method`, `code_verifier`, `request`, `request_uri`, in any letter case), since replacing one would remove a protection, and the names of the OAuth library's own arguments (`url`, `uri`, `client`, `authorization_endpoint`, `self`), which would break every login. For the synthesised `default` provider it comes from `OIDC_AUTHORIZE_PARAMS` |
| `post_logout_redirect` | Boolean | the global `OIDC_POST_LOGOUT_REDIRECT` | `oidc` providers only. Whether RP-initiated logout at this provider sends `post_logout_redirect_uri`. Set `false` on a provider that cannot register a post-logout redirect URI while others in the same registry can; set `true` to keep it for one provider when the global flag is off. When absent the provider follows `OIDC_POST_LOGOUT_REDIRECT`, as the synthesised `default` provider always does. Must be a JSON boolean (`"false"` is refused); set on a `saml` or `k8s` provider the entry is refused at load |
| `public_client` | Boolean | `false` | Declare this OIDC provider a **public client**, registered without a client secret and authenticated by PKCE instead. The same rules as `OIDC_PUBLIC_CLIENT`: requires PKCE, and refuses a secret (`OIDC_CLIENT_SECRET_<PROVIDER_ID>`) configured alongside it. Without it, a provider with no secret is not registered. Accepted only on `oidc` providers; set on `saml` or `k8s` the entry is refused at load. Must be a JSON boolean (`"true"` is refused). For the synthesised `default` provider it comes from `OIDC_PUBLIC_CLIENT`. See [Public clients](#public-clients) |
| `bearer_adopts_unbound_accounts` | Boolean | `false` | `oidc` providers other than `default` only. Let this provider's bearer tokens reach an existing non-admin person's account that no identity has ever been recorded for — typically one its bearer provisioning created before identities were bound — and bind it to the token's `(provider, sub)` on first use, after which only that identity reaches it. Never an account in an email domain whose accounts belong to another provider (unless listed in its `allowed_email_domains`), and never one carrying the identity migration's placeholder: for an account from before identities were recorded, an administrator removes the placeholder first (`DELETE /api/2.0/mlflow/users/{username}/identities`). Off by default. Turn it on for a CI or service-principal issuer whose accounts predate this release. Must be a JSON `true` or `false` |
| `userinfo_groups` | Boolean | `false` | `oidc` providers only. Let this provider's UserInfo endpoint supply the groups and workspace claims when the ID token lacks them. The same rules as `OIDC_USERINFO_GROUPS`, which sets it for the synthesised `default` provider. Must be a JSON `true` or `false` (a string such as `"true"` is rejected), and is rejected on a `saml` or `k8s` provider. See [Claims and the UserInfo endpoint](#claims-and-the-userinfo-endpoint) |
| `interactive` | Boolean | `true` for `oidc` and `saml`, `false` for `k8s` | Whether the provider carries a browser login and appears on the login page. Set `false` on an `oidc` provider that only issues tokens to workloads — a service principal's client-credentials tokens or a CI workload-identity issuer. A bearer token from a non-interactive provider authenticates normally but is refused (`403`) by every endpoint that issues an access token. Must be a JSON boolean; `true` on a `k8s` provider is refused at load. See [Programmatic access](programmatic-access#idp-client-credentials-and-workload-identity) |
| `allow_tokens_without_expiry` | Boolean | `false` | Accept a bearer token that carries no `exp` claim. By default every provider — including the synthesised `default` one — refuses such a token, because nothing else would ever make it stop working. Accepted only on token providers (`oidc`, `k8s`); set on `saml` or any other type the entry is refused at load. Must be a JSON boolean (`"true"` is refused). Waives only a *missing* `exp`: a present `exp` in the past, the issuer, the audience and the signature are all still enforced. Setting it logs a warning at startup. Intended for legacy Kubernetes service-account tokens — see [Kubernetes service accounts](kubernetes-auth#tokens-without-an-expiry) |

**Bearer tokens with more than one provider.** When the registry holds more than one provider of
any type — two OIDC providers, SAML beside an OIDC provider, or the `default` provider beside a
Kubernetes one — a bearer token is held to the same identity decision as a browser login from its
provider: the identity `(provider, sub)` decides which user it reaches, never the email or
username it carries. A bound identity reaches only its own user; an account another provider's
identity owns is refused; an account from before identities were recorded can be reached only
through the `default` provider; and a token from any other provider without a `sub` is refused.
A service account is reached only the way its sign-in source says, with one provider or with none
(see [Programmatic access](programmatic-access#automation-oidc-service-accounts)).
A token whose identity has no account yet is accepted only once `OIDC_PROVISION_ON_BEARER_AUTH`
has created the account and bound it to that identity, as a login binds it. An account this provider's
bearer provisioning created before this release is unbound and is refused, unless the provider sets
`bearer_adopts_unbound_accounts`. An administrator can list and remove a user's identity bindings
(`GET`/`DELETE /api/2.0/mlflow/users/{username}/identities`) when a subject changes — a re-created
client, or a CI workflow that now issues a different `sub`. Decisions are cached
for `PERMISSION_CACHE_TTL_SECONDS` (not a decision to create an account) and flushed when a user
is deleted or an identity is bound — on every replica with the Redis cache backend, on the replica
that made the change with the local one, where other replicas' entries expire with the TTL.
With a single provider, bearer authentication is unchanged.

**A provider cannot claim another provider's email domain.** A provider other than `default`
may not create an account (at login, or on first bearer authentication) named by an email
address in a domain whose existing accounts belong to another provider — accounts with no bound
identity count as `default`'s. Creating it would bind the address to that provider for good and
lock out its real owner. It needs no configuration: a domain belongs to whoever's accounts are in
it. Always allowed: usernames that are not email addresses (Kubernetes service accounts, workload
names), a domain listed in the provider's own `allowed_email_domains`, and a domain with no
accounts yet or only this provider's. The rule reacts to domains that already have accounts: in a domain no
one has used yet, the first provider to create an account owns it. For a domain you must reserve
before anyone signs in, use `identity_binding: email` with `allowed_email_domains` on the provider
that should own it, or have accounts created there first (for example by SCIM).

> **Upgrading:** where several providers serve the same directory — an OIDC and a SAML entry for
> one IdP, say — list the shared domain in `allowed_email_domains` on every provider other than
> `default` (SAML entries accept it too). Otherwise a user's first login through such a provider is
> refused once the domain holds accounts from another; the refusal is logged and audited, naming
> the domain and the setting.

### SAML provider fields

Fields for an entry with `"type": "saml"` (requires the `[saml]` extra). They are refused on any other type, and a SAML entry refuses the bearer-token fields (`audience`, `issuer`, `discovery_url`, `client_id`, `allowed_algorithms`, `allow_tokens_without_expiry`, and the Kubernetes key fields) as well as `identity_binding: email`. See [SAML Authentication](saml-auth).

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `entity_id` | String | **required** | This SP's entity id. Every assertion must name it in an `AudienceRestriction` |
| `idp_entity_id` | String | **required** | The IdP's entity id; the `Issuer` of every Response and assertion must equal it |
| `idp_sso_url` | String (https) | required unless `idp_metadata_url` supplies it | The IdP's HTTP-Redirect SingleSignOnService |
| `idp_slo_url` | String (https) | None | The IdP's HTTP-Redirect SingleLogoutService. Without it `/logout` ends only the local session and IdP-initiated logout is refused |
| `idp_x509_cert` | String or list | required unless `idp_metadata_url` supplies it | The IdP's signing certificate(s), PEM or bare base64. A list accepts any of them, for a rotation |
| `idp_metadata_url` | String (https) | None | IdP metadata, fetched once at startup (10 s timeout, 1 MiB, no redirects) to fill whichever of the certificate and endpoints are not configured. A failed fetch drops the provider |
| `sp_x509_cert` | String | None | This SP's signing certificate, published in its metadata. Must match the private key |
| `sp_private_key` | String | None | Unencrypted RSA private key (PEM) for `sp_x509_cert`. Never logged. Mutually exclusive with `sp_private_key_file` |
| `sp_private_key_file` | String | None | Path to that key, read at startup |
| `sign_requests` | Boolean | `false` | Sign AuthnRequests, LogoutRequests and LogoutResponses (RSA-SHA256). Requires the SP certificate and key |
| `want_assertions_signed` | Boolean | `true` | Require the assertion itself to be signed |
| `want_response_signed` | Boolean | `false` | Require the enclosing Response to be signed. At least one of the two must be `true` |
| `clock_skew_seconds` | Integer | `60` | Allowance on the assertion's `NotBefore` / `NotOnOrAfter`, 0–300 |
| `name_id_format` | String | `urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress` | The `NameIDPolicy` format requested |
| `attribute_username` | String | `email` | Attribute naming the local account; falls back to the NameID |
| `attribute_groups` | String | `groups` | Attribute carrying group names |
| `attribute_display_name` | String | `displayName` | Attribute carrying the display name |

### Group and Access Control

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `OIDC_GROUP_NAME` | String | `mlflow` | Comma-separated list of allowed group names, matched exactly. Users must belong to at least one of these groups, match `OIDC_GROUP_NAME_PATTERN`, or be in an admin group to log in. A name containing `*`, `?` or `[` still means only itself. **Note:** leaving both this and `OIDC_GROUP_NAME_PATTERN` effectively empty logs a startup warning — no user could ever be recognized as a member of an allowed group |
| `OIDC_GROUP_NAME_PATTERN` | String | *(empty)* | Comma-separated list of case-sensitive shell-style patterns (`*`, `?`, `[...]`) for allowed groups, e.g. `mlflow-*` to admit every team group without listing each one. Opt-in: empty by default, so existing deployments admit exactly what they did. Checked after `OIDC_GROUP_NAME`; a login admitted by a pattern is audited as `auth.admitted_by_group_pattern` with the pattern and the matching group. A pattern never confers admin rights — `OIDC_ADMIN_GROUP_NAME` stays exact. A pattern of only `*` admits every user whose token carries any group at all and logs a startup warning |
| `OIDC_ADMIN_GROUP_NAME` | String | `mlflow-admin` | Comma-separated list of admin groups. Members have full admin privileges and bypass all permission checks. **Note:** leaving this effectively empty logs a startup warning — no user could ever be granted admin access via group membership |
| `OIDC_GROUP_DETECTION_PLUGIN` | String | None | Python module path for a custom group detection plugin. When set, groups are extracted from the access token using this plugin instead of the ID token's groups attribute. The plugin must expose `get_user_groups(access_token)`. If its signature also declares a `token_response` parameter (or accepts `**kwargs`), it is additionally called with `token_response=` — on interactive login this is the full authlib token response (`id_token`, `access_token`, `userinfo`, etc.); on the bearer-token path it is `{"access_token": <token>, "claims": <validated JWT claims>}`. Detected once per plugin via `inspect.signature` and cached, so a plugin written against the original single-argument signature keeps working unchanged (issue #250). The plugin runs on its own thread, never on the server's event loop, with a 30-second deadline, and at most 8 group-detection calls (interactive login and bearer first use together) are alive at once; a call waits for a free one within the same deadline. On interactive login a plugin that raises refuses that login ("Failed to update user/groups"), and one that does not finish in time or finds no slot refuses it with "Sign-in is busy right now; please try again in a moment"; on the bearer path see `AUTH_PROVISION_MAX_QUEUED` |

Both settings apply to browser login (OIDC and SAML) and to bearer auto-provisioning. They are evaluated locally against the groups the provider already asserted, so they add no provider API call. Empty and non-string claim values are ignored, and a claim with no usable group admits nobody. After a successful login every valid group in the claim is synchronised to the authorization database, not only the one that matched. With several providers, names and patterns are matched against the group names each provider sends, so a partner IdP whose groups match `mlflow-*` is admitted too — scope patterns to names you control.

### Permissions

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `DEFAULT_MLFLOW_PERMISSION` | String | `NO_PERMISSIONS` | Default permission level when no explicit permission is found (deny by default since v7.6.0; it was `MANAGE` before). Options: `READ`, `USE`, `EDIT`, `MANAGE`, `NO_PERMISSIONS`. See [Permissions](permissions) |
| `PERMISSION_SOURCE_ORDER` | String | `user,group,regex,group-regex` | Comma-separated order for evaluating permission sources. The first source with a matching permission wins. See [Permissions](permissions#permission-source-order) |
| `RESTRICT_RESOURCE_CREATION` | Boolean | `false` | When enabled, require EDIT+ permission (via name regex / group-regex, with a workspace fallback) to create experiments and registered models. **Note:** ineffective on its own if `DEFAULT_MLFLOW_PERMISSION` is `EDIT` or `MANAGE`. It works with the default `NO_PERMISSIONS` and with `READ` or `USE`, since none of those can create; or use workspaces. Off by default, matching upstream MLflow. See [Resource Creation Authorization](permissions#resource-creation-authorization) |
| `RESTRICT_USER_AND_GROUP_LISTING` | Boolean | `false` | When enabled, a non-admin is listed only itself, its groups and the members of the workspaces it manages, the workspace member lists need `MANAGE` instead of `READ`, and grant dialogs take a typed name. Admins always see everyone. It hides the directory, not every name: see [Restricting user and group listing](permissions#restricting-user-and-group-listing) for what stays visible |
| `RESTRICT_GRANTS_TO_WORKSPACE_MEMBERS` | Boolean | `false` | Only with `MLFLOW_ENABLE_WORKSPACES=true`. When enabled, a non-admin may create or update a user or group grant on a resource (experiment, scorer, registered model, prompt, MCP server, skill) only for a grantee holding at least `READ` on the resource's workspace; otherwise `403`. Admins are not restricted and existing grants keep working. See [Keeping grants within a workspace](permissions#keeping-grants-within-a-workspace) |

### Database

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `OIDC_USERS_DB_URI` | String | `sqlite:///auth.db` | Database connection URI for user/permission storage. Supports SQLite, PostgreSQL, MySQL, and any SQLAlchemy-compatible database |
| `OIDC_ALEMBIC_VERSION_TABLE` | String | `alembic_version` | Alembic migration version table name. Change this if you need to avoid conflicts with other Alembic-managed schemas in the same database |

### Security

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `SECRET_KEY` | String | Auto-generated | Secret key used to sign session cookies. **All replicas must share the same value** in multi-instance deployments. If not set, a random key is generated on startup and a warning is logged — sessions will not survive restarts or work across replicas |
| `BASIC_AUTH_MAX_QUEUED` | Integer | `0` | Opt-in bound on the basic-auth verification queue. While the verification queue is full, every basic-auth request (junk and genuine candidates alike) is refused with the same retryable 503, decided once before the lookup, so the answer says nothing about the account. A request that passed that check is then queued without a second look at the bound, so the queue can exceed `BASIC_AUTH_MAX_QUEUED` by the requests that passed while it was being looked up (a small overshoot). Bounds both basic-auth stages: the lookup query (2 threads) and the verification (1 thread). Credentials are verified one at a time off the event loop; with a positive value, that many more may wait in each and the next gets a retryable 503 (never a 401). `0` (default) is unbounded. Only a credential whose account and token prefix match is hashed, on the single verification thread (this queue); junk costs one cheap query and a timer that holds no thread. Set it (for example `512`) if a flood of guessed usernames with matching prefixes could otherwise queue without limit. While a prefix-less legacy secret exists for a username, any prefix-less password for that username costs one legacy hash on the verifier: set this and migrate those users to access tokens. A negative value is refused at start-up. There is no per-client limit |
| `AUTH_DB_MAX_QUEUED` | Integer | `0` | Opt-in bound on the queue of the bearer and auth-facts database lookups (a pool of up to 8 threads, 5 with the default database pool, `mlflow-oidc-auth-db`; the basic-auth lookup is bounded by `BASIC_AUTH_MAX_QUEUED`; the session lookup behind a browser cookie shares this queue, so a bound sheds session lookups too). With a positive value, that many more may wait and the next gets a retryable 503 (HTML for page navigations, JSON for `/api`, `/ajax-api` and subresources). `0` (default) is unbounded. First-use provisioning, adoption and binding have their own 2-thread pool, bounded by `AUTH_PROVISION_MAX_QUEUED`. A negative value is refused at start-up |
| `AUTH_PROVISION_MAX_QUEUED` | Integer | `0` | Opt-in bound on the queue of first-use provisioning of bearer-token users, first-use adoption of an unbound account (`bearer_adopts_unbound_accounts`) and the first binding of an external service account (a pool of 2 threads). Past it the request gets a retryable `503`, as does one that waits more than 30 seconds. Policy declining to create an account (no authorized group, an under-scoped token, a provider that does not provision just in time), and another identity owning the name, are remembered for 30 seconds per provider, username and subject, and repeats get the same answer without reaching the pool or calling the plugin (this includes a single provider with `creating` false: the account is simply looked up next and is not there); a user newly authorised in the IdP can therefore wait up to 30 seconds. A provisioning that did not finish (a plugin raised, a write failed) is refused for that request only and not remembered. The group-detection plugin runs on its own daemon thread, outside the provisioning pool and its lock, with a 30-second deadline (a hung call is abandoned and answered with the retryable `503`); at most 8 abandoned or running calls may exist at once, and a further request waits for a free slot, within the same 30-second deadline, and is refused with the `503` only if none frees up in time. `0` (default) is unbounded; a negative value is refused at start-up |
| `TRUSTED_PROXIES` | String (CSV) | Empty (trust no proxy) | Comma-separated list of trusted proxy IP addresses or CIDR ranges (e.g., `10.0.0.0/8,172.16.0.0/12`). `X-Forwarded-*` and `X-Real-IP` headers are honoured only from a connecting client inside one of these ranges and ignored from every other client; a value with no valid entry trusts no client. When empty, no proxy is trusted: the headers are ignored from every client and this is logged once at startup. **A deployment behind a reverse proxy must set this** to the proxy's address or range — see [Reverse proxies](#reverse-proxies) |
| `AUTOMATIC_LOGIN_REDIRECT` | Boolean | `false` | When `true`, unauthenticated browser requests are automatically redirected to the OIDC login page instead of showing the login UI |

### UI Behavior

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `EXTEND_MLFLOW_MENU` | Boolean | `true` | Inject sign-in/sign-out links and permission management navigation into MLflow's built-in UI |
| `EXTEND_MLFLOW_REAUTH` | Boolean | `true` | Inject a small script into MLflow's UI that, on any 401 response, sends the browser to the login flow under the deployment's base path and returns it to the current page (hash included) afterwards. The target is the provider picker (`oidc/ui/auth`), or the default provider's `/login` when `AUTOMATIC_LOGIN_REDIRECT` is on, the same choice the middleware makes for an unauthenticated page load. Without this, an expired session leaves the SPA rendering empty pages until a manual force-reload, because React Router intercepts URL-bar navigations as soft routing |
| `EXTEND_MLFLOW_REDIRECT_ADMIN` | Boolean | `true` | Inject a small script into MLflow's UI that sends MLflow's built-in admin pages (`#/admin`, `#/admin/users/<name>`, `#/admin/roles/...`, `#/admin/ws?workspace=<name>`, `#/account`) to the matching page of this plugin's UI under `oidc/ui/`. Those pages are built for MLflow's own basic-auth RBAC and fail against this plugin. The redirect grants nothing: the target page applies its own authorization. It is injected only while `EXTEND_MLFLOW_MENU` or `EXTEND_MLFLOW_REAUTH` is on, so turning both off leaves MLflow's `index.html` untouched |
| `DEFAULT_LANDING_PAGE_IS_PERMISSIONS` | Boolean | `true` | Use the permissions management page as the default landing page in the admin UI |

### Feature Flags

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `OIDC_GEN_AI_GATEWAY_ENABLED` | Boolean | `true` | Enable AI Gateway permission management in the admin UI and API. Disable if you don't use MLflow AI Gateway |
| `MLFLOW_ENABLE_WORKSPACES` | Boolean | `false` | Enable workspace (multi-tenant) support. See [Workspaces](workspaces) |
| `MLFLOW_SERVER_ENABLE_MCP` | Boolean | `false` | MLflow's own setting (3.19+; needs `pip install 'mlflow[mcp]'`): serve MLflow's tracking tools to AI assistants at `/mcp`. See [AI assistants](programmatic-access#ai-assistants-mcp) |
| `ENABLE_API_DOCS` | Boolean | `false` | Enable OpenAPI documentation at `/openapi.json`, Swagger UI at `/docs`, and ReDoc at `/redoc` |

### Request handling

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `WSGI_THREADS` | Integer | `4` | Threads per server process (uvicorn worker) that run MLflow's Flask requests. A long request, such as a large `runs/search` or a large query result that a slow client reads, then holds only its own thread, and other requests of the process go on. Each request in flight holds its response in memory, and Python runs one thread's code at a time, so a higher value adds memory and makes CPU-heavy requests slower each, without serving more of them. Must be a positive integer; another value logs a warning and uses `4`. Each running request can hold a database connection to the plugin's database and one to MLflow's tracking database. SQLAlchemy's default pool, 5 connections plus 10 overflow, covers about 10 threads; above that, raise `OIDC_DB_POOL_SIZE` and MLflow's `MLFLOW_SQLALCHEMYSTORE_POOL_SIZE` with it. A download or other streamed response holds a thread only while a part of it is read, for up to four times `WSGI_THREADS` of them at once; any more hold one each. A client that stops reading any other large response keeps its thread until the connection closes, as Uvicorn has no send timeout: with as many such connections as threads, the process's other Flask requests wait. A proxy that buffers responses (such as nginx with `proxy_buffering on`, its default) reads them for such a client, up to its buffer limit (for nginx, `proxy_max_temp_file_size`, 1 GiB by default). With workspaces enabled, an admin's demo data generation runs alone, because MLflow sets `MLFLOW_WORKSPACE` for the whole process while it runs: it waits up to 10 seconds for the other requests to finish, Flask and FastAPI-native alike (a streamed response counts until its last byte), new ones waiting meanwhile without holding a thread (`/health`, `/version` and static assets such as `/static-files/` and the admin UI still answer), and answers `503` if they have not. Any authenticated client that stops reading a large response can make it wait out those 10 seconds |
| `OIDC_DB_POOL_SIZE` | Integer | SQLAlchemy default (`5`) | Connections kept open per server process to the plugin's database. `0` uses the default. SQLite ignores it |
| `OIDC_DB_POOL_MAX_OVERFLOW` | Integer | SQLAlchemy default (`10`) | Extra connections per server process beyond `OIDC_DB_POOL_SIZE` at peak. `0` uses the default. SQLite ignores it |
| `OIDC_DB_POOL_RECYCLE_SECONDS` | Integer | SQLAlchemy default (never) | Replace a pooled connection to the plugin's database after this many seconds, for databases or proxies that close idle connections. `0` uses the default |


**Database pool sizing for authentication.** Every authentication pool has a fixed 30-second deadline per request, after which the request is answered with the retryable `503` (never a `401`) and its work is dropped if it has not started: the bearer and auth-facts lookups (`mlflow-oidc-auth-db`, bounded by `AUTH_DB_MAX_QUEUED`), first-use provisioning, adoption and binding (2 threads, bounded by `AUTH_PROVISION_MAX_QUEUED`; a per-username lock held by a hung group-detection plugin is waited for at most the caller's remaining time, within the same 30 seconds), the basic-auth lookup query (2 threads) and, separately, the basic-auth verification (1 thread), both bounded by `BASIC_AUTH_MAX_QUEUED`. The authentication path uses up to 8 threads for user lookups (`mlflow-oidc-auth-db`), 2 for first-use provisioning, 2 for the basic-auth lookup query and 1 for basic-auth hash verification, each holding a connection while it works. The lookup threads are `min(8, OIDC_DB_POOL_SIZE + OIDC_DB_POOL_MAX_OVERFLOW - 10)`, never below 1: 5 connections are held back for the other 5 authentication threads and 5 for the rest of the process. With the default SQLAlchemy pool (`OIDC_DB_POOL_SIZE` 5 plus `OIDC_DB_POOL_MAX_OVERFLOW` 10 = 15 connections) that is 5 lookup threads; a pool of 18 or more gives all 8. When the pool is smaller than 13 (fewer than 3 lookup threads) the server logs a start-up WARNING recommending a larger one; the default pool does not warn. Raise `OIDC_DB_POOL_SIZE` and `OIDC_DB_POOL_MAX_OVERFLOW` (for example to 20 and 20) on a busy server. A request that cannot get a connection within the pool timeout, or finds the database unreachable, is answered with a retryable `503`, not a `401`. `AUTH_DB_MAX_QUEUED` bounds the queue of the bearer, auth-facts and session lookups (not the basic-auth stages, which `BASIC_AUTH_MAX_QUEUED` bounds). The basic-auth verifier holds no connection while it hashes: its lookup stage reads the row and releases the connection before the verification thread starts. On SQLite the pool settings are ignored: a file database gets SQLAlchemy's default pool of 15 connections (5 lookup threads), an in-memory one keeps a connection per thread (8 lookup threads), and the pool warning is logged only if fewer than 3 lookup threads would result.

### Caching

The plugin uses TTL caches to avoid repeated database lookups on every request. Two independent caches exist: one for OIDC/JWT key material and one for permission resolution results.

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `OIDC_JWKS_CACHE_TTL_SECONDS` | Integer | `300` | Time-to-live (seconds) for the JWKS key set cache. The OIDC provider's signing keys are fetched once and cached for this duration. Expired keys are never used: an identity provider outage longer than this stops bearer traffic with a `503` until the provider answers, so raise it to ride out longer outages (a larger value also delays when a retired signing key stops being accepted). This is always a local in-process cache (not affected by `CACHE_BACKEND`) because JWKS data is identical across replicas |
| `OIDC_HTTP_TIMEOUT_SECONDS` | Integer | `10` | Timeout (seconds) applied to OIDC discovery and JWKS HTTP fetches. Set lower for faster failover when the IdP is unreachable; without a timeout a hung IdP can block request threads until the OS-level TCP timeout (~2 minutes), causing cascading auth failures |
| `OIDC_VERIFY_SSL` | Boolean | `true` | Verify the OIDC provider's TLS certificate on discovery, JWKS, and token requests. Only set to `false` for providers using self-signed certificates in a trusted network. Certificates are checked against the operating system's trust store, so a private or TLS-inspection root CA installed system-wide is trusted (see *Outbound HTTPS trusts the operating system's certificate store* under Upgrading) |
| `OIDC_CODE_CHALLENGE` | String | `S256` | PKCE code-challenge method for the authorization-code flow. `S256` (or `true`/`yes`/`on`/`1`), or `none`/`off`/`false`/`no`/`0` to disable. An unrecognised value warns and falls back to `S256`. See [PKCE](#pkce) |
| `MANAGED_BY_ENFORCEMENT` | String | `report` | What happens when one source writes a row another owns: `off`, `report` (audit only) or `enforce`. See [Row ownership](#row-ownership) |
| `PERMISSION_CACHE_TTL_SECONDS` | Integer | `30` | Time-to-live (seconds) for the permission resolution cache. Cached permission decisions expire after this duration. Lower values mean faster propagation of permission changes; higher values reduce database load |
| `PERMISSION_CACHE_MAX_SIZE` | Integer | `10000` | Maximum number of entries in the permission resolution cache (per replica for `local`; ignored by `redis`, whose size is bounded by the Redis server). Single checks cache one entry per resource; list pages resolve every row against the user's cached grants (one entry per user and resource type, same size bound), so a value too small for the number of concurrent users makes them evict each other and re-query the database |
| `CACHE_BACKEND` | String | `local` | Cache backend for permission and workspace caches. Options: `local` (in-process TTL cache) or `redis` (shared Redis instance). Use `redis` for multi-replica deployments where permission changes must propagate immediately across all replicas |
| `CACHE_REDIS_URL` | String | None | Redis connection URL. Required when `CACHE_BACKEND=redis`. Example: `redis://localhost:6379/0` or `redis://:password@redis-host:6379/1` |
| `CACHE_KEY_PREFIX` | String | `mlflow_oidc_auth:` | Key prefix for Redis cache entries. Useful when sharing a Redis instance with other applications |

> **Note:** Permission caches are automatically invalidated when permissions are created, updated, or deleted through the plugin's API. The TTL acts as a safety net, not the primary invalidation mechanism.

> **Multiple replicas:** invalidation reaches every replica only with `CACHE_BACKEND=redis`. With `local`, each replica has its own cache, and a write invalidates only the replica that served it. Elsewhere, a revoked or changed permission can be served until its entry expires: up to `PERMISSION_CACHE_TTL_SECONDS` for resource decisions and `WORKSPACE_CACHE_TTL_SECONDS` for workspace grants. A *new* workspace grant can likewise be refused on another replica while that replica still holds a cached denial for the user and workspace. Denials are therefore kept no longer than `PERMISSION_CACHE_TTL_SECONDS` (default 30 s). A workspace lookup that fails (for example on a database error) is refused and not cached.

> **Upgrading with a shared Redis cache:** this release changes the workspace cache's key format: usernames and workspace names are now percent-encoded, so `alice@x.com` is stored as `alice%40x.com`. The workspace grant cache also moves to a new namespace, `workspace_v2`. New replicas never read old-format keys. However, while old and new replicas run side by side against one Redis, neither can invalidate the other's workspace entries, so a revoked workspace grant can be served for up to `WORKSPACE_CACHE_TTL_SECONDS`. With `CACHE_BACKEND=redis`, either restart all replicas together, or, once the last old replica is gone, delete these keys (shown with the default `CACHE_KEY_PREFIX=mlflow_oidc_auth:`):
>
> - `mlflow_oidc_auth:workspace:*` (old format; unused after the upgrade, and otherwise left to expire)
> - `mlflow_oidc_auth:workspace_v2:*`
> - `mlflow_oidc_auth:workspace_denials:*`
> - `mlflow_oidc_auth:workspace_generation:*`
>
> The permission decision cache moves to a new namespace too, `permissions_v2` (its entries now carry their own expiry, capped by the grants they were built from), and the grants each user is resolved against are cached in `grant_context_v2`, guarded by `grant_context_generation`. Old replicas never read these, nor new replicas the old `permissions` entries; while both run side by side, neither invalidates the other's entries, so a revoked grant can be served for up to `PERMISSION_CACHE_TTL_SECONDS`. Once the last old replica is gone, delete:
>
> - `mlflow_oidc_auth:permissions:*` (old format; otherwise left to expire)
> - `mlflow_oidc_auth:permissions_v2:*`
> - `mlflow_oidc_auth:grant_context_v2:*`
> - `mlflow_oidc_auth:grant_context_generation:*`
>
> The release that adds trace limits moves both once more, to `permissions_v3` and `grant_context_v3`, with the same effect while old and new replicas run side by side. Once the last old replica is gone, delete `mlflow_oidc_auth:permissions_v2:*` and `mlflow_oidc_auth:grant_context_v2:*`, which nothing reads any more, and once also `mlflow_oidc_auth:permissions_v3:*` and `mlflow_oidc_auth:grant_context_v3:*`, which may still hold a grant an old replica revoked.
>
> The release that adds [roles](permissions#roles) does the same again, moving to `permissions_v4` and `grant_context_v4`. Once the last old replica is gone, delete `mlflow_oidc_auth:permissions_v3:*` and `mlflow_oidc_auth:grant_context_v3:*`, and once also `mlflow_oidc_auth:permissions_v4:*` and `mlflow_oidc_auth:grant_context_v4:*`.
>
> With `CACHE_BACKEND=local` there is nothing to do.

> **Compatibility:** Any Redis-protocol-compatible server works — including [Valkey](https://valkey.io/), [Dragonfly](https://www.dragonflydb.io/), and [KeyDB](https://docs.keydb.dev/). The plugin uses standard Redis commands (`GET`, `SET`, `DELETE`, `SCAN`) via the `redis-py` client library.

### Workspace Settings

These settings only apply when `MLFLOW_ENABLE_WORKSPACES=true`.

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `OIDC_WORKSPACE_DEFAULT_PERMISSION` | String | `NO_PERMISSIONS` | Permission level auto-assigned at login on the workspaces the login names, to a user with no other permission there (own, group or pattern). `NO_PERMISSIONS` assigns nothing |
| `OIDC_WORKSPACE_CLAIM_NAME` | String | `workspace` | OIDC token claim name used for workspace detection during login |
| `OIDC_WORKSPACE_AUTO_CREATE_LIMIT` | Integer | `10` | The most workspaces one login's workspace claim (or detection plugin) may create. The rest are created at later logins; assignment to workspaces that already exist is not limited. `0` creates none; a value that is not an integer of 0 or more logs a warning and is treated as `10` |
| `OIDC_WORKSPACE_DETECTION_PLUGIN` | String | None | Python module path for a custom workspace detection plugin. Used to extract workspace assignments from the OIDC token; it must expose `get_user_workspaces(access_token)` and return a name or a list of names. It runs on its own thread with a 30-second deadline and its own budget of 8 live calls, separate from the group-detection slots, so it can never hold up a sign-in decision. A plugin that raises, does not finish in time, or finds that budget full gives that login no workspaces; the login goes on. It is called only for a login the group gate has admitted, after the user and groups are saved, so a login abandoned during that wait (the browser closed) gets its workspaces at the next login. SAML logins (no access token) get none |
| `OIDC_WORKSPACE_REQUIRE_CREATION_CONTEXT` | Boolean | `false` | Reject workspace-gated create requests when no workspace context is present |
| `OIDC_WORKSPACE_DENY_DEFAULT_CREATION` | Boolean | `false` | Reject non-admin workspace-gated create requests that resolve to the `default` workspace, including requests that send no workspace context |
| `OIDC_WORKSPACE_CREATION_PERMISSION` | String | `MANAGE` | Workspace permission required for workspace-gated creates (experiments, registered models, gateway resources, MCP servers, skills): `MANAGE` or `EDIT`. An unrecognised value is treated as `MANAGE`. `EDIT` logs a startup warning: every workspace `EDIT` grant, including one from a group rule or `OIDC_WORKSPACE_DEFAULT_PERMISSION`, then creates |
| `WORKSPACE_CACHE_MAX_SIZE` | Integer | `1024` | Maximum number of entries in the workspace permission cache. Grants and denials are kept in two separate caches of this size, so denials can never evict a grant |
| `WORKSPACE_CACHE_TTL_SECONDS` | Integer | `300` | Time-to-live (seconds) for cached workspace grants. Cached denials expire after the smaller of this and `PERMISSION_CACHE_TTL_SECONDS` |
| `WORKSPACE_RULES_MAX_PERMISSION` | String | `EDIT` | Highest permission a [workspace group rule](workspaces#group-rules) may grant: `READ`, `USE`, `EDIT` or `MANAGE`. `MANAGE` logs a startup warning; an unrecognised value is treated as `READ`. Grants held by a rule above it are removed at startup |
| `WORKSPACE_RULES_AUTO_CREATE` | Boolean | `false` | Let a [workspace group rule](workspaces#creating-workspaces-from-groups) create the workspace its group names when the group **arrives** (SCIM, admin create-group, a login or a new user's first bearer-token request that brings the group) and the workspace does not exist. Off, a rule only attaches groups to workspaces that already exist. Needs `MLFLOW_ENABLE_WORKSPACES`; logs a startup warning when on. Never applies to a backfill, a preview or the `default` workspace |
| `WORKSPACE_RULES_AUTO_CREATE_LIMIT` | Integer | `10` | The most workspaces one arrival (a SCIM or admin group create, a login, a first bearer-token request) may [create](workspaces#creating-workspaces-from-groups). The rest are skipped and reported. `0` creates none; a value that is not an integer of 0 or more logs a warning and is treated as `10` |

### SCIM

SCIM 2.0 provisioning at `/scim/v2`. It does nothing until an administrator issues a SCIM
token. See [SCIM Provisioning](scim).

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `SCIM_TOKEN_ROTATION_OVERLAP_SECONDS` | Integer | `3600` | How long a rotated SCIM token keeps working next to its replacement |
| `SCIM_RATE_LIMIT_PER_MINUTE` | Integer | `600` | Requests per minute allowed for each SCIM token, counted **per process** (N replicas allow up to N times this). `0` disables the limit |
| `SCIM_AUTH_FAILURE_LIMIT_PER_MINUTE` | Integer | `60` | Failed SCIM authentications allowed per client IP per minute before `429`. Counted per process, like the rate limit. `0` disables it |
| `SCIM_ACTIVITY_RETENTION_DAYS` | Integer | `30` | Days of SCIM activity kept for the provisioning status. Older rows are deleted by `mlflow-oidc db prune-sessions` and hourly by the server. `0` keeps everything. See [Provisioning status](scim#provisioning-status-and-activity) |
| `SCIM_ACTIVITY_HEALTHY_WINDOW_SECONDS` | Integer | `86400` | Provisioning counts as healthy while a SCIM request succeeded within this many seconds |
| `ORPHAN_FALLBACK_PRINCIPAL` | String | None | Username that receives `MANAGE` on resources a hard-deleted user was the last manager of. When unset, orphans are only reported as `resource.orphaned` audit events |
| `USER_RETENTION_DAYS` | Integer | `0` | Reserved for a future purge of deactivated users. `0` means never; nothing reads it yet |

### Issue detection (MLflow 3.18+)

| Variable | Type | Default | Description |
|---|---|---|---|
| `ISSUE_DETECTION_SCHEDULE_GUARD_INTERVAL_SECONDS` | Integer | `300` | How often each server process re-checks stored issue detection schedules against their recorded writer, pausing any the writer could no longer write (minimum 30). A pass also runs soon after a permission change, at most once a minute. `0` turns the background check off: schedules are then checked only when written and when an administrator runs the check from the admin UI. See [Recurring issue detection](permissions.md#job-api). |
| `ISSUE_DETECTION_SERVER_CREDENTIALS_ADMIN_ONLY` | Boolean | `false` | When `true`, only administrators may run issue detection on the MLflow server's own provider credentials, whether one-off (`issues/invoke`), as a job, or on a schedule. Everyone else must name a gateway endpoint or secret they have USE on. Recommended for multi-tenant servers whose environment holds provider API keys. |

### Logging

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `LOG_LEVEL` | String | `INFO` | Application log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) |
| `LOGGING_LOGGER_NAME` | String | `uvicorn` | Logger name to configure. Defaults to the uvicorn logger for FastAPI compatibility |

## Row ownership

`managed_by` records which source a user row belongs to — `manual`, `scim`, or
`oidc:<provider>`. Today only `manual` and `scim` are ever written: a user created by a first SSO
sign-in (OIDC or SAML) is `manual`, and providers never claim ownership. The `oidc:<provider>`
value is reserved for the reconcile CLI and future provider-owned rows. `MANAGED_BY_ENFORCEMENT`
decides what happens when a *different* source tries to write a row:

| Value | Behaviour |
|---|---|
| `off` | No evaluation at all |
| `report` | **Default.** The conflict is audited as `user.ownership_conflict`, and the write proceeds |
| `enforce` | The write is refused |

It defaults to `report` on purpose. The failure mode of a write guard is lockout, and lockout
cannot be repaired from inside a system that has just refused the write that would repair it —
so the telemetry exists a release before the enforcement does. Run on `report`, look at what
`user.ownership_conflict` events you actually get, then move to `enforce`.

An administrator action is permitted in every mode and always audited. That is deliberate: an
operator who cannot fix ownership without database access has been locked out by the thing that
was supposed to protect them. There are two ways to do it:

```bash
# From the API, as an administrator — the decommissioned-directory case
curl -X PATCH "$MLFLOW/api/2.0/mlflow/users/ownership" \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -d '{"username": "alice@corp.example", "managed_by": "manual"}'
```

or in bulk with the CLI below, for an operator who has a shell.

### Delete and create

A delete goes through the same guard as an update, before anything else happens. Under `enforce`
a source cannot delete a row it may not write. The admin API needs `"admin_override": true` for
that. The attempt is audited as `user.ownership_conflict` with `detail.operation: "delete"`.

A create never takes over an existing row. When the username exists, the create is refused with
`RESOURCE_ALREADY_EXISTS` in every mode, and the row and its owner stay as they were. When that
row belongs to another source, the attempt is also audited (`operation: "create"`). Together
these rules stop a source from deleting a row it does not own and creating it again as `manual`.

### Group membership

Group membership carries permissions, so each membership (`user_groups` row) records its own
owner:

| Written by | Owner |
|---|---|
| An administrator, or any write from before this was recorded | `manual` |
| SCIM `/Groups` | `scim` |
| A login's claims, bearer provisioning, a service account | `oidc:<provider>` or `saml:<provider>` |

Adding a membership never counts as a cross-source write: the writer owns the new row, and a
membership that already exists keeps its owner. Removing one depends on the membership's owner
and on the kind of write:

| Membership owner | Removed by its own source | By another source's **sync** (login, SCIM `PUT`) | By another source's targeted removal |
|---|---|---|---|
| `manual` | yes | yes | yes, except that SCIM may not remove a hand-made administrator's under `enforce` |
| `scim`, `oidc:*`, `saml:*` | yes | **never, in any mode**; recorded as kept | `report`: yes, audited. `enforce`: refused |

An `authoritative` login therefore revokes its own memberships and every `manual` one, and
leaves SCIM's and other providers' in place in every mode. Every membership that predates this is
`manual`, so revocation keeps working after an upgrade without a backfill, and a deployment that
changes nothing sees no change. Each membership a sync leaves in place is recorded as
`user.ownership_conflict` with `detail.operation: "membership.sync_kept"`, `status: "success"`
and `detail.group`. It is not a denial, so it does not inflate denial counts.
A refused targeted removal is `detail.operation: "membership.remove"` with `status: "denied"`.

A kept row is recorded in every mode, `off` included, where the sync also logs one INFO line
per sync (the user or group, how many rows it kept, and their owners). **A renamed provider
(`oidc:kc` → `oidc:keycloak`) or a move from OIDC to SAML makes that provider's old memberships
foreign to it**, so its syncs keep them instead of revoking them. Hand them to the new source
with `mlflow-oidc db reconcile-ownership --memberships --from-owner <old> --set-owner <new>`.

A sync never fails because a row was kept: failing it would lock the user or the group out of
every future sync. A targeted removal fails with nothing applied (`409` from SCIM).

### Group ownership

Groups record who created them too (`groups.managed_by`): `scim` for SCIM, `oidc:<provider>` /
`saml:<provider>` for a group a login's claims brought into existence (a Kubernetes namespace
group included), and `manual` for everything else, including every group that existed before the
column. Under `enforce` SCIM may write, fill or delete only the groups it owns. See
[SCIM: Group ownership](scim#group-ownership). `reconcile-ownership --groups` hands a group to
another source.

### Changing ownership

Ownership never changes implicitly — not at startup, not when a provider's configuration
changes, not as a side effect of a login. It is an operator action with a diff you read first:

```bash
mlflow-oidc db reconcile-ownership --url "$DB" --from-owner scim --set-owner manual
```

That prints the diff and changes nothing. Add `--apply` to write it, and `--journal FILE` to
record the prior ownership of every row it touches:

```bash
mlflow-oidc db reconcile-ownership --url "$DB" --from-owner scim --set-owner manual --apply --journal /tmp/ownership.json
mlflow-oidc db restore-ownership --url "$DB" --journal /tmp/ownership.json --apply
```

The dry-run diff and the applied diff come from the same query, so what you approve is what
runs. `restore-ownership` is also a dry run without `--apply`.

**This is the repair path when a source is turned off.** Point `--from-owner` at it and
`--set-owner` at `manual`, and the rows it used to own become editable again.

Add `--groups` with `--group NAME` or `--from-owner` to re-own groups instead of user rows, for
example to let a directory manage a group that existed before it. Every filter must apply to the
table being rewritten: `--username` with `--groups`, or `--group` without it, is refused rather
than ignored. `--set-owner` accepts `manual`, `scim`, `oidc:<id>` and `saml:<id>`. Add `--memberships` to re-own
group memberships too. `--from-owner` then matches each
membership's owner, and `--username` the member. The journal records them, and
`restore-ownership` puts them back. From the API, `PATCH /api/2.0/mlflow/users/ownership` with
`"memberships": true` hands all of one user's memberships to the new owner. Without one of these,
the memberships of a source you have turned off cannot be removed by any other source under
`enforce`.

### Refresh tokens from providers without `offline_access`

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

## Sessions

Browser sessions are **server-side**: a row in the `auth_sessions` table of the auth database.
The cookie carries only an opaque identifier, so a session can be ended by the server rather
than merely forgotten by the browser.

- The identifier is resolved against the database on **every** request, uncached, so revoking a
  session takes effect on the next request — no TTL to wait out
- Deactivating or deleting a user revokes their live sessions immediately, and records a
  `session.revoked` audit event
- Logging out revokes the row. If revocation fails, logout returns **503** rather than
  reporting success, because a cleared cookie does not end a session that is still live
- Logging out also ends the session at the provider that opened it: RP-initiated logout goes to
  *that* OIDC provider's `end_session_endpoint` (with its own `id_token_hint`), or SAML single
  logout for a SAML session; a provider without one gets a local logout only. The provider
  returns the browser to `/oidc/ui/auth`, unless post-logout redirect is off for it
  (`OIDC_POST_LOGOUT_REDIRECT=false`, or `post_logout_redirect` on its registry entry): then the
  browser stays on the provider's own logged-out page. SAML single logout and a local-only logout
  (no `end_session_endpoint`) are unaffected and still return to `/oidc/ui/auth`. With
  `OIDC_USE_REFRESH_TOKEN`, the stored refresh token is first revoked at the provider's RFC 7009
  `revocation_endpoint` when its discovery document advertises one, so the `offline_access` grant
  does not outlive the logout. This is best effort with a 5-second limit: a failure is logged and
  audited as `auth.token_revocation_failed`, and never blocks the logout
- The cookie is still signed with `SECRET_KEY` — all replicas **must** share the same key, and
  it must be set explicitly for sessions to survive a restart
- The cookie is signed but **not** encrypted; nothing secret belongs in it

**Provider tokens live on the session row, encrypted — not in the cookie.** The IdP-issued expiry,
the ID token (offered as `id_token_hint` at RP-initiated logout) and, with
`OIDC_USE_REFRESH_TOKEN`, the refresh token are stored in `auth_sessions.encrypted_tokens`
(Fernet). The cookie carries only the session id. A silent refresh is **single-flight**: however
many requests find the session expired at once, one exchanges the refresh token and the rest
adopt its result, so a rotated refresh token is never replayed. Cookies from an earlier release
may still carry `refresh_token` / `expires_at`: the refresh token is dropped on the next request
and never used. For a session opened by an earlier release (its row holds no tokens) the cookie's
`expires_at` is still honoured as the IdP expiry — once it passes, the user logs in again — and
is removed at the next login.

**Rotating keys.** Without `SESSION_TOKEN_ENCRYPTION_KEY` the encryption key is derived from
`SECRET_KEY`, so rotating `SECRET_KEY` makes stored tokens unreadable (it also invalidates every
cookie signature, so users log in again regardless). A session whose tokens cannot be decrypted
is treated as expired and sent back through login rather than trusted. Set a dedicated key to
rotate it independently: list the new key first and keep the old one after it until existing
sessions have expired.

**Session expiry is absolute, not rolling.** A session's lifetime is fixed at login to
`SESSION_COOKIE_MAX_AGE_SECONDS` (two weeks by default) and is not extended by activity, so a
continuously active user re-authenticates with the identity provider every two weeks. The
browser cookie's own `Max-Age` is refreshed on each response, but the server-side row is what
decides, and it is not. Lower the value to shorten the window; there is no setting that makes
it rolling.

**Sessions are not swept automatically.** Every login inserts a row and an expired one is simply
refused, so the table grows until an operator prunes it:

```bash
mlflow-oidc db prune-sessions --url postgresql://user:pass@host/auth_db
```

It also deletes expired SAML replay records (`saml_assertions`), which are needed only while their assertion could still validate, and SCIM activity older than `SCIM_ACTIVITY_RETENTION_DAYS`. Add `--dry-run` to see the count without deleting. Revoked-but-unexpired rows are kept until
their expiry, so "was this session revoked, and when?" stays answerable. Running it from cron is
the expected deployment.

**Upgrading:** the session format changed in this release. Cookies issued by an earlier version
no longer authenticate — they carried the username directly, which is exactly what could not be
revoked — so every user logs in again once after the upgrade. No configuration change is needed.

Additional session cookie settings:

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `SESSION_COOKIE_NAME` | String | `session` | Session cookie name |
| `SESSION_TOKEN_ENCRYPTION_KEY` | String | Derived from `SECRET_KEY` | Key encrypting the provider tokens held on each session row. One or more comma-separated urlsafe-base64 32-byte Fernet keys (generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`); the first encrypts, all decrypt. **All replicas must share it.** Unset: derived from `SECRET_KEY` with HKDF-SHA256. A malformed value stops the server at startup (the error names the setting, never the value) rather than falling back |
| `SESSION_COOKIE_MAX_AGE_SECONDS` | Integer | `1209600` (2 weeks) | Absolute session lifetime in seconds, fixed at login and not extended by activity. `0` makes the *cookie* last only as long as the browser session; the server-side session still expires after two weeks |
| `SESSION_COOKIE_SAMESITE` | String | `lax` | SameSite flag prevents the browser from sending session cookie along with cross-site requests |
| `SESSION_COOKIE_SECURE` | Boolean | `false` | Indicate that the "Secure" flag should be set (can be used with HTTPS only), set this to `true` in production to ensure the session cookie is only sent over HTTPS |
| `SAML_LOGIN_BINDING` | String | `auto` | Binds a SAML login to the browser that started it with a short-lived `HttpOnly; Secure; SameSite=None` nonce cookie scoped to the ACS (login-CSRF defence). `auto`: on iff `SESSION_COOKIE_SECURE=true`; `on`: forced even over http (loopback test rigs only, logged as a warning); `off`: disabled. Any other value refuses to start. See [SAML: browser binding](saml-auth.md#browser-binding) |

## Reverse proxies

`ProxyHeadersMiddleware` applies `X-Forwarded-Proto`, `X-Forwarded-Host`, `X-Forwarded-Port`,
`X-Forwarded-Prefix` and `X-Forwarded-For` (or `X-Real-IP`) to each request so redirects and
callback URLs are built correctly behind a proxy, so a deployment served under a sub-path (for
example `/mlflow`) routes correctly, and so the SCIM failed-authentication limit and its audit
events name the original client rather than the proxy. The connection address the application
sees (`request.client`) is never replaced. Authorization is always decided on the routed path — the
request path with the forwarded prefix removed — which is the same path the application
dispatches on, and the workspace is resolved on that same path.

These headers are only meaningful when they come from your proxy, so they are honoured only from
the addresses listed in `TRUSTED_PROXIES`. **A deployment behind a reverse proxy must set it** to
the proxy's address or CIDR range:

```bash
TRUSTED_PROXIES=10.0.0.0/8
```

List only proxies: every address inside a listed range can set these headers. IPv4-mapped IPv6
addresses are matched as their IPv4 form, both for the connecting address (`::ffff:10.0.0.5`)
and for entries: `::ffff:10.0.0.5` is read as `10.0.0.5` and `::ffff:10.0.0.0/104` as
`10.0.0.0/8`, and each such conversion is logged at startup. Either notation works.

When `TRUSTED_PROXIES` is unset, no proxy is trusted: the plugin ignores the headers from every
client, and this is logged once at startup at `INFO`. Scheme, host, path and client
address are then the direct connection's, and redirect and callback URLs are built from them
unless `OIDC_REDIRECT_URI` is configured. When it is set, the headers from any other client are
ignored; a value in which no entry parses as an address or range trusts no client at all.

For `X-Forwarded-For`, the proxy should append the address it received the request from (the
usual behaviour). The client address is the right-most entry that is not itself inside
`TRUSTED_PROXIES`, reading repeated header lines as one list; when that entry is not an IP
address, the direct connection's address is used. `X-Real-IP` is read only when there is no
`X-Forwarded-For`. Make sure the proxy overwrites, rather than appends to, any other
`X-Forwarded-*` header a client sends.

The trust decision is made on the connection address the ASGI server reports. uvicorn, which
`mlflow server` runs, applies `X-Forwarded-For` and `X-Forwarded-Proto` itself for the peers in
its `FORWARDED_ALLOW_IPS` setting (`127.0.0.1` by default) and reports the forwarded address as
the connection address. Keep uvicorn's default: MLflow relies on it to tell same-host requests
from proxied ones. The simplest setup is a proxy on its own, non-loopback address listed in
`TRUSTED_PROXIES`, which uvicorn leaves alone. A proxy on `127.0.0.1` has its requests reported
with the client's address, which the plugin does not trust unless that address is itself inside
`TRUSTED_PROXIES`; for such a deployment set `OIDC_REDIRECT_URI` and serve the application at the
same path the proxy exposes rather than relying on `X-Forwarded-Prefix`.

## Upgrading: workspace-scoped grants and sign-in rules (breaking)

This release changes what a running deployment does on upgrade. Upgrade every replica together; the
migrations and a grant backfill run on start. What changes, and what an operator does about it:

- **MLflow 3.16.0 or later is required** (see [Installation](installation)).
- **Every existing service account becomes internal.** It signs in only with access tokens issued
  for it; an identity provider's token that reached it by naming it — a service principal's
  client-credentials token, a CI job's workload-identity token — is refused. For each account a
  workload reaches with an IdP token, set its sign-in source to that provider (**Service
  Accounts** page, or `PUT /api/2.0/mlflow/users/{username}/service-account-source` with
  `{"source": "<provider-id>"}`; give `"subject"` too for an administrator account). Any change of
  source revokes the account's access tokens and sessions. Kubernetes service accounts keep
  working. No service account signs in through the browser. See
  [Programmatic access](programmatic-access#automation-oidc-service-accounts).
- **Grants on models, prompts and AI Gateway resources belong to one workspace**, and existing
  ones are assigned a workspace on start; with workspaces enabled, a grant the grantee could not
  reach is marked unresolved and matches nothing. Deleting a workspace removes its grants. See
  [Workspaces → Upgrading: existing grants](workspaces#upgrading-existing-grants). Enabling
  workspaces later does not copy `default`'s grants to other workspaces.
- **Pattern grants apply in the workspace they were made in**; existing patterns apply everywhere,
  as before ([Workspaces → Pattern grants](workspaces#pattern-regex-grants)).
- **Group grants on AI Gateway resources take effect** — they were ignored before. Review them.
- **The permission API honours workspace permissions** when the request names a workspace, instead
  of `DEFAULT_MLFLOW_PERMISSION`; an experiment is judged only in its own workspace.
- **MCP servers**: changes need someone holding `MANAGE` on a server, so existing servers stay
  admin-only for changes until granted; with workspaces enabled, reading and searching need
  permissions ([Permissions → MCP Server Registry](permissions#mcp-server-registry)).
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
  and the group equivalent). See [Permissions → Prompts](permissions#prompts).

- **Working on another experiment's traces needs permission on them.** Starting an issue detection or
  evaluation run needs EDIT, not READ, on the experiment of every trace it names, because the run
  writes its findings to those traces. Linking traces to a run needs READ on their experiments. On
  the [Job API](permissions#job-api), the user who started a job no longer sees its result once
  they cannot read the experiment whose traces it worked on; they can still cancel it.

- **`TRUSTED_PROXIES` unset now trusts no proxy.** Previously an unset `TRUSTED_PROXIES` honoured
  `X-Forwarded-*` headers from every client. Now they are ignored unless the connecting client is
  inside one of the listed ranges. A deployment behind a reverse proxy that relied on the old
  default must set `TRUSTED_PROXIES` to the proxy's address or CIDR range; otherwise a deployment
  mounted under a prefix (`X-Forwarded-Prefix`) no longer routes under that prefix, redirect and
  callback URLs built from the request use the internal scheme and host (unless
  `OIDC_REDIRECT_URI` is set), and the SCIM failed-authentication limit and its audit events see
  the proxy's address as the client IP. See [Reverse proxies](#reverse-proxies).
- **The SCIM client IP comes from the trusted proxy.** Behind a proxy listed in
  `TRUSTED_PROXIES`, the SCIM failed-authentication limit and its audit events are now keyed on
  the client address taken from `X-Forwarded-For` (right-most untrusted entry) or `X-Real-IP`,
  rather than on the proxy's address. The connection address (`request.client`) is unchanged.
- **Workspaces are resolved on the routed path.** With `MLFLOW_ENABLE_WORKSPACES=true`, the
  workspace of a request is resolved on the path the router dispatches — the request path with a
  trusted forwarded prefix removed — the same path authorization decides on.

- **Session tokens move off the cookie.** The refresh token, ID token, and IdP expiry that used
  to live in the signed session cookie now live encrypted on the server-side `auth_sessions` row
  (see [Sessions](#sessions) and `SESSION_TOKEN_ENCRYPTION_KEY` above). A session opened before
  the upgrade carries none of this on its row; its cookie's `expires_at` is honoured as an upper
  bound on the IdP expiry until it passes, at which point the user logs in again as normal and a
  post-upgrade session is issued with tokens stored server-side. No session is forcibly ended by
  the upgrade itself.
- **`exp` is now required on bearer tokens.** Every provider, including the synthesised `default`
  one, now refuses a bearer token with no `exp` claim. If you rely on tokens without an expiry —
  most commonly legacy, non-bound Kubernetes service-account tokens — set
  `allow_tokens_without_expiry: true` on that provider's registry entry before upgrading, or those
  callers start getting `401`. See [Provider registry fields](#provider-registry-fields) and
  [Kubernetes service accounts](kubernetes-auth#tokens-without-an-expiry).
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
  [Claims and the UserInfo endpoint](#claims-and-the-userinfo-endpoint).
- **Public clients (`OIDC_PUBLIC_CLIENT`, `public_client`).** An OIDC client can now be
  registered without a client secret, as a public client authenticated by PKCE, when it is
  declared so explicitly. Nothing changes for an existing deployment: a client with a secret
  registers exactly as before, and a client without one is still not registered — the error
  logged for it now says to set the secret or declare the client public. See
  [Public clients](#public-clients).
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
  authorized now; before, they had no check. See [Artifact Access](permissions#artifact-access).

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
  [Resources a request references](permissions#resources-a-request-references).
- **Model version sources are checked.** A model version whose `source` is a storage location
  (`s3://`, `gs://`, a local path, a URL other than the artifact proxy) must lie under the
  artifact root of the `run_id` or `model_id` the request names; with neither id, creating it
  is admin-only. A prompt version's source must be MLflow's placeholder (`dummy-source` or
  `prompt-template`, which MLflow's own clients send) unless it follows the same rules. A client
  that registers models from arbitrary storage locations, or creates prompt versions with
  another placeholder, must run as an administrator or send the source through a run or
  logged model. See [Creating a model version](permissions#creating-a-model-version).
- **Routes without a validator are refused to non-admins.** A request to an MLflow route that
  has no authorization rule now gets `403` for a non-admin user instead of being served. Admins
  are unaffected. See [Routes without a validator](permissions#routes-without-a-validator).
- **GenAI routes now need experiment grants.** Evaluation datasets, issues, label schemas,
  review queues, UI jobs, scorer online-scoring configuration, `issues/invoke` and
  `genai/evaluate/invoke` now check the permission of the
  experiment they belong to. A non-admin needs the grant listed in
  [Experiment-scoped GenAI routes](permissions#experiment-scoped-genai-routes); with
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
  Admins are unaffected. See [Job API](permissions#job-api).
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
  MANAGE only). See [Experiment-scoped GenAI routes](permissions#experiment-scoped-genai-routes).
- **The `[saml]` extra is optional.** SAML support (see [SAML Authentication](saml-auth)) ships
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
  [Trash Management](api-reference#trash-management).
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

## MLflow Server Environment Variables

MLflow natively supports environment variables for server configuration. These are not managed by the plugin but are commonly used alongside it:

| CLI Parameter | Environment Variable | Description |
|--------------|---------------------|-------------|
| `--backend-store-uri` | `MLFLOW_BACKEND_STORE_URI` | Database URI for experiments, runs, models |
| `--registry-store-uri` | `MLFLOW_REGISTRY_STORE_URI` | Model registry URI (defaults to backend store) |
| `--default-artifact-root` | `MLFLOW_DEFAULT_ARTIFACT_ROOT` | Default artifact storage location |
| `--artifacts-destination` | `MLFLOW_ARTIFACTS_DESTINATION` | Proxied artifact storage destination |
| `--serve-artifacts` | `MLFLOW_SERVE_ARTIFACTS` | Enable artifact proxying |
| `--workers` | `MLFLOW_WORKERS` | Number of uvicorn workers |
| `--uvicorn-opts` | `MLFLOW_UVICORN_OPTS` | Additional uvicorn server options |
| `--gunicorn-opts` | `MLFLOW_GUNICORN_OPTS` | Additional gunicorn server options |

## Configuration Examples

### Minimal Development Setup

```bash
# .env file
OIDC_DISCOVERY_URL=https://your-idp.example.com/.well-known/openid-configuration
OIDC_CLIENT_ID=mlflow-dev
OIDC_CLIENT_SECRET=dev-secret
SECRET_KEY=dev-not-for-production
```

or, for a public client that has no client secret — declared with `OIDC_PUBLIC_CLIENT`, and
authenticated by PKCE, which is on by default (see [Public clients](#public-clients)):

```bash
# .env file
OIDC_DISCOVERY_URL=https://your-idp.example.com/.well-known/openid-configuration
OIDC_CLIENT_ID=mlflow-dev-public
OIDC_PUBLIC_CLIENT=true
SECRET_KEY=dev-not-for-production
```

### Security-First Production Setup

```bash
# Deny by default (the shipped default since v7.6.0); shown here so it is explicit
DEFAULT_MLFLOW_PERMISSION=NO_PERMISSIONS

# Strict group requirements
OIDC_GROUP_NAME=mlflow-users,mlflow-data-scientists
OIDC_ADMIN_GROUP_NAME=mlflow-admins

# PostgreSQL backends
MLFLOW_BACKEND_STORE_URI=postgresql://mlflow:pass@db:5432/mlflow
OIDC_USERS_DB_URI=postgresql://mlflow:pass@db:5432/mlflow_auth

# Explicit secret key for multi-replica deployments
SECRET_KEY=your-random-64-char-hex-string

# Secure session cookies
SESSION_COOKIE_MAX_AGE_SECONDS=0
SESSION_COOKIE_SAMESITE=strict
SESSION_COOKIE_SECURE=true

# API docs stay off (the default); shown here so it is explicit
ENABLE_API_DOCS=false

# Auto-redirect to OIDC login
AUTOMATIC_LOGIN_REDIRECT=true
```

### Multi-Tenant Workspace Setup

```bash
# Enable workspaces
MLFLOW_ENABLE_WORKSPACES=true

# New users get no workspace access by default
OIDC_WORKSPACE_DEFAULT_PERMISSION=NO_PERMISSIONS

# Detect workspace from OIDC token claim
OIDC_WORKSPACE_CLAIM_NAME=organization

# Cache workspace permissions (5 min TTL, 2048 max entries)
WORKSPACE_CACHE_MAX_SIZE=2048
WORKSPACE_CACHE_TTL_SECONDS=300

# Deny access to resources without explicit permissions
DEFAULT_MLFLOW_PERMISSION=NO_PERMISSIONS
```

### Group-Priority Permission Resolution

```bash
# Check group permissions before individual user permissions
PERMISSION_SOURCE_ORDER=group,user,group-regex,regex

# Read-only by default
DEFAULT_MLFLOW_PERMISSION=READ
```

### Multi-Replica with Redis Cache

```bash
# Shared cache backend for permission invalidation across replicas
CACHE_BACKEND=redis
CACHE_REDIS_URL=redis://redis-host:6379/0

# Short permission cache TTL for faster propagation
PERMISSION_CACHE_TTL_SECONDS=30

# JWKS cache (always local, 5 min default is fine)
OIDC_JWKS_CACHE_TTL_SECONDS=300

# JWT audience validation (recommended for production)
OIDC_AUDIENCE=my-mlflow-client-id

# Trusted proxy CIDR (if behind a load balancer)
TRUSTED_PROXIES=10.0.0.0/8,172.16.0.0/12

# All replicas must share the same secret key
SECRET_KEY=your-random-64-char-hex-string
```
