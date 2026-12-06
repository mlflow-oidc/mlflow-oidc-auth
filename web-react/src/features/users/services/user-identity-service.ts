import {
  apiRequest,
  type ApiResponse,
} from "../../../core/services/typed-http";

/** A `(provider, subject)` identity bound to a user. */
export type UserIdentity = ApiResponse<
  "/api/2.0/mlflow/users/{username}/identities",
  "get"
>[number];

export const listUserIdentities = async (
  username: string,
  signal?: AbortSignal,
): Promise<UserIdentity[]> =>
  apiRequest("get", "/api/2.0/mlflow/users/{username}/identities", {
    path: { username },
    signal,
  });

/** Unbind one identity. The subject goes in the query string: it may contain "/". */
export const unbindUserIdentity = async (
  username: string,
  identity: UserIdentity,
) =>
  apiRequest("delete", "/api/2.0/mlflow/users/{username}/identities", {
    path: { username },
    query: { provider_id: identity.provider_id, subject: identity.subject },
  });
