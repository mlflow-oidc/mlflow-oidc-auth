import {
  createStaticApiFetcher,
  createDynamicApiFetcher,
} from "./create-api-fetcher.ts";
import { requestWithStatus } from "./api-utils";
import { createPagedFetcher } from "./paged-list";
import { apiRequest } from "./typed-http";
import { STATIC_API_ENDPOINTS } from "../configs/api-endpoints";
import type {
  EntityPermission,
  ExperimentPermission,
  ModelPermission,
  PromptPermission,
  ExperimentListItem,
  ModelListItem,
  PromptListItem,
  ExperimentPatternPermission,
  ModelPatternPermission,
  PromptPatternPermission,
  GroupDetails,
} from "../../shared/types/entity";

export const fetchAllGroups = createStaticApiFetcher<string[]>({
  endpointKey: "ALL_GROUPS",
  responseType: [] as string[],
});

export const fetchAllGroupDetails = createStaticApiFetcher<GroupDetails[]>({
  endpointKey: "GROUPS_DETAILS",
  responseType: [] as GroupDetails[],
});

/**
 * Create a group up front, admin-only (issues #64, #201). Idempotent: creating a group that
 * already exists (including one a directory already owns) succeeds without changing it.
 *
 * `status` is 201 when this call created the group and 200 when it already existed — the caller
 * uses it rather than the response message to tell the two apart.
 */
export const createGroup = async (
  groupName: string,
): Promise<{ message: string; status: number }> => {
  const { data, status } = await requestWithStatus<{ message: string }>(
    STATIC_API_ENDPOINTS.ALL_GROUPS,
    {
      method: "POST",
      body: JSON.stringify({ group_name: groupName }),
    },
  );
  return { message: data.message, status };
};

/**
 * Delete a group with its memberships and every grant it holds, admin-only. A group or
 * membership another source owns (SCIM) is refused with 409 unless `adminOverride` is set.
 */
export const deleteGroup = (
  groupName: string,
  adminOverride = false,
): Promise<{ message: string }> =>
  apiRequest("delete", "/api/2.0/mlflow/permissions/groups/{group_name}", {
    path: { group_name: groupName },
    body: { admin_override: adminOverride },
  });

export const fetchAllExperiments = createStaticApiFetcher<ExperimentListItem[]>(
  {
    endpointKey: "ALL_EXPERIMENTS",
    responseType: [] as ExperimentListItem[],
  },
);

export const fetchAllModels = createStaticApiFetcher<ModelListItem[]>({
  endpointKey: "ALL_MODELS",
  responseType: [] as ModelListItem[],
});

export const fetchAllPrompts = createStaticApiFetcher<PromptListItem[]>({
  endpointKey: "ALL_PROMPTS",
  responseType: [] as PromptListItem[],
});

export const fetchExperimentUserPermissions = createDynamicApiFetcher<
  EntityPermission[],
  "EXPERIMENT_USER_PERMISSIONS"
>({
  endpointKey: "EXPERIMENT_USER_PERMISSIONS",
  responseType: [] as EntityPermission[],
});

export const fetchUserExperimentPermissions = createDynamicApiFetcher<
  ExperimentPermission[],
  "USER_EXPERIMENT_PERMISSIONS"
>({
  endpointKey: "USER_EXPERIMENT_PERMISSIONS",
  responseType: [] as ExperimentPermission[],
});

export const fetchUserRegisteredModelPermissions = createDynamicApiFetcher<
  ModelPermission[],
  "USER_MODEL_PERMISSIONS"
>({
  endpointKey: "USER_MODEL_PERMISSIONS",
  responseType: [] as ModelPermission[],
});

export const fetchUserPromptPermissions = createDynamicApiFetcher<
  PromptPermission[],
  "USER_PROMPT_PERMISSIONS"
>({
  endpointKey: "USER_PROMPT_PERMISSIONS",
  responseType: [] as PromptPermission[],
});

// User pattern permission fetchers
export const fetchUserExperimentPatternPermissions = createDynamicApiFetcher<
  ExperimentPatternPermission[],
  "USER_EXPERIMENT_PATTERN_PERMISSIONS"
>({
  endpointKey: "USER_EXPERIMENT_PATTERN_PERMISSIONS",
  responseType: [] as ExperimentPatternPermission[],
});

export const fetchUserModelPatternPermissions = createDynamicApiFetcher<
  ModelPatternPermission[],
  "USER_MODEL_PATTERN_PERMISSIONS"
>({
  endpointKey: "USER_MODEL_PATTERN_PERMISSIONS",
  responseType: [] as ModelPatternPermission[],
});

export const fetchUserPromptPatternPermissions = createDynamicApiFetcher<
  PromptPatternPermission[],
  "USER_PROMPT_PATTERN_PERMISSIONS"
