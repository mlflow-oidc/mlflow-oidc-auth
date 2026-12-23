# Named roles and sub-resource permissions

Status: accepted by the maintainer on 2026-12-22. The check access page and trace limits are released, and
roles followed them (decision 4). It answers issue #553. Statements about this
plugin were checked against commit `898e4f89`, and statements about MLflow against MLflow 3.19.0
(`mlflow/server/auth`).

## Recommendation

| Proposal | Worth building? | What to build |
|---|---|---|
| "Check access" page | **Yes, first** | A page over the effective-permission API that already exists. No change to the permission model |
| Sub-resource permissions | **For traces only** | A grant on an experiment can also limit its traces. It can only narrow, never widen |
| Separate permissions for runs, versions, logged models, review queues | **No** | They keep following their parent |
| Named roles | **Yes, but last and small** | A named, reusable set of pattern grants, given to groups or users. No new permission source |

Why this order:

- **The page is the smallest useful step.** An administrator needs it to check the result of either
  of the other two, and it helps today.
- **Traces are a real gap.** They hold prompts and answers, often with personal data. "May read the
  experiment but not its traces" cannot be expressed in any way today.
- **Roles save work but add no new ability.** Groups, group patterns and workspace rules already
  cover most of what roles do. Only repeating the same patterns for many groups remains.

## Decisions

Made by the maintainer on 2026-12-22:

1. **Traces only.** A trace limit is built; every other sub-resource stays with its parent.
2. **A downgrade takes access away rather than giving it.** Dropping the columns would show the
   traces again, so the downgrade first turns each limited grant into `NO_PERMISSIONS`.
3. **`MANAGE` on the experiment is enough to set a trace limit**, as for every other grant on it.
4. **Roles wait** until the check access page and trace limits are released. Then the small version
   described here is built.
5. **Workspace managers cannot define roles in the first version.** Pattern grants are
   administrator-only today, and a role is a set of patterns.

## What exists today

- **Four sources, first match wins.** `PERMISSION_SOURCE_ORDER` defaults to `user`, `group`,
  `regex`, `group-regex` (`mlflow_oidc_auth/config.py`). The first source holding a grant decides,
  and later ones are not read (`walk_sources` in `utils/grant_context.py`).
- **Within a source the strongest grant wins**, and `NO_PERMISSIONS` ranks above all others
  (`compare_permissions` in `permissions.py`). For patterns, only the best priority counts, then the
  same rule applies (`best_matching_regex`).
- **With no grant**, the caller's permission on the request's workspace applies. If the request names
  no workspace, or workspaces are off, `DEFAULT_MLFLOW_PERMISSION` applies (`workspace_fallback`).
- **Traces have no permission of their own** (before this design). Every trace route resolves the experiment and checks
  that (`validators/trace.py`). A scorer is the one child that can have its own grant; without one
  it follows its experiment (`resolve_scorer`).
- **Groups come from** an administrator, SCIM, or OIDC and SAML claims, and each membership records
  its owner (`repository/group.py`).
- **Workspace rules** attach groups to workspaces by group name (`workspace_rules.py`).

## Roles

### What is missing

With 20 team groups that need the same five patterns, an administrator creates 100 pattern grants
and repeats every later change 20 times.

There is a workaround when the plugin or the identity provider can put people in a second group: one
group, say `role-ml-engineer`, holds the patterns, and people belong to both. It fails when the
identity provider owns the groups and nobody can add one, because a group cannot contain a group.

With workspaces enabled the gap is smaller. A group's permission on the workspace already applies to
every resource there without a grant of its own.

### Proposal

A **role** is a name, a description, a scope and a list of pattern grants:

```
Role "ml-engineer"      scope: every workspace, or one workspace
  experiments           ^shared-.*       READ     priority 10
  registered models     ^shared-.*       READ     priority 10
  prompts               .*               EDIT     priority 20
Given to: groups team-a, team-b; user alice
```

- **Only pattern grants.** Exact-name grants are about one resource and gain nothing from sharing.
  MCP servers and skills are left out, because they have no pattern grants
  (`utils/grant_context.py`).
- **A grant on experiments can limit their traces**, like any other experiment pattern.
- **No grants on workspaces.** Workspace rules do that, with a permission ceiling that roles must not
  bypass.
