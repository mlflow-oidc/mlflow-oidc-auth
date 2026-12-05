import {
  buildApiPath,
  apiRequest,
  type ApiPath,
} from "../../../core/services/typed-http";
import type { PermissionType } from "../../../shared/types/entity";

interface GetPermissionUrlParams {
  entityKind: "user" | "group";
  entityName: string;
  type: PermissionType;
  isPattern?: boolean;
  identifier?: string;
}

type PathsFor = Record<"user" | "group", ApiPath>;

// Every route is a path of the generated API contract, so a route that is renamed or removed on
// the server is a compile error here. `{username}` / `{group_name}` carry the entity, the last
// placeholder the resource (or the pattern's `id`).
const COLLECTION = {
  experiments: {
    user: "/api/2.0/mlflow/permissions/users/{username}/experiments",
    group: "/api/2.0/mlflow/permissions/groups/{group_name}/experiments",
  },
  models: {
    user: "/api/2.0/mlflow/permissions/users/{username}/registered-models",
    group: "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models",
  },
  prompts: {
    user: "/api/2.0/mlflow/permissions/users/{username}/prompts",
    group: "/api/2.0/mlflow/permissions/groups/{group_name}/prompts",
  },
  "ai-endpoints": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints",
    group: "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints",
  },
  "ai-secrets": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets",
    group: "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets",
  },
  "ai-models": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions",
  },
  "mcp-servers": {
    user: "/api/2.0/mlflow/permissions/users/{username}/mcp-servers",
    group: "/api/2.0/mlflow/permissions/groups/{group_name}/mcp-servers",
  },
  skills: {
    user: "/api/2.0/mlflow/permissions/users/{username}/skills",
    group: "/api/2.0/mlflow/permissions/groups/{group_name}/skills",
  },
} as const satisfies Partial<Record<PermissionType, PathsFor>>;

const ITEM = {
  experiments: {
    user: "/api/2.0/mlflow/permissions/users/{username}/experiments/{experiment_id}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/experiments/{experiment_id}",
  },
  models: {
    user: "/api/2.0/mlflow/permissions/users/{username}/registered-models/{name}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models/{name}",
  },
  prompts: {
    user: "/api/2.0/mlflow/permissions/users/{username}/prompts/{name}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/prompts/{prompt_name}",
  },
  "ai-endpoints": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints/{name}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints/{name}",
  },
  "ai-secrets": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets/{name}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets/{name}",
  },
  "ai-models": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions/{name}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions/{name}",
  },
  "mcp-servers": {
    user: "/api/2.0/mlflow/permissions/users/{username}/mcp-servers/{name}",
    group: "/api/2.0/mlflow/permissions/groups/{group_name}/mcp-servers/{name}",
  },
  skills: {
    user: "/api/2.0/mlflow/permissions/users/{username}/skills/{name}",
    group: "/api/2.0/mlflow/permissions/groups/{group_name}/skills/{name}",
  },
} as const satisfies Partial<Record<PermissionType, PathsFor>>;

const PATTERN_COLLECTION = {
  experiments: {
    user: "/api/2.0/mlflow/permissions/users/{username}/experiment-patterns",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/experiment-patterns",
  },
  models: {
    user: "/api/2.0/mlflow/permissions/users/{username}/registered-models-patterns",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models-patterns",
  },
  prompts: {
    user: "/api/2.0/mlflow/permissions/users/{username}/prompts-patterns",
    group: "/api/2.0/mlflow/permissions/groups/{group_name}/prompts-patterns",
  },
  "ai-endpoints": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints-patterns",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints-patterns",
  },
  "ai-secrets": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets-patterns",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets-patterns",
  },
  "ai-models": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions-patterns",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions-patterns",
  },
} as const satisfies Partial<Record<PermissionType, PathsFor>>;

const PATTERN_ITEM = {
  experiments: {
    user: "/api/2.0/mlflow/permissions/users/{username}/experiment-patterns/{id}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/experiment-patterns/{id}",
  },
  models: {
    user: "/api/2.0/mlflow/permissions/users/{username}/registered-models-patterns/{id}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models-patterns/{id}",
  },
  prompts: {
    user: "/api/2.0/mlflow/permissions/users/{username}/prompts-patterns/{id}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/prompts-patterns/{id}",
  },
  "ai-endpoints": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints-patterns/{id}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints-patterns/{id}",
  },
  "ai-secrets": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets-patterns/{id}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets-patterns/{id}",
  },
  "ai-models": {
    user: "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions-patterns/{id}",
    group:
      "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions-patterns/{id}",
  },
} as const satisfies Partial<Record<PermissionType, PathsFor>>;

const PARAM_NAMES = ["experiment_id", "name", "prompt_name", "id"] as const;

/** The contract path template and its path parameters for a permission target. */
export const resolvePermissionPath = ({
  entityKind,
  entityName,
  type,
  isPattern = false,
  identifier,
}: GetPermissionUrlParams): {
  path: ApiPath;
  params: Record<string, string>;
} => {
  const tables = isPattern
    ? { collection: PATTERN_COLLECTION, item: PATTERN_ITEM }
    : { collection: COLLECTION, item: ITEM };
  // MCP servers and skills have user and group grants only; there is no pattern API.
  if (isPattern && (type === "mcp-servers" || type === "skills")) {
    throw new Error(
      `Pattern permissions are not supported for ${type === "skills" ? "skills" : "MCP servers"}`,
    );
  }
  const table: Partial<Record<PermissionType, PathsFor>> = identifier
    ? tables.item
    : tables.collection;
  const paths = table[type];
  if (!paths) throw new Error("Unknown permission type");

  const params: Record<string, string> = {
    username: entityName,
    group_name: entityName,
  };
  if (identifier) {
    for (const name of PARAM_NAMES) params[name] = identifier;
  }
  return { path: paths[entityKind], params };
};

export const getPermissionUrl = (target: GetPermissionUrlParams): string => {
  const { path, params } = resolvePermissionPath(target);
  return buildApiPath(path, params);
};

/**
 * Create, change or remove a grant. The route is chosen at run time from the permission type, so
 * the call is checked against the contract through {@link resolvePermissionPath}'s path table
 * rather than per call.
 */
export const requestPermission = (
  target: GetPermissionUrlParams,
  method: "post" | "patch" | "delete",
  body?: object,
): Promise<unknown> => {
  const { path, params } = resolvePermissionPath(target);
  return apiRequest(method, path as never, { path: params, body } as never);
};

/** How a pattern's workspace reads in a list: "*" (or an older server's none) is every workspace. */
export function patternWorkspaceLabel(
  workspace: string | null | undefined,
): string {
  return !workspace || workspace === "*" ? "All workspaces" : workspace;
}
