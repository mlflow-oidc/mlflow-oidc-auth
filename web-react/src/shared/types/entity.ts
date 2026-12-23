import type { components } from "../../core/types/generated/openapi";
import type { Narrow } from "./contract";

type Schemas = components["schemas"];

export type ExperimentListItem = Schemas["ExperimentSummary"];

export type ModelListItem = Schemas["RegisteredModelListItem"];

export type PromptListItem = ModelListItem;

export type GroupDetails = Schemas["GroupDetail"];

export type PermissionLevel =
  | "READ"
  | "USE"
  | "EDIT"
  | "MANAGE"
  | "NO_PERMISSIONS";

export type PermissionKind =
  | "user"
  | "group"
  | "regex"
  | "group-regex"
  | "fallback"
  | "workspace"
  | "workspace-deny"
  | "service-account";

export type PermissionType =
  | "experiments"
  | "models"
  | "prompts"
  | "ai-endpoints"
  | "ai-secrets"
  | "ai-models"
  | "mcp-servers"
  | "skills";

/** Permission types that also have regex (pattern) permissions. MCP servers and skills have none. */
export type RegexPermissionType = Exclude<
  PermissionType,
  "mcp-servers" | "skills"
>;

export const supportsRegexPermissions = (
  type: PermissionType,
): type is RegexPermissionType => type !== "mcp-servers" && type !== "skills";

/**
 * A grant row as the UI reads it: the contract types `permission` and `kind` as plain strings.
 * `grants()` narrows `permission` to a {@link GrantedPermission} at run time (a value that is not
 * a level is kept and reported, never dropped) and `kind` to {@link PermissionKind}, which the
 * server only ever sends; every other field stays the contract's.
 */
export type Granted<T extends { permission: string }> = Omit<
  T,
  "permission" | "kind"
> & { permission: GrantedPermission } & ("kind" extends keyof T
    ? { kind: PermissionKind }
    : unknown);

/** A user's, group's or resource's grant: a name, a level and why it applies. */
export type EntityPermission = Granted<Schemas["NamedPermissionSummary"]> &
  Partial<
    Pick<
      Schemas["ExperimentPermissionSummary"],
      "traces_permission" | "traces_limit"
    >
  >;

/** What an experiment grant allows on the experiment's traces. */
export type TracesPermission = NonNullable<
  Schemas["ExperimentRegexCreate"]["traces_permission"]
>;

export type ExperimentPermission = Granted<
  Schemas["ExperimentPermissionSummary"]
>;

export type ModelPermission = EntityPermission;

export type PromptPermission = ModelPermission;

export type PermissionItem = ExperimentPermission | ModelPermission;

export type AnyPermissionItem = PermissionItem | PatternPermissionItem;

// Pattern permission types for Regex Mode. A pattern's `id` is a number, except on a user's
// experiment patterns, where the server sends it as a string.
export type BasePatternPermission = Granted<
  Pick<
    Schemas["GroupGatewayRegexPermissionItem"],
    "permission" | "priority" | "regex" | "workspace" | "group_id"
  > &
    Pick<Schemas["UserGatewayRegexPermissionItem"], "user_id"> & {
      id:
        | Schemas["GroupGatewayRegexPermissionItem"]["id"]
        | Schemas["ExperimentRegexPermission"]["id"];
    }
> &
  Partial<Pick<Schemas["ExperimentRegexPermission"], "traces_permission">>;

export type ExperimentPatternPermission = BasePatternPermission;

export type ModelPatternPermission = BasePatternPermission &
  Pick<Schemas["RegisteredModelRegexPermissionRecord"], "prompt">;

export type PromptPatternPermission = ModelPatternPermission;

export type PatternPermissionItem =
  | ExperimentPatternPermission
  | ModelPatternPermission;

export type DeletedExperiment = components["schemas"]["DeletedExperiment"];

export type DeletedRun = components["schemas"]["DeletedRun"];

export type WebhookStatus = "ACTIVE" | "DISABLED";

export type Webhook = Narrow<
  components["schemas"]["WebhookResponse"],
  { status: WebhookStatus }
>;

export type WebhookCreateRequest = Narrow<
  components["schemas"]["WebhookCreateRequest"],
  { status?: WebhookStatus }
>;

export type WebhookUpdateRequest = Partial<WebhookCreateRequest>;

export type WebhookTestRequest = components["schemas"]["WebhookTestRequest"];

export type WebhookTestResponse = components["schemas"]["WebhookTestResponse"];

export type WebhookListResponse = Narrow<
  components["schemas"]["WebhookListResponse"],
  { webhooks: Webhook[] }
>;

// Gateway types
export type GatewayEndpointListItem = Schemas["GatewayEndpointListItem"];

export type GatewaySecretListItem = Schemas["GatewaySecretListItem"];

export type GatewayModelListItem = Schemas["GatewayModelDefinitionListItem"];

// MCP server registry types
export type McpServerListItem = components["schemas"]["McpServerListItem"];

// Skill registry types. `name` is the grant key: "<name>" or "@<organization>/<name>".
export type SkillListItem = Schemas["SkillListItem"];

