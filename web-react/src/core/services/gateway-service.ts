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
  );