- **Scope works as it does for patterns today:** one workspace, or `*` for every workspace
  (`utils/grant_workspace.py`).

### Assignment

A role is given to **groups and users**, by administrators only. There is no separate mapping from a
claim to a role: a claim already produces groups, and a group can hold a role. A second way in from
the identity provider would need its own ownership and removal rules for no added ability.

### Changing and deleting

Role grants are **read live**, not copied to each group:

| Event | Effect |
|---|---|
| A grant in the role changes | Applies to everyone holding the role, once the permission caches are flushed |
| The role is taken from a group or user | They lose its grants |
| The role is deleted | Its grants and assignments go in the same transaction |
| A group or user is deleted | Their assignments go; the role stays |

Copying the grants into the existing pattern tables was considered. It needs no change to the
resolver, and workspace rules do it with a `rule_id` column. It was rejected because one edit would
rewrite rows in up to twelve tables, and a copy can collide with a pattern someone added by hand:
those tables allow each pattern once per holder and workspace.

### Unset or unknown

| Value | Meaning |
|---|---|
| A role with no grants, or given to nobody | Grants nothing |
| A level or resource type this version does not know | `NO_PERMISSIONS` for what the pattern matches; for an unknown resource type nothing is granted. An unknown level is logged and never skipped in favour of a weaker rule |
| A failed read of the roles | The request is denied, as for any other source that fails |

### Compared with MLflow

MLflow 3.19 replaced its per-resource permission tables with roles. Each role belongs to one
workspace and is assigned to users only. Its grants name one resource or `*`, and MLflow has no
groups. Copying that model would lose groups and regular expressions, so it is not a goal.

## Sub-resources

### Which ones

| Sub-resource | Own permission? | Why |
|---|---|---|
| **Traces**, with their assessments | **Yes, narrowing only** | Sensitive content that people with access to the metrics may not be allowed to see |
| Runs | No | An experiment without its runs is an empty page |
| Logged models | No | They are the output of runs; the registry already has its own permissions |
| Model and prompt versions | No | A model or prompt without its versions is only a name |
| Scorer versions | No | A scorer already has its own grant |
| Review queues | No | They already have their own rules (`validators/review.py`) |

MLflow supports nine sub-resource types and shows what each costs. A denied type must also be hidden
wherever another object mentions it: run IDs in metrics, model IDs in versions, and search filters
and sort orders that reveal a hidden value. One type is manageable here. Nine would be a permanent
source of leaks.

### Proposal

Each experiment grant gets a second setting, **Traces**:

| Value | Meaning |
|---|---|
| `INHERIT` | Traces follow the experiment, as today. Stored explicitly |
| `READ` | At most `READ` on traces, even with `EDIT` on the experiment |
| `NO_PERMISSIONS` | No access to traces |

- It exists on all four kinds of experiment grant: user, group, user pattern and group pattern.
- **It only narrows.** The result is what both the experiment level and the trace level allow
  (`intersect_permissions`). Nobody gets traces of an experiment they cannot read. Widening would
  force every trace list to look for exceptions, and would show traces of an experiment that is
  otherwise hidden.
- **It is refused on a `MANAGE` grant**, because a manager could simply remove it. If someone holds
  `MANAGE` on the experiment through any deciding grant, no limit applies. The same goes for
  administrators.
- **It also stops writing.** With `NO_PERMISSIONS` or `READ`, a client cannot log traces to that
  experiment. The form has to say so.

To limit someone whose access comes from the workspace, give their group a pattern grant on `.*` in
that workspace, with the traces set to `NO_PERMISSIONS`. A grant is considered before the workspace
permission, so it decides. It also replaces the workspace level for those experiments, so it must
carry the experiment level they should keep.

### Unset or unknown

An empty value, a value this version does not know, and a trace that cannot be found all mean
**no access to traces**. "Follow the experiment" is never the meaning of a missing value: it is the
stored word `INHERIT`, which the migration writes to existing grants and the database supplies for
new ones.

### Searches and lists

No row needs its own query, because a trace search names its experiments. Today a search is refused
if any named experiment is unreadable (`validate_can_read_traces_from_experiment_ids`); the check
then asks for the trace level instead. The result is all or nothing per experiment, so pages and
page tokens stay as MLflow made them and `hooks/after_request.py` needs no trace filter.

### Every place that must check it

A limit that misses one route is worse than none, so these ship together:

