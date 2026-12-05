import { apiRequest } from "./typed-http";
import { createListFetcher } from "./paged-list";
import { grants } from "../../shared/utils/permission-level";
import type {
  EntityPermission,
  BasePatternPermission,
} from "../../shared/types/entity";

// Gateway Lists
export const fetchAllGatewayEndpoints = (signal?: AbortSignal) =>
  apiRequest("get", "/api/2.0/mlflow/permissions/gateways/endpoints", {
    signal,
  });

export const fetchAllGatewaySecrets = (signal?: AbortSignal) =>
  apiRequest("get", "/api/2.0/mlflow/permissions/gateways/secrets", { signal });

export const fetchAllGatewayModels = (signal?: AbortSignal) =>
  apiRequest("get", "/api/2.0/mlflow/permissions/gateways/model-definitions", {
    signal,
  });

// Paginated gateway lists for the list pages
export const fetchGatewayEndpointsPage = createListFetcher(
  "/api/2.0/mlflow/permissions/gateways/endpoints",
  {
    extract: (body) => body ?? [],
    displayKey: (endpoint) => endpoint.name,
  },
);

export const fetchGatewaySecretsPage = createListFetcher(
  "/api/2.0/mlflow/permissions/gateways/secrets",
  {
    extract: (body) => body ?? [],
    displayKey: (secret) => secret.key,
  },
);

export const fetchGatewayModelsPage = createListFetcher(
  "/api/2.0/mlflow/permissions/gateways/model-definitions",
  {
    extract: (body) => body ?? [],
    displayKey: (model) => model.name,
  },
);

// User Permissions for Gateway Resources
export const fetchUserGatewayEndpointPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/gateways/endpoints",
  );

export const fetchUserGatewaySecretPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/gateways/secrets",
  );

export const fetchUserGatewayModelPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions",
  );

// User Pattern Permissions for Gateway Resources
export const fetchUserGatewayEndpointPatternPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<BasePatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints-patterns",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/gateways/endpoints-patterns",
  );

export const fetchUserGatewaySecretPatternPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<BasePatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets-patterns",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/gateways/secrets-patterns",
  );

export const fetchUserGatewayModelPatternPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<BasePatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions-patterns",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions-patterns",
  );

// Group Permissions for Gateway Resources
export const fetchGroupGatewayEndpointPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints",
  );

export const fetchGroupGatewaySecretPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets",
  );

export const fetchGroupGatewayModelPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions",
  );

// Group Pattern Permissions for Gateway Resources
export const fetchGroupGatewayEndpointPatternPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<BasePatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints-patterns",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints-patterns",
  );

export const fetchGroupGatewaySecretPatternPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<BasePatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets-patterns",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets-patterns",
  );

export const fetchGroupGatewayModelPatternPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<BasePatternPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions-patterns",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions-patterns",
  );

// Resource User Permissions
export const fetchGatewayEndpointUserPermissions = async (
  name: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/gateways/endpoints/{name}/users",
      {
        path: { name: name },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/gateways/endpoints/{name}/users",
  );

export const fetchGatewaySecretUserPermissions = async (
  name: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/gateways/secrets/{name}/users",
      {
        path: { name: name },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/gateways/secrets/{name}/users",
  );

export const fetchGatewayModelUserPermissions = async (
  name: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/gateways/model-definitions/{name}/users",
      {
        path: { name: name },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/gateways/model-definitions/{name}/users",
  );

// Resource Group Permissions
export const fetchGatewayEndpointGroupPermissions = async (
  name: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/gateways/endpoints/{name}/groups",
      {
        path: { name: name },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/gateways/endpoints/{name}/groups",
  );

export const fetchGatewaySecretGroupPermissions = async (
  name: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/gateways/secrets/{name}/groups",
      {
        path: { name: name },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/gateways/secrets/{name}/groups",
  );

export const fetchGatewayModelGroupPermissions = async (
  name: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/gateways/model-definitions/{name}/groups",
      {
        path: { name: name },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/gateways/model-definitions/{name}/groups",
  );
