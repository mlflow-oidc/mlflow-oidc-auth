import type { components } from "../../core/types/generated/openapi";

export type ExperimentListItem = {
  id: string;
  name: string;
  tags: Record<string, string>;
};

export type ModelListItem = {
  aliases: string;
  description: string;
  name: string;
  tags: Record<string, string>;
};

export type PromptListItem = ModelListItem;

export type GroupDetails = {
  group_name: string;
  external_id: string | null;
  member_count: number;
  /** The group, or any membership of it, is owned by a source other than manual. */
  directory_managed?: boolean;
};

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

export type EntityPermission = {
  kind: PermissionKind;
  permission: PermissionLevel;
  name: string;
};

export type ExperimentPermission = {
  name: string;
  id: string;
  permission: PermissionLevel;
  kind: PermissionKind;
};

export type ModelPermission = {
  name: string;
  permission: PermissionLevel;
  kind: PermissionKind;
};

export type PromptPermission = ModelPermission;

export type PermissionItem = ExperimentPermission | ModelPermission;

export type AnyPermissionItem = PermissionItem | PatternPermissionItem;

// Pattern permission types for Regex Mode
export type BasePatternPermission = {
  id: number;
  permission: PermissionLevel;
  priority: number;
  regex: string;
  user_id?: number;
  group_id?: number;
  /** The workspace the pattern applies in, or "*" for every workspace (absent from older servers). */
  workspace?: string;
};

export type ExperimentPatternPermission = BasePatternPermission;

export type ModelPatternPermission = BasePatternPermission & {
  prompt: boolean;
};

export type PromptPatternPermission = ModelPatternPermission;

export type PatternPermissionItem =
  | ExperimentPatternPermission
  | ModelPatternPermission;

export type DeletedExperiment = {
  experiment_id: string;
  name: string;
  lifecycle_stage: string;
  artifact_location: string;
  tags: Record<string, string>;
  creation_time: number;
  last_update_time: number;
};

export type DeletedRun = {
  run_id: string;
  experiment_id: string;
  run_name: string;
  status: string;
  start_time: number;
  end_time: number | null;
  lifecycle_stage: string;
};

export type CleanupFailure = {
  run_id?: string;
  experiment_id?: string;
  error: string;
};

export type CleanupTrashResponse = {
  deleted_runs: string[];
  deleted_experiments: string[];
  total_deleted_runs: number;
  total_deleted_experiments: number;
  failed_runs?: CleanupFailure[];
  failed_experiments?: CleanupFailure[];
};

export type WebhookStatus = "ACTIVE" | "DISABLED";

export type Webhook = {
  webhook_id: string;
  name: string;
  url: string;
  events: string[];
  status: WebhookStatus;
  description?: string;
  secret?: string;
  creation_timestamp: number;
  last_updated_timestamp: number;
};

export type WebhookCreateRequest = {
  name: string;
  url: string;
  events: string[];
  status?: WebhookStatus;
  secret?: string;
  description?: string;
};

export type WebhookUpdateRequest = Partial<WebhookCreateRequest>;

export type WebhookTestRequest = {
  event?: string;
  payload?: Record<string, unknown>;
};

export type WebhookTestResponse = {
  success: boolean;
  response_status?: number;
  response_body?: string;
  error_message?: string;
};

// Gateway types
export type GatewayEndpointListItem = {
  name: string;
  type: string;
  description: string;
  route_type: string;
  auth_type: string;
};

export type GatewaySecretListItem = {
  key: string;
};

export type GatewayModelListItem = {
  name: string;
  source: string;
};

// MCP server registry types
export type McpServerListItem = {
  name: string;
  display_name?: string | null;
  description?: string | null;
  status?: string | null;
  latest_version?: string | null;
  workspace?: string | null;
};

// Skill registry types. `name` is the grant key: "<name>" or "@<organization>/<name>".
export type SkillListItem = {
  name: string;
  organization?: string;
  skill_name: string;
  description?: string | null;
  status?: string | null;
  latest_version?: number | null;
  workspace?: string | null;
};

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
export type WorkspaceRule = {
  id: number;
  name: string;
  pattern: string;
  permission: WorkspaceRulePermission;
  mode: WorkspaceRuleMode;
  enabled: boolean;
  created_by: string | null;
  created_at: string;
  updated_at: string;
};

export type WorkspaceRuleList = {
  rules: WorkspaceRule[];
  /** WORKSPACE_RULES_MAX_PERMISSION: no rule may grant more. */
  max_permission: WorkspaceRulePermission;
  /** The permissions a rule may grant under the ceiling, lowest first. */
  allowed_permissions: WorkspaceRulePermission[];
};

export type WorkspaceRuleChangeAction =
  | "grant"
  | "update"
  | "keep"
  | "remove"
  | "skip"
  | "shadowed";

/** One line of a rule's plan: what happens to one group's grant on one workspace. */
export type WorkspaceRuleChange = {
  action: WorkspaceRuleChangeAction;
  group: string;
  workspace: string;
  permission: string | null;
  reason: string | null;
  previous: string | null;
  /** Whether it was written. Always false in a preview and for a report-mode rule. */
  applied: boolean;
  /** The rule this line belongs to; a delete also lists grants another rule took over. */
  rule_id: number | null;
};

export type WorkspaceRulePlan = {
  rule: WorkspaceRule | null;
  changes: WorkspaceRuleChange[];
  /** Set when the rule was saved but its grants could not be updated; saving again retries. */
  error?: string | null;
};

export type WorkspaceRuleCreateRequest = {
  name: string;
  pattern: string;
  permission: WorkspaceRulePermission;
  mode: WorkspaceRuleMode;
  enabled: boolean;
};

export type WorkspaceRuleUpdateRequest = Partial<WorkspaceRuleCreateRequest>;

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