| Path to a trace | Where it is authorized today |
|---|---|
| Trace search, read, tags, delete, assessments, start and end, link to a run | `validators/trace.py` |
| Trace metrics and filter correlation | `validators/trace.py` |
| `get-trace-artifact` | `validators/registered_model.py` |
| Files under `<experiment_id>/traces/…`, including listing, multipart and presigned routes | `validators/experiment.py` |
| OpenTelemetry ingestion, `/v1/traces` | `middleware/fastapi_permission_middleware.py` |
| Scorers run on traces | `validators/stuff.py`, `validators/scorers.py` |
| Issue detection | `validators/issue.py` |
| A gateway endpoint that logs its usage traces to an experiment | `validators/gateway.py` |
| Jobs that read or log traces, by ID or by filter | `validators/job_submission.py`, `validators/prompt_optimization_job.py` |
| Job results, which can quote traces | `validators/job.py`, `middleware/fastapi_permission_middleware.py` |
| A model version made from a folder that holds trace files | `validators/model_version.py` |
| Experiment tags that archive traces, analyze them on a schedule, or say which are scored next | `validators/experiment.py` |
| The check of stored detection schedules | `issue_detection_guard.py` |

A new test should walk MLflow's route table and fail when a route with "trace" in its name is not on
a reviewed list, so an MLflow upgrade cannot add one unnoticed.

### What it does not hide

Text copied out of a trace is not protected by the limit: evaluation result files saved with a run,
evaluation dataset records, and the text of an issue found in a trace. These follow the experiment.
The documentation and the form must say this, because "no access to traces" is easy to read as "no
access to user data".

## Precedence

**Roles do not add a source.** A role's grants count as pattern grants of whoever holds the role:

| Role given to | Read as part of | Decided by |
|---|---|---|
| A user | `regex` | Priority, then level, together with the user's own patterns |
| A group | `group-regex` | The same, together with the patterns of all the user's groups |

This matters for existing deployments. A new source name would be missing from every
`PERMISSION_SOURCE_ORDER` already configured, so roles would silently do nothing there, or need a
special rule. Under the default order a direct user or group grant still beats a role, so an
exception for one resource keeps working.

**The trace limit comes from the source that decided the experiment.** Within that source:

1. The experiment level is found as today.
2. The trace level is found by the same rule over the same grants. `INHERIT` counts as that grant's
   own level.
3. The result is what both allow. `MANAGE` on the experiment ignores the limit.

| Grants in the deciding source | Experiment | Traces |
|---|---|---|
| Group A: `EDIT`, traces `INHERIT` | `EDIT` | `EDIT` |
| Group A: `EDIT`, traces `READ` | `EDIT` | `READ` |
| Group A: `EDIT`, traces `READ`. Group B: `EDIT`, traces `INHERIT` | `EDIT` | `EDIT` |
| Group A: `READ`, traces `NO_PERMISSIONS`. Group B: `EDIT`, traces `INHERIT` | `EDIT` | None |
| Group A: `READ`, traces `NO_PERMISSIONS`. Group B: `MANAGE` | `MANAGE` | `MANAGE` |
| User: `READ`, traces `INHERIT`. Group A: `READ`, traces `NO_PERMISSIONS` | `READ` | `READ` |

The fourth row follows today's rule that `NO_PERMISSIONS` wins within a source. The last row follows
today's rule that the first source decides.

## Query budget

The budget in `docs/performance-baseline.md` covers authentication: 0 to 3 statements per request.
Neither proposal touches `AuthMiddleware`, so **that budget does not change**. The cost falls on the
permission checks, which are cached for `PERMISSION_CACHE_TTL_SECONDS`.

| Proposal | Added statements |
|---|---|
| Check access page | None on other requests; the page calls an existing endpoint |
| Trace limit | **None.** It is a column in rows that are already read |
| Roles | **At most one** per resource type when a user's patterns are not cached, however many roles they hold. None when cached |

Today a pattern read takes two statements per resource type, plus one for the user's groups
(`_load_patterns`). The role read joins the assignments of the user and their groups in one more.
The follow-ups must update the exact counts in `tests/perf/test_query_counts.py`, and prove that the
count does not grow with the number of roles, groups or rows.

The permission cache can be shared through Redis, where values are pickled. A decision that gains a
trace level must use a new cache namespace, as `permissions_v2` did before, so that servers on the
old and the new version never read each other's entries.

