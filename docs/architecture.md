# Architecture

This page describes the internal architecture of the plugin for operators and contributors.

## System Overview

The plugin runs as a FastAPI (ASGI) application that wraps MLflow's Flask (WSGI) server. Both frameworks share the same process and the same HTTP port.

```
Browser / API Client
        │
        ▼
┌───────────────────────────────────────────────┐
│  FastAPI (ASGI)                               │
│  ├── /login, /logout, /callback   (OIDC)      │
│  ├── /health/*                    (probes)     │
│  ├── /oidc/ui/*                   (admin UI)   │
│  ├── /oidc/trash/*                (trash mgmt) │
│  ├── /oidc/webhook/*              (webhooks)   │
│  ├── /api/2.0/mlflow/users/*      (user mgmt)  │
│  ├── /api/2.0/mlflow/permissions/* (RBAC API)   │
│  └── /api/3.0/mlflow/*            (workspaces)  │
│                                               │
│  ┌───────────────────────────────────────────┐│
│  │  Flask (WSGI) — MLflow Native App          ││
│  │  ├── /api/2.0/mlflow/experiments/*         ││
│  │  ├── /api/2.0/mlflow/runs/*                ││
│  │  ├── /api/2.0/mlflow/registered-models/*   ││
│  │  ├── /api/2.0/mlflow/model-versions/*      ││
│  │  ├── /graphql                              ││
│  │  └── ... (all MLflow tracking/registry)    ││
│  └───────────────────────────────────────────┘│
└───────────────────────────────────────────────┘
```

FastAPI handles authentication, the admin UI, and the permission management API. MLflow's Flask app handles the core tracking API. The Flask app is mounted inside FastAPI via an ASGI-to-WSGI bridge.

## Middleware Stack

Middleware is applied to every request. The execution order (outermost to innermost) is:

```
Request → ProxyHeaders → Session → WorkspaceContext → Auth → RequestGate → FastAPIPermission → WebsocketGuard → Route Handler
```

`ProxyHeadersMiddleware` runs first so a forwarded path prefix from a trusted proxy is recorded
in the ASGI `root_path` before any workspace resolution or authorization decision.
`WorkspaceContextMiddleware` resolves the workspace on the same routed path. `AuthMiddleware` and the FastAPI permission
middleware both decide on the **routed path** — the request path with that prefix removed, which
is the path the router dispatches on — so the unprotected-route list and the validator mapping
always describe the endpoint that serves the request, whether or not the deployment sits under
a prefix. The wiring lives in `add_middleware_stack()` in `app.py`.

| Middleware | Purpose |
|-----------|---------|
| **ProxyHeadersMiddleware** | Reads `X-Forwarded-*` headers from reverse proxies. Updates the request's scheme, host, port, and path prefix (`root_path`), and records the forwarded client IP under its own scope key (`client_address()`; `request.client` is left as the connection address). Applies headers only from requests originating within the `TRUSTED_PROXIES` CIDR ranges; when it is unset, no proxy is trusted, the headers are ignored from every client and this is logged once at startup |
| **AuthMiddleware** | Authenticates the user via basic auth, JWT bearer token, or session cookie. Sets `request.state.username`, `request.state.is_admin`, and `request.scope["mlflow_oidc_auth"]`. When `OIDC_AUDIENCE` is configured, JWT `aud` claim is validated |
| **RequestGateMiddleware** | With workspaces enabled, runs an admin's demo data generation (`POST …/mlflow/demo/generate`) alone among the requests of the process. MLflow sets the process-wide `MLFLOW_WORKSPACE` while it generates, and serves a request that names no workspace from it, so no other request may be decided or served meanwhile. It waits up to 10 seconds for the requests in flight, new ones waiting on the event loop, and answers `503` otherwise. `/health`, `/health/ready`, `/health/live`, `/health/startup`, `/version` and the static asset trees (`/static-files/`, `/oidc/ui/`, the API docs) skip it. With workspaces disabled it does nothing. Sits inside `AuthMiddleware`, for the admin flag, and outside the permission middleware, so it covers the decision and the whole response |
| **FastAPIPermissionMiddleware** | Enforces RBAC on MLflow's native FastAPI routers (gateway invocations, chat completions, embeddings). Extracts the gateway endpoint name from the routed path and checks USE permission before forwarding. On the skill registry (MLflow 3.18+) it checks the per-skill permission each route needs and hands MLflow the caller's readable skills before a search paginates. On the MCP server registry, mutations are admin-only; reads require READ on the workspace the request names (the default workspace when it names none) when workspaces are enabled, and are open to any authenticated user when they are not. Fails closed: any request not dispatched to the Flask mount and not on an unprotected route must carry an authenticated user, even where no validator is mapped. A request the router would serve from a FastAPI route that is neither the plugin's own nor covered by a validator, or from a mount other than MLflow's Flask app, is refused to non-admins (`403`, or `401` when anonymous, even on an unprotected path); the refused routes are logged at startup. Once a gateway request is authorized, it removes this plugin's credentials before MLflow sees it (see [Permissions → AI Gateway credentials](permissions#ai-gateway-credentials)) |
| **WebsocketGuard** | Innermost, registered with the permission middleware. Refuses every websocket handshake (close code `1008`): every other layer is an HTTP middleware that passes websocket scopes through, so nothing would authenticate one. Neither MLflow nor the plugin serves websockets today |
| **WorkspaceContextMiddleware** | When workspaces are enabled, reads the `X-MLFLOW-WORKSPACE` header and sets MLflow's workspace ContextVar so tracking store operations run in the correct workspace |
| **SessionMiddleware** | Starlette's built-in cookie-based session. Decodes/encodes the signed session cookie |

