---
title: "Regex patterns and roles"
description: "Grant by name pattern instead of one resource at a time: regex permissions, priority and ties, ReDoS protection, and roles as named pattern sets."
---

A grant does not have to name one resource. Regex patterns grant on every resource
whose name matches, and roles bundle patterns into a named set you give to users and
groups. How these sources rank against direct grants is in
[Permissions](permissions.md#resolution-order).

## Regex Permissions

Regex permissions use Python regular expression syntax to match resource names by pattern rather than by individual resource ID.

### How They Work

1. Patterns are ordered by **priority** (lower number = checked first)
2. The matching pattern with the **best priority** determines the permission; if several match at
   that priority, see [Ties at Equal Priority](#ties-at-equal-priority)
3. Both user-level and group-level regex permissions are supported
4. With workspaces enabled, a pattern applies in the workspace it was made in, or in every
   workspace when made with none selected (see [Workspaces](workspaces.md#pattern-regex-grants))

### Ties at Equal Priority

Several patterns can match at the same priority, for example a broad `.*` pattern from one group and
a narrower `^team-.*` pattern from another. They are resolved by **permission rank**, the same rule
used when a user's groups hold different direct grants on one resource:

1. **Priority decides first.** Only matches at the best (lowest-number) priority count; a better
   priority wins even over a more capable permission.
2. **`NO_PERMISSIONS` wins the tie.** If any match at that priority is `NO_PERMISSIONS`, the result is
   `NO_PERMISSIONS`.
3. **Otherwise the most capable permission wins:** `MANAGE` > `EDIT` > `USE` > `READ`.

| Grants | Tie-break at equal priority |
|---|---|
| Resource patterns (experiments, registered models, prompts, scorers, AI Gateway resources), user and group | Permission rank, `NO_PERMISSIONS` first |
| Direct group grants on one resource | Permission rank, `NO_PERMISSIONS` first |
| Workspace patterns (user and group) | Most permissive of the best-priority matches. This ranks `NO_PERMISSIONS` highest too, so the outcome is the same |

Patterns are always read in `(priority, id)` order. The id never changes the outcome, but it does
decide which of several equally ranked patterns is reported in the debug log.

Before issue #459, a tie between resource patterns went to whichever pattern the database returned
first, so the result could vary. To make one pattern win regardless of rank, give it a lower priority
number.

### Prompts

MLflow stores a prompt as a registered model tagged `mlflow.prompt.is_prompt = "true"`, and its
versions as model versions, so every prompt call is a registered-model or model-version request.
The plugin decides it with the grants of the target's kind:

| | A registered model | A prompt |
|---|---|---|
| Exact-name grants (user, group) | shared | shared |
| Patterns (user, group) | model patterns | prompt patterns |

This applies to every registry call (get, update, rename, tags, aliases, delete, model versions,
`models:/` copy sources), to search results, to GraphQL, and to the prompt grant APIs. A prompt-pattern
`NO_PERMISSIONS` therefore denies a prompt even when a model pattern grants it, and a model pattern
alone gives nothing on a prompt. The kind is read from MLflow, at most once per name per request: a
search result row carries its own tags; on a create, the request's tags decide (as in MLflow). A
name MLflow does not know is treated as a registered model. If the kind cannot be read for any other
reason, the request is denied.

Before #479, MLflow's prompt calls were judged with model patterns, and prompt patterns only applied
to the group prompt grant APIs, the prompt lists and prompt optimization jobs.

### Pattern Examples

| Pattern | Matches |
|---------|---------|
| `.*` | Any resource name |
| `^prod-.*` | Names starting with "prod-" |
| `.*-test$` | Names ending with "-test" |
| `^(dev\|staging)-.*` | Names starting with "dev-" or "staging-" |
| `^team-alpha/.*` | Names under the "team-alpha/" namespace |

### Regex Resolution Example

```
User regex permissions for experiments:
  Priority 1: "^prod-.*"      → NO_PERMISSIONS
  Priority 2: "^dev-.*"       → MANAGE
  Priority 3: ".*"            → READ

For experiment "dev-ml-model":
  1. Check "^prod-.*"   → no match
  2. Check "^dev-.*"    → match → MANAGE
  Result: MANAGE permission
```

### Regex Safety (ReDoS Protection)

Regex patterns are validated on creation/update to prevent Regular Expression Denial of Service (ReDoS) attacks:

- **Maximum pattern length**: 1024 characters. Patterns exceeding this limit are rejected
- **Nested quantifier detection**: Patterns containing nested quantifiers (e.g., `(a+)+`, `(a*)*b`, `(a{2,}){3,}`) are rejected because they can cause catastrophic backtracking
- **Validation errors**: When a pattern is rejected, the server returns an HTTP 400 response with a descriptive error message (e.g., "Pattern exceeds maximum length of 1024 characters" or "Potentially unsafe regex pattern detected: nested quantifiers")

These limits are hardcoded and cannot be configured via environment variables.

## Roles

A role is a named set of patterns that you can give to several users and groups, so that 20 teams
needing the same five patterns take five grants instead of 100. Only administrators can see, define
and assign roles.

- **What it can grant:** patterns on experiments, registered models, prompts, scorers and AI Gateway
  resources, with the same levels as any pattern and, for experiments, a
  [trace limit](resource-permissions.md#limiting-access-to-traces). MCP servers and skills have no patterns, and access to
  workspaces is given by [workspace rules](workspaces.md), so a role cannot hold either.
- **Where it applies:** in one workspace, or in every workspace. This is chosen when the role is
  created and cannot be changed later. Deleting a workspace deletes its roles.
- **How it is resolved:** a role adds no permission source. Given to a user, its patterns count as that user's
  own (`regex`); given to a group, as the group's (`group-regex`). They compete with the other patterns there by
  [priority, then rank](#ties-at-equal-priority), so a direct user or group grant still comes first under the
  default order.
- **Changes apply to every holder at once.** Deleting a role, or taking it away, also ends what it
  denied or limited. A matching pattern is used instead of the workspace permission or the default, so people may
  gain access when a `NO_PERMISSIONS` pattern goes, a trace limit, or a pattern with a level below theirs.

The API is `/api/3.0/mlflow/permissions/roles`. Every change is in the audit log as `role.create`,
`role.update`, `role.delete`, `role.grant.create`, `role.grant.update`, `role.grant.delete`,
`role.assign` or `role.unassign`. A role deleted with its workspace is logged as `role.delete` too.

[Check access](admin-ui.md#check-access) names the role that decided a permission to administrators only.

> **Upgrading:** finish the upgrade on every replica before you create the first role. A replica on an older
> version does not know roles and ignores them, `NO_PERMISSIONS` patterns included. **Downgrading** deletes all
> roles; the log names those that could have limited someone.