## Migration

**A deployment that changes nothing keeps exactly today's behaviour.** Both migrations only add, and
nothing they add has an effect until an administrator uses it.

### Trace limit

- One `NOT NULL` column, `traces_permission`, with the database default `INHERIT`, on
  `experiment_permissions`, `experiment_group_permissions`, `experiment_regex_permissions` and
  `experiment_group_regex_permissions`.
- During a rolling upgrade, a server still on the old version creates grants without the column. The
  database default makes those `INHERIT`, which is what that server meant.
- A server on the old version **ignores limits**. The release note must say: finish the upgrade
  before setting the first one.
- The downgrade is decision 2 above.

### Roles

- Three new tables: `roles` (name, description, workspace; the name is unique per workspace),
  `role_grants` (role, resource type, pattern, priority, level, trace limit) and `role_assignments` (role, and
  either a user or a group).
- The downgrade drops the tables. Holders lose the roles' grants. If a role held a
  `NO_PERMISSIONS` pattern, losing it can widen access, so the downgrade must log which roles did.

### Tests for both

Upgrade and downgrade on SQLite and PostgreSQL, plus a test that resolves a fixed set of grants
before and after the upgrade and finds no difference.

## User interface

The screens reuse what the admin UI has: `PageContainer`, `EntityListTable`, `SearchInput`, `Modal`,
`SearchableSelect`, `PermissionLevelSelect`, `PageStatus` and toasts. The interface never decides
access. It disables what the server would refuse, and says why.

### What changes

| Screen | Change | Who sees it |
|---|---|---|
| **Check access** (new, `/check-access`, in the sidebar) | Ask what a user may do on a resource, and why | Everyone, about themselves. Administrators, about anyone |
| Experiment permissions | A "Traces" column, and a field in the grant and edit dialogs | People who can manage the experiment |
| Experiments tab of a user or group, with and without regex mode | The same column and field | As today |
| **Roles** (new, `/roles`, in the administrator part of the sidebar) | List, create, edit, delete and assign roles | Administrators |
| User and group permission pages | A "Roles" tab | Administrators |

### See why a user has access

```
Check access
-----------------------------------------------------------------
User      [ alice@example.com             v ]
Type      [ Experiment                    v ]
Resource  [ churn-model                   v ]
                                              [ Check access ]

  alice@example.com has READ on churn-model

  Traces      No access
  Decided by  Group permission, held through data-readers
  Workspace   team-a

  [ Open the permissions of churn-model ]
```

- A non-administrator does not see the "User" field; the page is titled "Check my access".
- "Scorer" appears as a further field when the type is a scorer.
- The answer is for the workspace selected in the sidebar, and names it.
- The address holds the question, so an administrator can send someone the link.
- Each source gets one sentence:

| `source` | Text |
|---|---|
| `admin` | Administrators can do everything |
| `user` | Permission given to this user directly |
| `group` | Group permission, held through *groups* |
| `regex` | Pattern *pattern* on this user |
| `group-regex` | Pattern on the group *group*. The pattern text is shown to administrators only, as the API does |
| `workspace` | Their permission on the workspace *workspace*, because no grant covers this resource |
| `default` | The server's default permission, because no grant covers this resource |
| `deactivated` | This account is deactivated |
| none | "No access. You may not have permission to see this, or it does not exist." |

### Limit the traces of an experiment

An administrator or manager opens the experiment's permissions, edits a group's grant and picks a
trace level:

```
Permissions for Experiment churn-model
[+ Add]  [+ Add Service Account]  [+ Add Group]
-----------------------------------------------------------------
Name           Permission   Traces               Kind    Actions
data-readers   READ         No access            group   [edit] [x]
ml-team        EDIT         Follows experiment   group   [edit] [x]

+-- Edit permission for data-readers ---------------------------+
| Permission level   [ READ                                v ]  |
| Traces             [ No access                           v ]  |
|                      Follows experiment                       |
|                      Read only                                |
|                      No access                                |
| They cannot open or log traces here. Files, datasets and      |
| issues that contain copied trace text stay visible.           |
|                                       [ Cancel ]  [ Ok ]      |
+---------------------------------------------------------------+
```

