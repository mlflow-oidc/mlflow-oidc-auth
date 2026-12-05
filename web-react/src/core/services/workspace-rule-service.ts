import { apiRequest } from "./typed-http";
import type {
  WorkspaceRuleCreateRequest,
  WorkspaceRuleList,
  WorkspaceRulePermission,
  WorkspaceRulePlan,
  WorkspaceRuleUpdateRequest,
} from "../../shared/types/entity";

// The contract types a rule's `permission`, `mode` and a plan line's `action` as plain strings;
// the server only ever sends the values the narrowed types in `entity.ts` name.

/** Every rule, lowest id (highest precedence) first, with the permission ceiling. */
export const fetchWorkspaceRules = async (
  signal?: AbortSignal,
): Promise<WorkspaceRuleList> =>
  (await apiRequest("get", "/api/3.0/mlflow/workspace-rules", {
    signal,
  })) as WorkspaceRuleList;

/** Create a rule. An `enforce` rule is backfilled by the server before it answers. */
export const createWorkspaceRule = async (
  data: WorkspaceRuleCreateRequest,
): Promise<WorkspaceRulePlan> =>
  (await apiRequest("post", "/api/3.0/mlflow/workspace-rules", {
    body: data,
  })) as WorkspaceRulePlan;

/** Change a rule; the server reconciles its grants in the same call. */
export const updateWorkspaceRule = async (
  ruleId: number,
  data: WorkspaceRuleUpdateRequest,
): Promise<WorkspaceRulePlan> =>
  (await apiRequest("patch", "/api/3.0/mlflow/workspace-rules/{rule_id}", {
    path: { rule_id: ruleId },
    body: data,
  })) as WorkspaceRulePlan;

/** Delete a rule and every grant it created. Manual grants stay. */
export const deleteWorkspaceRule = async (
  ruleId: number,
): Promise<WorkspaceRulePlan> =>
  (await apiRequest("delete", "/api/3.0/mlflow/workspace-rules/{rule_id}", {
    path: { rule_id: ruleId },
  })) as WorkspaceRulePlan;

/** What enforcing a saved rule now would do. Writes nothing. */
export const previewWorkspaceRule = async (
  ruleId: number,
): Promise<WorkspaceRulePlan> =>
  (await apiRequest(
    "get",
    "/api/3.0/mlflow/workspace-rules/{rule_id}/preview",
    { path: { rule_id: ruleId } },
  )) as WorkspaceRulePlan;

/**
 * What a rule that is not saved yet would do if saved now and enforced. Writes nothing.
 * With `rule_id`, previews unsaved changes to that rule, keeping its precedence and grants.
 */
export const previewUnsavedWorkspaceRule = async (data: {
  pattern: string;
  permission: WorkspaceRulePermission;
  rule_id?: number;
}): Promise<WorkspaceRulePlan> =>
  (await apiRequest("post", "/api/3.0/mlflow/workspace-rules/preview", {
    body: data,
  })) as WorkspaceRulePlan;
