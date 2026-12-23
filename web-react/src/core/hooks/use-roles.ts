import { useCallback } from "react";
import type { Role } from "../../shared/types/entity";
import { fetchRole, fetchRoles } from "../services/role-service";
import { useApi } from "./use-api";

/** Every role, or those given to one user or one group directly (admin only). */
export function useRoles(username?: string, groupName?: string) {
  const fetcher = useCallback(
    (signal?: AbortSignal) =>
      fetchRoles(
        username !== undefined
          ? { username }
          : groupName !== undefined
            ? { group_name: groupName }
            : undefined,
        signal,
      ),
    [username, groupName],
  );
  const { data, isLoading, error, refetch, isStale } = useApi<Role[]>(fetcher);
  return {
    roles: isStale ? null : data,
    isLoading: isLoading || isStale,
    error,
    refresh: refetch,
  };
}

/** One role with its grants and holders (admin only). */
export function useRole(roleId: number) {
  const fetcher = useCallback(
    (signal?: AbortSignal) => fetchRole(roleId, signal),
    [roleId],
  );
  const { data, isLoading, error, refetch, isStale } = useApi<Role>(fetcher);
  return {
    role: isStale ? null : data,
    isLoading: isLoading || isStale,
    error,
    refresh: refetch,
  };
}
