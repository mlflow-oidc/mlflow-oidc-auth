import { apiRequest, apiRequestWithStatus } from "./typed-http";
import { createListFetcher } from "./paged-list";
import { grants } from "../../shared/utils/permission-level";
import type {
  EntityPermission,
  ExperimentPermission,
  ModelPermission,
  PromptPermission,
  ExperimentPatternPermission,
  ModelPatternPermission,
  PromptPatternPermission,
} from "../../shared/types/entity";

export const fetchAllGroups = (signal?: AbortSignal) =>
  apiRequest("get", "/api/2.0/mlflow/permissions/groups", { signal });

export const fetchAllGroupDetails = (signal?: AbortSignal) =>
  apiRequest("get", "/api/2.0/mlflow/permissions/groups/details", { signal });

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
  const { data, status } = await apiRequestWithStatus(
    "post",
    "/api/2.0/mlflow/permissions/groups",
    { body: { group_name: groupName } },
  );
  return { message: data.message, status };
};

/**
 * Delete a group with its memberships and every grant it holds, admin-only. A group or
 * membership another source owns (SCIM) is refused with 409 unless `adminOverride` is set.
 */
export const deleteGroup = (groupName: string, adminOverride = false) =>
  apiRequest("delete", "/api/2.0/mlflow/permissions/groups/{group_name}", {
    path: { group_name: groupName },
    body: { admin_override: adminOverride },
  });

export const fetchAllExperiments = (signal?: AbortSignal) =>
  apiRequest("get", "/api/2.0/mlflow/permissions/experiments", { signal });

export const fetchAllModels = (signal?: AbortSignal) =>
  apiRequest("get", "/api/2.0/mlflow/permissions/registered-models", {
    signal,
  });

export const fetchAllPrompts = (signal?: AbortSignal) =>
  apiRequest("get", "/api/2.0/mlflow/permissions/prompts", { signal });

export const fetchExperimentUserPermissions = async (
  experimentId: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/experiments/{experiment_id}/users",
      {
        path: { experiment_id: experimentId },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/experiments/{experiment_id}/users",
  );

export const fetchUserExperimentPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<ExperimentPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/experiments",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/experiments",
  );

export const fetchUserRegisteredModelPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<ModelPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/registered-models",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/registered-models",
  );

export const fetchUserPromptPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<PromptPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/prompts",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/prompts",
  );

// User pattern permission fetchers
export const fetchUserExperimentPatternPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<ExperimentPatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/experiment-patterns",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/experiment-patterns",
  );

export const fetchUserModelPatternPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<ModelPatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/registered-models-patterns",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/registered-models-patterns",
  );

export const fetchUserPromptPatternPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<PromptPatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/prompts-patterns",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/prompts-patterns",
  );

export const fetchModelUserPermissions = async (
  modelName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/registered-models/{name}/users",
      {
        path: { name: modelName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/registered-models/{name}/users",
  );

export const fetchPromptUserPermissions = async (
  promptName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/prompts/{prompt_name}/users",
      {
        path: { prompt_name: promptName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/prompts/{prompt_name}/users",
  );

export const fetchGroupExperimentPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<ExperimentPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/experiments",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/experiments",
  );

export const fetchGroupRegisteredModelPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<ModelPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/registered-models",
  );

export const fetchGroupPromptPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<PromptPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/prompts",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/prompts",
  );

export const fetchExperimentGroupPermissions = async (
  experimentId: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/experiments/{experiment_id}/groups",
      {
        path: { experiment_id: experimentId },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/experiments/{experiment_id}/groups",
  );

export const fetchModelGroupPermissions = async (
  modelName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/registered-models/{name}/groups",
      {
        path: { name: modelName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/registered-models/{name}/groups",
  );

export const fetchPromptGroupPermissions = async (
  promptName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/prompts/{prompt_name}/groups",
      {
        path: { prompt_name: promptName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/prompts/{prompt_name}/groups",
  );

// Group pattern permission fetchers
export const fetchGroupExperimentPatternPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<ExperimentPatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/experiment-patterns",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/experiment-patterns",
  );

export const fetchGroupModelPatternPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<ModelPatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models-patterns",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/registered-models-patterns",
  );

export const fetchGroupPromptPatternPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<PromptPatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/prompts-patterns",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/prompts-patterns",
  );

// Paginated list fetchers for the list pages (server-side `limit`/`offset`/`search`).
export const fetchGroupsPage = createListFetcher(
  "/api/2.0/mlflow/permissions/groups",
  { extract: (body) => body ?? [], displayKey: (group) => group },
);

export const fetchGroupDetailsPage = createListFetcher(
  "/api/2.0/mlflow/permissions/groups/details",
  {
    extract: (body) => body ?? [],
    displayKey: (group) => group.group_name,
  },
);

export const fetchExperimentsPage = createListFetcher(
  "/api/2.0/mlflow/permissions/experiments",
  {
    extract: (body) => body ?? [],
    displayKey: (experiment) => experiment.name,
  },
);

export const fetchModelsPage = createListFetcher(
  "/api/2.0/mlflow/permissions/registered-models",
  {
    extract: (body) => body ?? [],
    displayKey: (model) => model.name,
  },
);

export const fetchPromptsPage = createListFetcher(
  "/api/2.0/mlflow/permissions/prompts",
  {
    extract: (body) => body ?? [],
    displayKey: (prompt) => prompt.name,
  },
);