>({
  endpointKey: "USER_PROMPT_PATTERN_PERMISSIONS",
  responseType: [] as PromptPatternPermission[],
});

export const fetchModelUserPermissions = createDynamicApiFetcher<
  EntityPermission[],
  "MODEL_USER_PERMISSIONS"
>({
  endpointKey: "MODEL_USER_PERMISSIONS",
  responseType: [] as EntityPermission[],
});

export const fetchPromptUserPermissions = createDynamicApiFetcher<
  EntityPermission[],
  "PROMPT_USER_PERMISSIONS"
>({
  endpointKey: "PROMPT_USER_PERMISSIONS",
  responseType: [] as EntityPermission[],
});

export const fetchGroupExperimentPermissions = createDynamicApiFetcher<
  ExperimentPermission[],
  "GROUP_EXPERIMENT_PERMISSIONS"
>({
  endpointKey: "GROUP_EXPERIMENT_PERMISSIONS",
  responseType: [] as ExperimentPermission[],
});

export const fetchGroupRegisteredModelPermissions = createDynamicApiFetcher<
  ModelPermission[],
  "GROUP_MODEL_PERMISSIONS"
>({
  endpointKey: "GROUP_MODEL_PERMISSIONS",
  responseType: [] as ModelPermission[],
});

export const fetchGroupPromptPermissions = createDynamicApiFetcher<
  PromptPermission[],
  "GROUP_PROMPT_PERMISSIONS"
>({
  endpointKey: "GROUP_PROMPT_PERMISSIONS",
  responseType: [] as PromptPermission[],
});

export const fetchExperimentGroupPermissions = createDynamicApiFetcher<
  EntityPermission[],
  "EXPERIMENT_GROUP_PERMISSIONS"
>({
  endpointKey: "EXPERIMENT_GROUP_PERMISSIONS",
  responseType: [] as EntityPermission[],
});

export const fetchModelGroupPermissions = createDynamicApiFetcher<
  EntityPermission[],
  "MODEL_GROUP_PERMISSIONS"
>({
  endpointKey: "MODEL_GROUP_PERMISSIONS",
  responseType: [] as EntityPermission[],
});

export const fetchPromptGroupPermissions = createDynamicApiFetcher<
  EntityPermission[],
  "PROMPT_GROUP_PERMISSIONS"
>({
  endpointKey: "PROMPT_GROUP_PERMISSIONS",
  responseType: [] as EntityPermission[],
});

// Group pattern permission fetchers
export const fetchGroupExperimentPatternPermissions = createDynamicApiFetcher<
  ExperimentPatternPermission[],
  "GROUP_EXPERIMENT_PATTERN_PERMISSIONS"
>({
  endpointKey: "GROUP_EXPERIMENT_PATTERN_PERMISSIONS",
  responseType: [] as ExperimentPatternPermission[],
});

export const fetchGroupModelPatternPermissions = createDynamicApiFetcher<
  ModelPatternPermission[],
  "GROUP_MODEL_PATTERN_PERMISSIONS"
>({
  endpointKey: "GROUP_MODEL_PATTERN_PERMISSIONS",
  responseType: [] as ModelPatternPermission[],
});

export const fetchGroupPromptPatternPermissions = createDynamicApiFetcher<
  PromptPatternPermission[],
  "GROUP_PROMPT_PATTERN_PERMISSIONS"
>({
  endpointKey: "GROUP_PROMPT_PATTERN_PERMISSIONS",
  responseType: [] as PromptPatternPermission[],
});

// Paginated list fetchers for the list pages (server-side `limit`/`offset`/`search`).
const asArray = <T>(body: T[] | undefined): T[] => body ?? [];

export const fetchGroupsPage = createPagedFetcher<string[], string>(
  STATIC_API_ENDPOINTS.ALL_GROUPS,
  { extract: asArray, displayKey: (group) => group },
);

export const fetchGroupDetailsPage = createPagedFetcher<
  GroupDetails[],
  GroupDetails
>(STATIC_API_ENDPOINTS.GROUPS_DETAILS, {
  extract: asArray,
  displayKey: (group) => group.group_name,
});

export const fetchExperimentsPage = createPagedFetcher<
  ExperimentListItem[],
  ExperimentListItem
>(STATIC_API_ENDPOINTS.ALL_EXPERIMENTS, {
  extract: asArray,
  displayKey: (experiment) => experiment.name,
});

export const fetchModelsPage = createPagedFetcher<
  ModelListItem[],
  ModelListItem
>(STATIC_API_ENDPOINTS.ALL_MODELS, {
  extract: asArray,
  displayKey: (model) => model.name,
});

export const fetchPromptsPage = createPagedFetcher<
  PromptListItem[],
  PromptListItem
>(STATIC_API_ENDPOINTS.ALL_PROMPTS, {
  extract: asArray,
  displayKey: (prompt) => prompt.name,
});
