import { fetchAllUsers } from "../services/user-service";
import { useApi } from "./use-api";
import type { UserName } from "../../shared/types/user";

export function useAllUsers() {
  const {
    data: allUsers,
    isLoading,
    error,
    refetch: refresh,
  } = useApi<UserName[]>(fetchAllUsers);

  return { allUsers, isLoading, error, refresh };
}
