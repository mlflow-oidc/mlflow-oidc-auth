import { apiRequest } from "./typed-http";
import { createListFetcher } from "./paged-list";
import { grants } from "../../shared/utils/permission-level";
import type { EntityPermission } from "../../shared/types/entity";

// Every skill the caller may manage, unpaginated (grant pickers)
export const fetchAllSkills = (signal?: AbortSignal) =>
  apiRequest("get", "/api/2.0/mlflow/permissions/skills", { signal });

// skills of the request's workspace the caller may manage (all of them for an admin).
export const fetchSkillsPage = createListFetcher(
  "/api/2.0/mlflow/permissions/skills",
  {
    extract: (body) => body ?? [],
    displayKey: (skill) => skill.name,
  },
);

// Users and groups holding a grant on one skill
export const fetchSkillUserPermissions = async (
  name: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest("get", "/api/2.0/mlflow/permissions/skills/{name}/users", {
      path: { name: name },
      signal,
    }),
    "GET /api/2.0/mlflow/permissions/skills/{name}/users",
  );

export const fetchSkillGroupPermissions = async (
  name: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/skills/{name}/groups",
      {
        path: { name: name },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/skills/{name}/groups",
  );

// A user's / a group's skill permissions (there is no pattern API for skills)
export const fetchUserSkillPermissions = async (
  userName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/users/{username}/skills",
      {
        path: { username: userName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/users/{username}/skills",
  );

export const fetchGroupSkillPermissions = async (
  groupName: string,
  signal?: AbortSignal,
): Promise<EntityPermission[]> =>
  grants(
    await apiRequest(
      "get",
      "/api/2.0/mlflow/permissions/groups/{group_name}/skills",
      {
        path: { group_name: groupName },
        signal,
      },
    ),
    "GET /api/2.0/mlflow/permissions/groups/{group_name}/skills",
  );