### Unprotected Routes

These paths bypass authentication:

- `/health/*` — Health probes
- `/login`, `/callback` — OIDC login flow
- `/oidc/ui/*` — Admin UI static files (the API calls within the SPA are authenticated)
- `/docs`, `/redoc`, `/openapi.json` — API documentation (if enabled)

When MLflow is started with `--static-prefix`, it mounts its routes under that prefix, and the
prefix lands in the path rather than in `root_path`. A path under the prefix is judged with the
prefix removed and only MLflow's own probes — `/health`, `/metrics` and the `/static-files`
bundle — are open there, so a prefixed deployment's health check is answered instead of being
redirected to the IdP, and a prefix that happens to begin like a listed path (`/healthcheck`,
`/static`) opens nothing else. The plugin's own routes above are not mounted under the prefix;
if the prefix covers one of them (`/oidc` covers `/oidc/ui`), that route requires sign-in and
the server logs an error at startup naming it.

`/scim/v2` is a different kind of carve-out: it bypasses `AuthMiddleware`'s normal chain
entirely rather than being unauthenticated. Every route under it — including discovery and the
catch-all for unknown paths — requires its own bearer credential (a SCIM token issued at
`/api/2.0/mlflow/scim/tokens`), checked independently of basic auth, JWT bearer, and the session
cookie. None of those three ever authenticate on `/scim/v2`, and a SCIM token authenticates
nowhere else: it names no user, so it cannot be used against any other endpoint. See [SCIM
Provisioning](scim) for the token model and what the endpoint does.

## Authentication Methods

The `AuthMiddleware` tries authentication methods in order:

### 1. Basic Auth (Highest Priority)

```
Authorization: Basic base64(username:password)
```

Authenticates against the plugin's user database. Used by MLflow CLI/SDK (`mlflow.set_tracking_uri()` with credentials).

