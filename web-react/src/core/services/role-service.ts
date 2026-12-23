import { narrowTo } from "../../shared/types/contract";
import type {
  Role,
  RoleGrantInput,
  RoleHolder,
} from "../../shared/types/entity";
import { apiRequest } from "./typed-http";

const ROLES = "/api/3.0/mlflow/permissions/roles";
const ROLE = "/api/3.0/mlflow/permissions/roles/{role_id}";
const GRANTS = "/api/3.0/mlflow/permissions/roles/{role_id}/grants";
const GRANT = "/api/3.0/mlflow/permissions/roles/{role_id}/grants/{grant_id}";
const HOLDERS = "/api/3.0/mlflow/permissions/roles/{role_id}/holders";

/** Every role by name, or those one user or one group was given. */
export const fetchRoles = async (
  holder?: RoleHolder,
  signal?: AbortSignal,
): Promise<Role[]> =>
  narrowTo<{ roles: Role[] }>()(
    await apiRequest("get", ROLES, { query: holder, signal }),
  ).roles;

export const fetchRole = async (
  roleId: number,
  signal?: AbortSignal,
): Promise<Role> =>
  narrowTo<Role>()(
    await apiRequest("get", ROLE, { path: { role_id: roleId }, signal }),
  );

export const createRole = async (data: {
  name: string;
  description: string | null;
  workspace?: string;
}): Promise<Role> =>
  narrowTo<Role>()(await apiRequest("post", ROLES, { body: data }));

export const updateRole = async (
  roleId: number,
  data: { name: string; description: string | null },
): Promise<Role> =>
  narrowTo<Role>()(
    await apiRequest("patch", ROLE, { path: { role_id: roleId }, body: data }),
  );

/** Delete a role with its grants, taking it from everyone. */
export const deleteRole = (roleId: number) =>
  apiRequest("delete", ROLE, { path: { role_id: roleId } });

export const createRoleGrant = (roleId: number, grant: RoleGrantInput) =>
  apiRequest("post", GRANTS, { path: { role_id: roleId }, body: grant });

/** Change a grant. Fields left out keep their stored value. */
export const updateRoleGrant = (
  roleId: number,
  grantId: number,
  grant: Partial<RoleGrantInput>,
) =>
  apiRequest("patch", GRANT, {
    path: { role_id: roleId, grant_id: grantId },
    body: grant,
  });

export const deleteRoleGrant = (roleId: number, grantId: number) =>
  apiRequest("delete", GRANT, {
    path: { role_id: roleId, grant_id: grantId },
  });

export const giveRole = (roleId: number, holder: RoleHolder) =>
  apiRequest("post", HOLDERS, { path: { role_id: roleId }, body: holder });

export const takeRole = (roleId: number, holder: RoleHolder) =>
  apiRequest("delete", HOLDERS, { path: { role_id: roleId }, query: holder });
