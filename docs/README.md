---
title: "MLflow Access Control"
description: "Authentication and access control for MLflow tracking servers: SSO (OIDC, SAML 2.0), SCIM provisioning, service accounts, and per-resource permissions for users, groups and workspaces."
---

Authentication and access control for [MLflow](https://mlflow.org/) tracking servers: single sign-on through OpenID Connect or SAML 2.0, SCIM provisioning, service accounts, and role-based, per-resource permissions for users, groups and workspaces.

It is distributed as the `mlflow-oidc-auth` package and enabled with `--app-name oidc-auth`; the package kept its name as it grew beyond OIDC.

:::note
This project is not affiliated with, endorsed by, or sponsored by the MLflow Project,
Databricks, the Linux Foundation, or LF Projects, LLC. MLflow and related marks are
trademarks of their respective owners. Maintained by Kharkevich Engineering Lab.
:::

![The admin UI showing who can access an experiment, with per-user and per-group permission levels](assets/screenshots/experiment-permissions.png)

## Features

- **Single sign-on** — Authenticate users through any OpenID Connect provider (Keycloak, Okta, Auth0, Azure AD, Google, etc.), confidential or PKCE public clients, or through a SAML 2.0 identity provider; several providers can be configured side by side
- **SCIM 2.0 provisioning** — Create, update and deactivate users and groups from your directory
- **Workload identities and service accounts** — Native authentication of Kubernetes service-account tokens and IdP client-credentials / workload-identity tokens for automation, and personal access tokens for people using the MLflow client from a laptop or notebook (see [Programmatic access](programmatic-access.md))
- **Multiple auth methods** — Server-side sessions (browser), JWT bearer tokens (service-to-service), and basic auth (CLI/SDK)
- **User-level permissions** — Assign READ, USE, EDIT, or MANAGE permissions to individual users per resource
- **Group-based access control** — Organize users into groups with shared permissions, synchronized from the identity provider or SCIM
- **Regex pattern permissions** — Define permissions using regular expressions that match resource names (e.g., `^prod-.*` → READ for all production experiments)
- **Workspace support** — Multi-tenant resource isolation with workspace-scoped experiments, models, webhooks, and trash
- **AI Gateway permissions** — Control access to MLflow AI Gateway endpoints, secrets, and model definitions
- **Prompt and scorer permissions** — Fine-grained access control for MLflow prompts and scorers
- **Webhook management** — Create, test, and manage workspace-scoped webhooks through the admin UI
- **Trash management** — View, restore, and permanently delete experiments and runs from the admin UI
- **Admin UI** — React-based management interface for permissions, users, groups, service accounts, workspaces, webhooks, and trash
- **Pluggable configuration** — Load secrets from AWS Secrets Manager, Azure Key Vault, HashiCorp Vault, Kubernetes Secrets, or environment variables
- **Pluggable cache backend** — In-process TTL cache (default) or shared Redis for multi-replica permission invalidation
- **JWT audience validation** — Optional `aud` claim enforcement to prevent token confusion attacks
- **Trusted proxy validation** — CIDR-based validation of `X-Forwarded-*` headers for secure reverse proxy deployments
- **ReDoS protection** — Regex pattern validation with length limits and nested quantifier detection
- **Permission caching** — TTL-based caching of permission resolution results with automatic invalidation on writes
- **GraphQL authorization** — Permission enforcement on MLflow's GraphQL API
- **Health probes** — Kubernetes-compatible liveness, readiness, and startup health check endpoints
- **MLflow UI integration** — Injects sign-in/sign-out links and permission management navigation into the built-in MLflow UI

## Quick Start

### 1. Install

```bash
pip install "mlflow-oidc-auth[full]"
```

### 2. Configure

Create a `.env` file with your OIDC provider settings:

```bash
OIDC_DISCOVERY_URL=https://your-idp.example.com/.well-known/openid-configuration
OIDC_CLIENT_ID=your-client-id
OIDC_CLIENT_SECRET=your-client-secret
OIDC_GROUP_NAME=mlflow
OIDC_ADMIN_GROUP_NAME=mlflow-admin
SECRET_KEY=your-random-secret-key
```

If your OIDC provider issues a public client (no client secret), declare it with `OIDC_PUBLIC_CLIENT=true` and omit `OIDC_CLIENT_SECRET` — PKCE, which is on by default, authenticates the token exchange instead. A missing secret without the declaration is an error, not a public client ([details](oidc.md#public-clients)):

```bash
OIDC_DISCOVERY_URL=https://your-idp.example.com/.well-known/openid-configuration
OIDC_CLIENT_ID=your-client-id
OIDC_PUBLIC_CLIENT=true
OIDC_GROUP_NAME=mlflow
OIDC_ADMIN_GROUP_NAME=mlflow-admin
SECRET_KEY=your-random-secret-key
```

### 3. Run

```bash
mlflow --env-file .env server --app-name oidc-auth --host 0.0.0.0 --port 8080
```

Or use the wrapper CLI that supports cloud secret providers:

```bash
mlflow-oidc-server --host 0.0.0.0 --port 8080
```

### 4. Access

- **MLflow UI**: `http://localhost:8080/` — Redirects to sign-in
- **Admin UI**: `http://localhost:8080/oidc/ui/` — Permission management interface
- **Health**: `http://localhost:8080/health/ready` — Readiness probe

## How It Works

The plugin runs as a FastAPI application that wraps MLflow's Flask server:

1. **FastAPI** handles authentication (OIDC, SAML, SCIM, tokens), the admin UI, permission management API, and health endpoints
2. **Flask** (MLflow's native app) handles the core MLflow tracking API (experiments, runs, models)
3. **Before-request hooks** intercept every MLflow API call and enforce RBAC before the request reaches MLflow
4. **After-request hooks** auto-grant permissions on resource creation, filter search results, and cascade permission deletes

Authentication context flows from FastAPI middleware through an ASGI-to-WSGI bridge into Flask, so all layers share the same user identity and admin status.

```mermaid
flowchart LR
  C["Browser / API client"] --> MW["Middleware<br/>proxy → session → workspace → auth → permission"]
  MW --> F["FastAPI<br/>login, admin UI, permission API"]
  MW --> FL["Flask MLflow, mounted<br/>experiments, runs, models"]
  F --> DB[("Auth database")]
  FL --> DB
```

The full picture — middleware order, unprotected routes, caching — is in
[Architecture](architecture.md).

## Where to start

- **Setting it up** — [Installation](installation.md), then
  [OIDC authentication](oidc.md) or [SAML authentication](saml-auth.md), and the
  [Configuration reference](configuration.md) for every variable.
- **Giving people and automation access** — [Permissions](permissions.md),
  [Regex patterns and roles](regex-and-roles.md), [Workspaces](workspaces.md),
  [Programmatic access](programmatic-access.md) and the [Admin UI](admin-ui.md) tour.
- **Provisioning from a directory** — [SCIM provisioning](scim.md).
- **Running it in production** — [Deployment](deployment.md),
  [Configuration providers](configuration-providers.md) for cloud secrets,
  [Security hardening](security.md), [Audit log](audit.md) and
  [Troubleshooting](troubleshooting.md).
- **Upgrading** — [Upgrading](upgrading.md) before you move to a new release.
- **Reference** — the [API reference](api-reference.md), the [CLI](cli.md) and
  [Architecture](architecture.md).

## Requirements

- Python >=3.11 (3.14 recommended)
- MLflow >=3.16.0, <4
- An identity provider: OpenID Connect (Keycloak, Okta, Auth0, Azure AD, etc.) or SAML 2.0
- Database: SQLite (default), PostgreSQL, or MySQL

## Links

- [PyPI](https://pypi.org/project/mlflow-oidc-auth/)
- [GitHub](https://github.com/mlflow-oidc/mlflow-oidc-auth)
- [Issues](https://github.com/mlflow-oidc/mlflow-oidc-auth/issues)