// Workspace types
export type WorkspaceListItem = {
  name: string;
  description: string;
  default_artifact_root: string;
};

export type WorkspaceListResponse = {
  workspaces: WorkspaceListItem[];
};

/**
 * A permission value the server returned that is not a {@link PermissionLevel}. It should never
 * happen; when it does the UI shows the raw value as is rather than failing the page.
 */
export type UnrecognizedPermission = string & {
  readonly __unrecognizedPermission: true;
};

/** A grant's permission as the UI receives it: a level, or a value it shows as is. */
export type GrantedPermission = PermissionLevel | UnrecognizedPermission;

/**
 * The contract types `permission` as a plain string; the server only ever stores a permission
 * level there, so the UI narrows it — checked at runtime by `withPermissionLevels`, which keeps
 * an unrecognized value rather than dropping the row. Every other field comes from the contract.
 */
type WithPermissionLevel<T extends { permission: string }> = Omit<
  T,
  "permission"
> & { permission: GrantedPermission };

/** A user's grant on a workspace. Generated from the API contract. */
export type WorkspaceUserPermission = WithPermissionLevel<
  components["schemas"]["WorkspaceUserPermissionResponse"]
>;

/** A group's grant on a workspace; `rule_id` names the workspace rule that made it, if one did. */
export type WorkspaceGroupPermission = WithPermissionLevel<
  components["schemas"]["WorkspaceGroupPermissionResponse"]
>;

/** How a workspace group rule behaves: `report` writes nothing, `enforce` grants. */
export type WorkspaceRuleMode = "report" | "enforce";

/** A permission a workspace group rule may grant. `NO_PERMISSIONS` is never one. */
export type WorkspaceRulePermission = "READ" | "USE" | "EDIT" | "MANAGE";

/** An admin-managed rule attaching groups to workspaces by group name (issue #418). */
export type WorkspaceRule = Narrow<
  components["schemas"]["WorkspaceRuleResponse"],
  { permission: WorkspaceRulePermission; mode: WorkspaceRuleMode }
>;

export type WorkspaceRuleList = Narrow<
  components["schemas"]["WorkspaceRuleListResponse"],
  {
    rules: WorkspaceRule[];
    /** WORKSPACE_RULES_MAX_PERMISSION: no rule may grant more. */
    max_permission: WorkspaceRulePermission;
    /** The permissions a rule may grant under the ceiling, lowest first. */
    allowed_permissions: WorkspaceRulePermission[];
  }
>;

export type WorkspaceRuleChangeAction =
  | "grant"
  | "update"
  | "keep"
  | "remove"
  | "skip"
  | "shadowed";

/**
 * One line of a rule's plan: what happens to one group's grant on one workspace. `applied` is
 * whether it was written: always false in a preview and for a report-mode rule. `rule_id` is the
 * rule this line belongs to; a delete also lists grants another rule took over.
 */
export type WorkspaceRuleChange = Narrow<
  components["schemas"]["WorkspaceRuleChange"],
  { action: WorkspaceRuleChangeAction }
>;

/** `error` is set when the rule was saved but its grants could not be updated; saving again retries. */
export type WorkspaceRulePlan = Narrow<
  components["schemas"]["WorkspaceRulePlanResponse"],
  { rule: WorkspaceRule | null; changes: WorkspaceRuleChange[] }
>;

export type WorkspaceRuleCreateRequest = Narrow<
  components["schemas"]["WorkspaceRuleCreateRequest"],
  {
    permission: WorkspaceRulePermission;
    mode: WorkspaceRuleMode;
    enabled: boolean;
  }
>;

export type WorkspaceRuleUpdateRequest = Partial<WorkspaceRuleCreateRequest>;

/** A pattern grant of a role, as stored. */
export type RoleGrant = Narrow<
  components["schemas"]["RoleGrantResponse"],
  { resource_type: RoleResourceType }
>;

export type RoleGrantInput = components["schemas"]["RoleGrantCreateRequest"];

/** The types a role can grant. */
export type RoleResourceType = RoleGrantInput["resource_type"];

/** A named set of pattern grants that users and groups can be given (issue #553). */
export type Role = Narrow<
  components["schemas"]["RoleResponse"],
  { grants: RoleGrant[] }
>;

/** Who holds a role: a user (or service account), or a group. */
export type RoleHolder = { username: string } | { group_name: string };

export type WorkspaceCrudCreateRequest = {
  name: string;
  description?: string;
  default_artifact_root?: string;
};

export type WorkspaceCrudUpdateRequest = {
  description: string;
  default_artifact_root?: string;
};

export type WorkspaceCrudResponse = {
  name: string;
  description: string;
  default_artifact_root: string | null;
};

export type WorkspaceMemberCounts = {
  users: number;
  groups: number;
};

/** A stored MLflow 3.18 issue detection schedule, as the schedule guard sees it. */
export type IssueDetectionSchedule =
  components["schemas"]["IssueDetectionScheduleEntry"];
export type IssueDetectionScheduleList =
  components["schemas"]["IssueDetectionScheduleListResponse"];
export type IssueDetectionScheduleCheck =
  components["schemas"]["IssueDetectionScheduleSweepResponse"];
