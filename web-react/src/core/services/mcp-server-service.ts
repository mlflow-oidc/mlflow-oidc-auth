import { apiRequest } from "./typed-http";
import { createListFetcher } from "./paged-list";
import { grants } from "../../shared/utils/permission-level";
import type { EntityPermission } from "../../shared/types/entity";

// Every MCP server the caller may manage, unpaginated (grant pickers)
export const fetchAllMcpServers = (signal?: AbortSignal) =>
  apiRequest("get", "/api/2.0/mlflow/permissions/mcp-servers", { signal });

// MCP servers of the request's workspace the caller may manage (all of them for an admin).
export const fetchMcpServersPage = createListFetcher(
  "/api/2.0/mlflow/permissions/mcp-servers",
  {
    extract: (body) => body ?? [],
    displayKey: (server) => server.name,
  },
);

// Users and groups holding a grant on one server
export const fetchMcpServerUserPermissions = async (
  name: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/mcp-servers/{name}/users",
      {
        path: { name: name },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/mcp-servers/{name}/users",
  );

export const fetchMcpServerGroupPermissions = async (
  name: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/mcp-servers/{name}/groups",
      {
        path: { name: name },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/mcp-servers/{name}/groups",
  );

// A user's / a group's MCP server permissions (there is no pattern API for MCP servers)
export const fetchUserMcpServerPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/mcp-servers",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/mcp-servers",
  );

export const fetchGroupMcpServerPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/mcp-servers",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/mcp-servers",
  );
