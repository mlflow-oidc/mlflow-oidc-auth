---
title: "Deployment"
description: "Run it in production: Docker, Kubernetes, multiple replicas with a shared database and Redis cache, reverse proxies, and health probes."
---

One process serves everything — MLflow's UI and API, sign-in, the admin UI and the
permission API on one port. This page is the production shape; settings are defined in
the [Configuration reference](configuration.md), secrets in
[Configuration providers](configuration-providers.md), and the hardening checklist in
[Security](security.md).

## Docker

```dockerfile
FROM python:3.14-slim

RUN pip install "mlflow-oidc-auth[full]"

EXPOSE 8080

CMD ["mlflow-oidc-server", "--host", "0.0.0.0", "--port", "8080"]
```

[`mlflow-oidc-server`](cli.md#mlflow-oidc-server) loads configuration from cloud
providers, then execs `mlflow server --app-name oidc-auth` with your arguments passed
through — `--workers`, `--backend-store-uri`, `--artifacts-destination` and every other
MLflow flag work as documented by MLflow. Check what a deployment will start with before
it starts:

```bash
mlflow-oidc-server --show-config   # resolved configuration, secrets masked
mlflow-oidc-server --dry-run --host 0.0.0.0 --port 8080
```

Give the container a database backend for MLflow itself and a shared auth database
(`OIDC_USERS_DB_URI`); the SQLite defaults are for evaluation. Artifact storage follows
MLflow's own options — proxied (`--serve-artifacts`, governed by this plugin's
permissions) or direct bucket access (`--no-serve-artifacts`, governed by the bucket).

## Kubernetes

The same container, with configuration from Kubernetes Secrets (mounted as files or
environment) or a cloud provider — see
[Kubernetes deployment](configuration-providers.md#kubernetes-deployment) for the secret
patterns, including workload-identity authentication for pods calling MLflow
([Kubernetes service accounts](kubernetes-auth.md)).

```yaml
# Probes (paths are unauthenticated by design)
livenessProbe:
  httpGet: { path: /health/live, port: 8080 }
readinessProbe:
  httpGet: { path: /health/ready, port: 8080 }   # OIDC configured + database reachable
startupProbe:
  httpGet: { path: /health/startup, port: 8080 }
```

Readiness checks that OIDC is configured and the database answers; it does not call the
IdP. A deployment with no OIDC provider configured never becomes ready — if that is
deliberate, probe `/health/live` instead.

## Multiple replicas (HA)

Replicas are stateless apart from shared stores. All of these must hold:

| Shared | Why |
|---|---|
| `SECRET_KEY` (same value everywhere) | Signs session cookies; a cookie from one replica must validate on another |
| Auth database (`OIDC_USERS_DB_URI`, PostgreSQL/MySQL — not SQLite) | Users, groups, grants, server-side sessions |
| MLflow backend store | Experiments, models, workspaces |
| `MLFLOW_WEBHOOK_SECRET_ENCRYPTION_KEY` | Webhook secrets must decrypt on every replica |
| Redis-compatible cache (`CACHE_BACKEND=redis`, `CACHE_REDIS_URL`) | Permission changes invalidate immediately across replicas; without it each replica's in-process cache expires on its own TTL (`PERMISSION_CACHE_TTL_SECONDS`, default 30) |

Install the cache extra for Redis support: `pip install "mlflow-oidc-auth[cache]"` (it is
included in `[full]`). Redis, Valkey, Dragonfly and KeyDB all work as the shared cache.
The JWKS signing-key cache stays in-process per replica — the keys are identical
everywhere and each replica refreshes its own. Use the same `CACHE_REDIS_URL` and
`CACHE_KEY_PREFIX` (default `mlflow_oidc_auth:`) on every replica and on the trash
cleanup job, or invalidation does not cross processes. Cached values are pickled, so
treat the Redis instance as trusted infrastructure: anyone who can write its keys can
feed pickle to the replicas.

Sessions survive replica loss: the session row is in the shared auth database and the
cookie carries only its opaque id, so any replica can serve any signed-in user.

## Reverse proxy

Terminate TLS at the proxy and tell the server which proxies to trust:

```bash
TRUSTED_PROXIES=10.0.0.0/8        # your load balancer / ingress CIDRs, nothing wider
SESSION_COOKIE_SECURE=true        # users browse over https
```

Forwarded headers are ignored until `TRUSTED_PROXIES` is set — including
`X-Forwarded-Prefix` when the proxy strips a path prefix
(`https://example.com/mlflow/`). With it set, auth and permission decisions run on the
routed path and generated login/callback URLs include the prefix. Register the public
callback URL with the IdP, or set `OIDC_REDIRECT_URI` for the default provider. Details
and failure modes: [Reverse proxies](configuration.md#reverse-proxies) and
[Troubleshooting](troubleshooting.md#links-lose-the-path-prefix-behind-a-reverse-proxy).

Large responses: a successful MLflow response over 16 MiB is sent chunked (no
`Content-Length`) so proxies with a non-streamed response size limit stream it through
instead of failing it.

## Operating it

- **Trash cleanup** on a schedule with
  [`mlflow-oidc-auth trash cleanup --older-than 30d`](cli.md#trash-cleanup) — not
  `mlflow gc`, which orphans permission rows.
- **Audit events** shipped to your SIEM from the `mlflow_oidc_auth.audit` logger; see
  [Audit log](audit.md).
- **Upgrades**: read [Upgrading](upgrading.md) first; database migrations run on
  startup and are reversible, but the notes call out behaviour changes that need a
  decision before the new version serves traffic.