- With `MANAGE` selected, "Traces" shows "Follows experiment" and is disabled: "Managers can change
  permissions, so their access to traces cannot be limited."
- With `READ` selected, "Read only" is not offered, since it changes nothing, unless it is what the grant
  already stores.
- With `NO_PERMISSIONS` selected, the field is hidden.

### Create a role and give it to a group

```
Roles                                             [+ Create role]
[ Search roles...                          ]
-----------------------------------------------------------------
Name          Scope             Grants  Given to          Actions
ml-engineer   Every workspace   3       2 groups, 1 user  [x]
auditor       team-a            1       Nobody            [x]
```

1. **Create role** opens a dialog with name, description and scope. Saving opens the role's page.
2. The role's page has two tabs, like the existing permission pages:

```
Role ml-engineer                          Scope: Every workspace
[ Grants ]  [ Given to ]
-----------------------------------------------------------------
[+ Add grant]
Type          Pattern        Level   Priority   Actions
Experiments   ^shared-.*     READ    10         [edit] [x]
Prompts       .*             EDIT    20         [edit] [x]
```

3. **Given to** has "+ Add User", "+ Add Service Account" and "+ Add Group", with the pickers the
   workspace page uses.

On a user or group page, the "Roles" tab lists the roles they hold and can add or remove one. In
regex mode, patterns from a role are listed with the role's name and a link to it, and cannot be
edited there.

### Empty, error and confirm states

| Situation | What the screen shows |
|---|---|
| No roles yet | "No roles yet. A role is a set of patterns you can give to several groups." and the create button |
| Role without grants | "This role grants nothing yet." |
| Role given to nobody | "Nobody has this role." |
| No trace limits set | Nothing extra; the column reads "Follows experiment" |
| A list fails to load | `PageStatus` with "Try Again" |
| A save fails | The dialog stays open with the values entered, and a toast gives the server's reason |
| The pattern is refused | The server's reason next to the pattern field |
| Checking an unknown user (administrators) | "No user with this name." next to the user field |

Actions that can take away access for many people at once are confirmed with their consequence:

```
+-- Delete role ------------------------------------------------+
| ml-engineer will be deleted. 2 groups and 1 user lose the     |
| access it gives. This cannot be undone.                       |
|                                 [ Cancel ]  [ Delete role ]   |
+---------------------------------------------------------------+
```

If the role contains a `NO_PERMISSIONS` pattern, the dialog adds: "This role also blocks access.
Deleting it may give people access they do not have now." Removing a role from one holder follows
the existing pages, which remove a grant without a confirmation.

### Accessibility

- Everything works with the keyboard. `Modal` is a native dialog, so focus stays inside it and
  Escape closes it. `SearchableSelect` already follows the combobox pattern.
- The result of a check appears in a `role="status"` region, so a screen reader announces it.
- Levels are always written as text and never shown by colour alone.
- Help text and errors are tied to their field with `aria-describedby`. A disabled field gives its
  reason in visible text, not only in a tooltip, which keyboard users cannot reach.
- Icon buttons name their target: "Delete role ml-engineer".
- After a delete, focus moves to the page heading, because the button that had it is gone.
- On narrow screens the check form and its answer stack in one column.

## Follow-up issues

Each step is useful on its own, and nothing depends on the last one being built.

| Order | Issue | Contains | Done when |
|---|---|---|---|
| 1 | Check access page | UI over `GET /api/2.0/mlflow/permissions/effective`, link from the permission pages, docs | UI tests cover each `source`, and a non-administrator can ask only about themselves |
| 2 | Trace limit: storage and decision | Migration, the trace level in the resolver and its caches, the effective-permission API, statement counts. Not settable yet | The before-and-after test finds no difference; an unknown stored value denies |
| 3 | Trace limit: enforcement and API | Every path in the table above, the route-list test, grant API fields. In one release, reviewed by `security-reviewer` | For each path, a limited user is refused and an unlimited one is not |
| 4 | Trace limit: interface and docs | Column, form field, texts, the "does not hide" list | UI tests for the disabled and hidden states |
| 5 | Roles: storage, decision, API | Only after decision 4. Three tables; every reader of patterns: the resolver, creation checks, the workspace grant guard, the orphan report and the effective-permission API | Statement counts do not grow with the number of roles; deleting a role ends its access |
| 6 | Roles: interface and docs | The screens above | UI tests for create, assign and delete |
