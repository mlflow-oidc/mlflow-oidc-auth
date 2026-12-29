---
title: "Audit log"
description: "Structured JSON audit events for sign-ins, permission changes, provisioning and admin actions: configuration, event format, the full event catalogue, and routing to a SIEM."
---

Security-relevant operations — sign-ins and refusals, permission changes, user and group
lifecycle, provisioning, admin actions — are emitted as structured audit events, one
single-line JSON object per event, on a dedicated logger separate from the application
log.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `AUDIT_LOG_ENABLED` | `true` | Emit audit events. Turning it off silences the trail entirely — there is no second copy |
| `AUDIT_LOG_LEVEL` | `INFO` | Level audit events are logged at. Any Python level name works; an invalid value falls back to `INFO` |

Events go to the Python logger **`mlflow_oidc_auth.audit`**, which does not propagate to
the application logger and formats each record as the bare JSON line on stderr. That
separation is the routing mechanism: point your log collector (Fluent Bit, Vector,
Promtail, the platform's log pipeline) at stderr and select the lines that parse as JSON
with an `event` field, or pre-configure a handler on the `mlflow_oidc_auth.audit` logger
before the first event is emitted. Ship that stream to your SIEM or compliance store,
independently of application logs.

## Event format

```json
{"timestamp": "2026-12-28T19:41:47.123456+00:00", "event": "permission.create", "actor": "alice@example.com", "resource_type": "experiment_permission", "resource_id": "123", "detail": {"username": "bob@example.com", "permission": "EDIT"}, "status": "success"}
```

| Field | Meaning |
|---|---|
| `timestamp` | ISO-8601 UTC |
| `event` | What happened, dotted: `permission.create`, `auth.denied_unknown_user`, … |
| `actor` | Who did it — a username, or a fixed system actor such as `system:cli` for [CLI](cli.md) actions and `anonymous` for refused credentials |
| `resource_type` / `resource_id` | What it acted on, when applicable |
| `detail` | Event-specific context. Secrets are never included; claimed usernames from failed logins are redacted to a length bucket when they are not real accounts |
| `status` | `success`, `denied`, or (rarely) `error` |

Two behaviours worth knowing when you build alerts on this:

- **A failing audit sink does not fail the operation.** For a change that has already
  committed, an emit failure writes the full record to the application log at `ERROR`
  instead of turning the committed change into an error response. Alert on that ERROR
  line too, or a broken pipeline looks like a quiet system.
- **Refusal events are rate-limited.** `auth.denied_bad_credentials` and friends are
  capped per claimed username and in total (with `detail.repeats` counting what was
  suppressed, and a `…_suppressed` marker when the budget is exceeded), so a guessing run
  cannot flood the trail or push other events out — but its volume stays visible. See
  [Troubleshooting](troubleshooting.md#basic-auth-requests-are-refused-with-401).

## Event catalogue

Grouped by prefix. The catalogue grows with features; treat unknown `event` values as
informational rather than dropping them.

**Authentication** — `auth.login`, `auth.logout`, `auth.logout_failed`,
`auth.admitted_by_group_pattern`, `auth.identity_adopted`, `auth.identity_bind_failed`,
`auth.identity_refused`, `auth.token_revocation_failed`, `auth.unavailable_basic_store`,
and the refusals `auth.denied_bad_credentials`,
`auth.denied_bad_credentials_suppressed`, `auth.denied_unknown_user`,
`auth.denied_inactive`, `auth.denied_lookup_error`, `auth.denied_namespace`,
`auth.denied_service_account_source`. SAML adds `auth.saml_acs_error`,
`auth.saml_binding_missing`, `auth.saml_binding_rejected`,
`auth.saml_relaystate_rejected`, `auth.saml_replay_rejected`,
`auth.saml_response_rejected`, `auth.slo_idp_initiated`, `auth.slo_replay_rejected`,
`auth.slo_request_rejected`, `auth.slo_response_rejected`. Sessions:
`session.revoked`; identity binding also emits `identity.refused`.

**Permissions and roles** — `permission.create`, `permission.update`,
`permission.delete`, `permission.provisioned`, `permission.deprovisioned`,
`permission.workspace_unresolved`, `resource.orphaned`; `role.create`, `role.update`,
`role.delete`, `role.assign`, `role.unassign`, `role.grant.create`,
`role.grant.update`, `role.grant.delete`.

**Users and groups** — `user.create`, `user.provisioned`, `user.delete`,
`user.deactivated`, `user.reactivated`, `user.token_create`, `user.token_delete`,
`user.token_rotate`, `user.tokens_revoked`, `user.identity_unbound`,
`user.service_account_source`, `user.can_create_workspaces`,
`user.break_glass_admin_restore`, and the ownership family `user.ownership_claimed`,
`user.ownership_set`, `user.ownership_conflict`, `user.ownership_reconciled`,
`user.ownership_restored`. Groups: `group.create`, `group.delete`,
`group.members_changed`, `group.external_id_set`, `group.ownership_conflict`,
`group.ownership_reconciled`, `group.ownership_restored`, plus
`membership.ownership_reconciled` / `membership.ownership_restored` for membership rows.

**Provisioning** — `scim.request`, `scim.auth_failed`, `scim_token.create`,
`scim_token.rotate`, `scim_token.revoke`; `workspace.provisioned`,
`workspace_rule.create`, `workspace_rule.update`, `workspace_rule.delete`,
`workspace_rule.failed`, `workspace_rule.skipped`.

**Operations** — `trash.cleanup`, `trash.restore`, `trash.permissions_cleanup`,
`trash.permissions_sweep`; `webhook.create`, `webhook.update`, `webhook.delete`;
`issue_detection_schedule.check`, `issue_detection_schedule.paused`.

## Related observability

- **Health probes** — `GET /health/live`, `/health/ready` (OIDC configured + database reachable) and
  `/health/startup` for Kubernetes; see the [API reference](api-reference.md#health-endpoints).
- **Application log** — sign-in failures, JWKS/key-source faults and configuration
  warnings are logged there with the reason; audit events record that they happened.
- **Check access** — to answer "why was this allowed?" for one user and resource, use
  [Check access](admin-ui.md#check-access) or the effective-permission endpoint rather
  than reconstructing it from events.
