# Installation

## Requirements

- Python >=3.11 (3.14 recommended)
- MLflow >=3.16.0, <4
- An OIDC-compatible identity provider (Keycloak, Okta, Auth0, Azure AD, Google, etc.)

> **MLflow 3.16 is now the floor.** The MCP server registry permissions need MLflow 3.15+ and the
> assistant routes 3.16; a deployment on MLflow 3.14 or 3.15 upgrades MLflow along with the plugin.

> **Upgrading from an MLflow 3.10–3.13 deployment:** MLflow 3.14 puts the filesystem
> tracking and model registry backends (the default `./mlruns` directory) into maintenance
> mode and refuses to start against them. Migrate to a database backend before upgrading —
> `mlflow migrate-filestore` moves existing data losslessly — or set
> `MLFLOW_ALLOW_FILE_STORE=true` to opt out of the check. This affects MLflow's own storage,
> not the plugin's `OIDC_USERS_DB_URI` auth database.

## Package Installation

The plugin is available on [PyPI](https://pypi.org/project/mlflow-oidc-auth/).

### Full Installation (Recommended)

Includes the complete MLflow package with the UI:

```bash
pip install "mlflow-oidc-auth"
```

Since `mlflow>=3.16.0` is a dependency, the full MLflow package (including the tracking UI) is installed automatically.

### With Cloud Provider Support

Install with extras for your deployment environment:

```bash
# AWS (Secrets Manager + Parameter Store)
pip install "mlflow-oidc-auth[aws]"

# Azure (Key Vault)
pip install "mlflow-oidc-auth[azure]"

# HashiCorp Vault
pip install "mlflow-oidc-auth[vault]"

# Redis cache backend (for multi-replica deployments)
pip install "mlflow-oidc-auth[cache]"

# All cloud providers
pip install "mlflow-oidc-auth[cloud]"
```

See [Configuration Providers](configuration-providers) for details on each provider.

### With SAML 2.0 Support

```bash
pip install "mlflow-oidc-auth[saml]"
```

Adds python3-saml and python-xmlsec, which ship binary wheels for Linux, macOS and Windows, so no
compiler or `libxmlsec1` headers are needed. Only required to configure a `type: saml` provider;
without it the plugin runs unchanged and any SAML provider is skipped with a logged reason. See
[SAML Authentication](saml-auth).

## Assistant tool authentication

Assistant tools can authenticate as the signed-in user with MLflow's short-lived
delegation credentials. This requires an MLflow build with Assistant delegation
and the `MLFLOW_ENABLE_ASSISTANT_DELEGATION` opt-in; MLflow 3.16 does not provide
these capabilities. Enable the opt-in in the server environment when starting
with `--app-name oidc-auth`.

Delegated requests retain the user's workspace and resource permission checks.
Inactive or deleted users are denied. Delegation does not support service
accounts or interactive-login-only operations such as issuing access tokens.
The server manages the signing key; do not configure or copy it into tool or job
environments.

## OIDC Provider Setup

Before starting the server, register a client application with your OIDC provider.

### Required OIDC Configuration

1. **Client type**: Confidential (with a client secret)
2. **Grant type**: Authorization Code
3. **Redirect URI**: `https://your-mlflow-host/callback`
4. **Scopes**: `openid`, `email`, `profile`
5. **Token claims**: The ID token must include `email` (or `preferred_username`) and `groups`. The claim(s) used for the login identity are configurable via `OIDC_USERNAME_FIELD` — see [Configuration Reference](configuration#oidc-authentication)

### Provider-Specific Notes

**Keycloak:**
- Create a client in your realm with "Client authentication" enabled
- Add a mapper for the `groups` claim (Type: "Group Membership", Token Claim Name: `groups`)
- Ensure users are members of at least one allowed group (default: `mlflow`)

**Okta:**
- Create a Web Application in the Applications dashboard
- Add a Groups claim to the ID token (name: `groups`, filter: matches your group names)
- Assign users to the `mlflow` group (or your configured group name)

**Azure AD / Entra ID:**
- Register an application in Azure AD
- Add a client secret under "Certificates & secrets"
- Choose how groups reach the plugin: as object IDs in the token's `groups` claim, or by name
  through the bundled Microsoft Graph plugin, which needs the delegated permissions `User.Read` and
  `GroupMember.Read.All`. The two take different values in `OIDC_GROUP_NAME`; see
  [Microsoft Entra ID](troubleshooting#microsoft-entra-id-azure-ad)

**Auth0:**
- Create a Regular Web Application
- Enable the Authorization Code grant
- Use an Auth0 Action or Rule to add a `groups` claim to the ID token

## Starting the Server

### Using MLflow Directly

```bash
# With environment file
mlflow --env-file .env server --app-name oidc-auth --host 0.0.0.0 --port 8080

# With environment variables
export OIDC_DISCOVERY_URL=https://your-idp.example.com/.well-known/openid-configuration
export OIDC_CLIENT_ID=your-client-id
export OIDC_CLIENT_SECRET=your-client-secret
export SECRET_KEY=your-random-secret
mlflow server --app-name oidc-auth --host 0.0.0.0 --port 8080
```

> **Note:** The `--env-file` flag must come before the `server` subcommand.

### Using the Wrapper CLI

The `mlflow-oidc-server` command loads configuration from cloud providers before starting MLflow:

```bash
# Basic usage (passes all flags to mlflow server)
mlflow-oidc-server --host 0.0.0.0 --port 8080 --workers 4

# Show resolved configuration (secrets masked)
mlflow-oidc-server --show-config

# Dry run (see what would be executed)
mlflow-oidc-server --dry-run --host 0.0.0.0 --port 8080
```

### With a Database Backend

For production, use PostgreSQL or MySQL instead of the default SQLite:

```bash
export MLFLOW_BACKEND_STORE_URI="postgresql://user:pass@host:5432/mlflow"
export OIDC_USERS_DB_URI="postgresql://user:pass@host:5432/mlflow_auth"
mlflow-oidc-server --host 0.0.0.0 --port 8080
```

A bare `postgresql://` URL uses SQLAlchemy's default driver, which is `psycopg` (version 3) on
SQLAlchemy 2.1 and later. The plugin does not install a PostgreSQL driver, so install one yourself:
`pip install "psycopg[binary]"`. To keep using psycopg2, install it and name it in the URL:
`postgresql+psycopg2://user:pass@host:5432/mlflow`.

SQL Server 2022 works for the auth database too, with a driver you install yourself, for example
`pip install pymssql` and `mssql+pymssql://user:pass@host:1433/mlflow_auth`.

The plugin uses two databases:
- **MLflow tracking database** (`MLFLOW_BACKEND_STORE_URI`) — Managed by MLflow for experiments, runs, models
- **Auth database** (`OIDC_USERS_DB_URI`) — Managed by the plugin for users, groups, permissions

Both can point to different databases on the same server, or to different servers entirely.

## First-Run Setup

On first startup, the plugin:

1. Runs database migrations automatically (Alembic)
2. Creates a default admin user (if none exists)
3. Connects to the OIDC provider to verify configuration

### Default Admin Access

After installation, the first user who logs in via OIDC and belongs to the admin group (`OIDC_ADMIN_GROUP_NAME`, default: `mlflow-admin`) will have full admin privileges.

For API/CLI access before OIDC login, a built-in admin user is created with a random password printed in the server logs on first startup.

### Verifying the Installation

```bash
# Health check
curl http://localhost:8080/health

# Readiness probe (checks OIDC + database)
curl http://localhost:8080/health/ready

# Auth status (should return unauthenticated)
curl http://localhost:8080/auth/status
```

## Docker Deployment

### Basic Docker

```dockerfile
FROM python:3.14-slim

RUN pip install mlflow-oidc-auth

EXPOSE 8080

CMD ["mlflow-oidc-server", "--host", "0.0.0.0", "--port", "8080"]
```

### Kubernetes

See [Configuration Providers](configuration-providers#kubernetes-deployment) for Kubernetes-specific secret mounting and deployment patterns.

Key considerations:
- All replicas **must** share the same `SECRET_KEY` for session cookie validation
- Use `OIDC_USERS_DB_URI` pointing to a shared database (not SQLite)
- Configure `TRUSTED_PROXIES` with your load balancer's CIDR range(s): forwarded headers are ignored until it is set
- For multi-replica deployments, use `CACHE_BACKEND=redis` with a shared Redis-compatible instance (Redis, Valkey, Dragonfly, KeyDB) so permission changes propagate immediately across replicas (install with `pip install "mlflow-oidc-auth[cache]"`)
- Set `OIDC_AUDIENCE` to your client ID to validate JWT audience claims
- Health probes: `/health/live` (liveness), `/health/ready` (readiness), `/health/startup` (startup)

## Upgrading

The plugin runs Alembic database migrations automatically on each startup. No manual migration steps are required.

When upgrading, simply update the package:

```bash
pip install --upgrade mlflow-oidc-auth
```

Restart the server and migrations will be applied automatically.