The password is one of the user's named access tokens (issue #189): a lookup by the token's
8-character prefix finds the one candidate row (or, for a secret carried over from before this
feature, the user's single prefix-less row), and a single password-hash check verifies it —
however many tokens the user holds. A live token must not be expired. On a hit, `last_used_at` is
updated, at most once a minute per token.

Issuing a new token (`POST /users/current/tokens`, `POST /users/{username}/tokens`, or
`PATCH /users/access-token`) is refused when the request itself was authenticated this way:
`require_interactive_login` checks `request.state.auth_method`, set by `AuthMiddleware`, and
requires a session or a bearer token from an interactive IdP instead. A bearer token from a
non-interactive provider (Kubernetes, `interactive: false`) is labelled `workload` and refused too.
A leaked or short-lived credential must not be able to mint a year-long replacement.

### 2. JWT Bearer Token

```
Authorization: Bearer <jwt_token>
```

Validates the JWT against the OIDC provider's JWKS endpoint. Extracts the username from the claims listed in `OIDC_USERNAME_FIELD` (default `email`, then `preferred_username`). Handles key rotation by retrying with a fresh JWKS on signature failure. When `OIDC_AUDIENCE` is configured, the `aud` claim is validated to prevent token confusion attacks.

### 3. Session Cookie (Fallback)

No `Authorization` header → checks for a valid session cookie set during OIDC login.

**Server-side session tokens.** The refresh token, ID token, and IdP-issued expiry that a
session needs are stored encrypted (Fernet, `SESSION_TOKEN_ENCRYPTION_KEY`) on the session's
`auth_sessions` row rather than in the cookie — the cookie carries only the opaque session id.
When several concurrent requests find a session's IdP token expired, only one exchanges the
refresh token: an in-process `asyncio.Lock` per session serializes requests within one worker,
and on PostgreSQL a `SELECT ... FOR UPDATE` row lock serializes across replicas too, with the
result re-read and adopted by every request that queued behind the refresh. This single-flight
is what stops a rotated refresh token from being replayed by a losing concurrent request. SQLite
has no row locks, so on SQLite the guard is process-local only — safe with a single worker
process, not a substitute for the row lock under multiple workers or replicas. See
[Sessions](configuration#sessions) for the operator-facing details.

### OIDC Login Flow

1. `GET /login` — Generates CSRF state, redirects to OIDC provider
2. OIDC provider authenticates user, redirects back to `GET /callback`
3. `GET /callback` — Validates state, exchanges code for tokens, extracts user info and groups
4. Creates/updates user in database, sets admin status based on group membership
5. When workspaces enabled: detects workspace from token claims, auto-provisions access
6. Sets session cookie, redirects to UI

## ASGI-to-WSGI Bridge

With MLflow 3.19 or later, proxied artifact downloads (`GET .../mlflow-artifacts/artifacts/<path>`) do not cross the
bridge: MLflow's FastAPI router serves them (`artifact_downloads.py`), so a slow client holds none of the `WSGI_THREADS`.
The FastAPI permission middleware applies the same check as the Flask hook. Uploads and every other artifact route stay on Flask.

The Flask app is mounted inside FastAPI via `AuthAwareWSGIMiddleware`:

```
FastAPI (ASGI scope) → AuthAwareWSGIMiddleware → Flask (WSGI environ)
```

The bridge copies `AuthContext` from the ASGI scope (`request.scope["mlflow_oidc_auth"]`) into the WSGI environ (`environ["mlflow_oidc_auth"]`). Flask code retrieves it via bridge functions:

```python
# In Flask hooks/validators:
from mlflow_oidc_auth.bridge.user import get_request_username, get_fastapi_admin_status
username = get_request_username()  # reads from flask.request.environ["mlflow_oidc_auth"]
```

## Flask Hooks

Flask `before_request` and `after_request` hooks enforce RBAC on every MLflow API call.

### Before-Request Hook

Runs before each MLflow API handler:

1. Skips unprotected routes (`/static`, `/health`, etc.)
2. Extracts auth context from the bridge
3. Returns 401 if unauthenticated
4. Finds the appropriate validator by mapping the request to a MLflow protobuf message type
5. Skips authorization for admin users
6. Calls the validator function (e.g., `validate_can_read_experiment`) — returns 403 on failure

The hook maps ~60 MLflow protobuf request types to validator functions, covering experiments, runs, models, model versions, scorers, prompts, gateway resources, workspaces, logged models, and artifacts.

### After-Request Hook

Runs after each MLflow API handler (only on success):

| Action | Trigger |
|--------|---------|
| **Auto-grant MANAGE** | On `CreateExperiment`, `CreateRegisteredModel`, `RegisterScorer`, `CreateGateway*`, `CreateWorkspace` — grants the creator MANAGE permission |
| **Filter search results** | On `SearchExperiments`, `SearchRegisteredModels`, `SearchLoggedModels`, `ListGateway*`, `ListWorkspaces` — removes resources the user cannot read |
| **Cascade deletes** | On `DeleteRegisteredModel`, `DeleteScorer`, `DeleteGateway*`, `DeleteWorkspace` — removes all associated permission records |
| **Rename propagation** | On `RenameRegisteredModel`, `UpdateGatewayEndpoint` — updates permission records to match the new name |

The FastAPI helpers (`get_authenticated_username` and friends) never validate a credential themselves: they use only the
identity the middleware established, or the session.

### GraphQL Authorization

A custom Graphene middleware enforces permissions on MLflow's `/graphql` endpoint:

- Intercepts queries for experiments, runs, artifacts, and model versions
- Returns `null` for unauthorized fields (does not raise errors)
- Filters `experiment_ids` in search queries to only include readable experiments
- Installed via monkey-patching MLflow's GraphQL middleware factory

## Data Access Layer

```
Routers / Hooks / Validators
        │
        ▼
┌─────────────────────┐
│  SqlAlchemyStore     │  ← Facade (singleton)
│  (store.py)          │
└─────────┬───────────┘
          │
          ▼
┌─────────────────────┐
│  Repository Classes  │  ← 20+ repositories, one per entity type
│  (repository/)       │
└─────────┬───────────┘
          │
          ▼
┌─────────────────────┐
│  ORM Models          │  ← SQLAlchemy declarative models
│  (db/models/)        │
└─────────┬───────────┘
          │
          ▼
┌─────────────────────┐
│  Database            │  ← SQLite / PostgreSQL / MySQL
└─────────────────────┘
```

- **SqlAlchemyStore**: Singleton facade that delegates to repository classes. All database operations go through this layer.
- **Repositories**: Individual CRUD classes for each entity type (UserRepository, GroupRepository, ExperimentPermissionRepository, etc.)
- **ORM Models**: SQLAlchemy models prefixed with `Sql` (e.g., `SqlUser`, `SqlExperimentPermission`). Table definitions with `Mapped[T]` type annotations.
- **Entities**: Plain Python classes representing domain objects, decoupled from the ORM.
- **Alembic**: Manages schema migrations automatically on startup.

## Caching

Two independent caching layers reduce database load and external HTTP calls:

### JWKS Cache

The OIDC provider's signing keys (JWKS) are fetched once and cached in-process for `OIDC_JWKS_CACHE_TTL_SECONDS` (default: 300). On a JWT signature failure or an unknown `kid` the cached keys stay in place until a fetch replaces them; the refresh fetch happens at most once per key per 5 seconds (handles key rotation). One rule decides a signature failure: a token is a 401 only when a key set fetched after the request began still rejects it, or when it provably was not signed by a key rotated since the held keys were fetched. Inside the window a token the held keys reject gets a retryable 503 (not judged) only if its `iat`/`nbf` is within 60 seconds (clock skew) of the key fetch or later, or its `kid` is unknown to them and it has no readable `iat`/`nbf`; otherwise it is a 401: a token whose time claims all precede the fetch (an unknown `kid` then names a retired key), or a known `kid` with no `iat`/`nbf`. This cache is always local (in-process) because JWKS data is identical across replicas. Expired keys are never served: an identity provider outage longer than the TTL stops bearer traffic with a 503 (raise the TTL to ride out longer ones). Concurrent misses (after the TTL, or on a rotation refetch) are coalesced: one request fetches while the others wait for its result, so a burst of requests sends the identity provider one discovery and one JWKS request per replica rather than one per request. A 401, 403 or 404 from a key source is retryable (503) for its first 3 consecutive answers and a wrong-URL fault after that, until a fetch succeeds. If that fetch fails, every waiter fails with it (no keys are granted and nothing is cached), and the next request tries again. A caller refreshing after a bad signature (key rotation) never accepts a fetch that began before it asked: it waits for that one, then uses a fetch that began afterwards (a burst shares one), and at most one refresh fetch per key starts every 5 seconds, whether the previous one succeeded or failed. Waiters give up after `2 * OIDC_HTTP_TIMEOUT_SECONDS + 5` seconds and deny. Bearer-token validation, which may perform that fetch, is inline when the keys are cached, awaits an in-flight fetch asynchronously (no thread held), and only the request that starts a fetch runs on a dedicated pool of 8 worker threads (a full pool answers 503 with `Retry-After`), so it never blocks the ASGI event loop or the default executor. The database lookups that follow (identity binding, first-use provisioning, the user's auth facts, the service-account checks) run in a separate bounded pool of up to 8 threads (`mlflow-oidc-auth-db`, sized from the database pool: 5 by default) in a copy of the request's context; the context variables they inform are set on the loop from what they return, and a full queue is the same retryable 503. First-use provisioning and the identity link are one unit, serialized per username.

### Permission Cache

Permission resolution results (the computed permission for a user + resource pair) are cached with a TTL of `PERMISSION_CACHE_TTL_SECONDS` (default: 30). The cache is automatically invalidated whenever permissions are created, updated, or deleted through the `SqlAlchemyStore`.

Decisions are made by one resolver, `mlflow_oidc_auth/utils/grant_context.py`, for single checks, MLflow list/search filters and the FastAPI batch endpoints alike. It reads a user's grants once per resource type (direct, group, pattern and group-pattern grants, a fixed number of statements however many resources are then resolved) and decides each resource in memory. Those per-user grant sets are cached under the same TTL and flushed by the same store writes as the decision cache, behind an invalidation generation guard; a failed read is never cached.

The cache backend is configurable via `CACHE_BACKEND`:
- **`local`** (default): In-process TTL cache. Suitable for single-replica deployments.
- **`redis`**: Shared Redis-compatible instance (Redis, Valkey, Dragonfly, KeyDB). Required for multi-replica deployments where permission changes must propagate immediately across all replicas. Requires `CACHE_REDIS_URL` to be set. Install with `pip install "mlflow-oidc-auth[cache]"`.

The workspace permission cache uses the same backend and has separate configuration (`WORKSPACE_CACHE_TTL_SECONDS`, `WORKSPACE_CACHE_MAX_SIZE`).

## Configuration System

```
┌───────────────────────────────────────────────┐
│  ConfigManager (chain-of-responsibility)       │
│  ┌─────────┐ ┌──────────┐ ┌──────┐ ┌───────┐ │
│  │ AWS     │→│ Azure    │→│ Vault│→│ K8s   │→│→ Environment Variables
│  │ Secrets │ │ KeyVault │ │      │ │Secrets│ │
│  └─────────┘ └──────────┘ └──────┘ └───────┘ │
└───────────────────────────────────────────────┘
```

The first provider that returns a value wins. Environment variables are always available as a fallback. See [Configuration Providers](configuration-providers) for details.

## Health Endpoints

| Endpoint | Purpose | Checks |
|----------|---------|--------|
| `GET /health` | Basic health check | Returns `{"status": "ok"}` |
| `GET /health/live` | Liveness probe | Lightweight, always returns 200 |
| `GET /health/ready` | Readiness probe | Verifies OIDC provider connectivity and database access |
| `GET /health/startup` | Startup probe | Checks if OIDC client is initialized |

Use these with Kubernetes probe configuration:
```yaml
livenessProbe:
  httpGet:
    path: /health/live
    port: 8080
readinessProbe:
  httpGet:
    path: /health/ready
    port: 8080
startupProbe:
  httpGet:
    path: /health/startup
    port: 8080
  failureThreshold: 30
  periodSeconds: 2
```

## MLflow UI Integration

The plugin injects HTML into MLflow's built-in UI via `mlflow_oidc_auth/hack.py`:

- Adds "Sign In" / "Sign Out" navigation links
- Adds a link to the permission management UI (`/oidc/ui/`)
- Controlled by `EXTEND_MLFLOW_MENU` configuration (default: `true`)

This uses string replacement on MLflow's served HTML — it is a deliberate hack due to the plugin boundary (the plugin cannot modify MLflow core behavior).

## Entry Points

### MLflow Plugin

```toml
# pyproject.toml
[project.entry-points."mlflow.app"]
oidc-auth = "mlflow_oidc_auth.app:app"
```

Activated with: `mlflow server --app-name oidc-auth`

### CLI Wrapper

```toml
[project.scripts]
mlflow-oidc-server = "mlflow_oidc_auth.cli:run"
```

The `mlflow-oidc-server` command:
1. Loads configuration from cloud providers
2. Sets environment variables
3. Replaces the process with `mlflow server --app-name oidc-auth` via `os.execvp` (zero overhead)

### App Factory

`create_app()` in `mlflow_oidc_auth/app.py`:
1. Creates the FastAPI application
2. Configures the middleware stack via `add_middleware_stack()` (outermost first: Proxy → Session → Workspace → Auth → Permission)
3. Registers all routers
4. Creates the MLflow Flask app
5. Mounts Flask via `AuthAwareWSGIMiddleware`
6. Runs Alembic database migrations
7. Creates the default admin user
8. Installs GraphQL authorization middleware
