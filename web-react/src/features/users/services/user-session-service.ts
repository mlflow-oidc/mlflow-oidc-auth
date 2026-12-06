import {
  apiRequest,
  type ApiResponse,
} from "../../../core/services/typed-http";
import type { UserSession } from "../../../shared/types/user";

export type RevokeSessionsResult = ApiResponse<
  "/api/2.0/mlflow/users/{username}/sessions",
  "delete"
>;

export const listUserSessions = async (
  username: string,
  signal?: AbortSignal,
): Promise<UserSession[]> => {
  const body = await apiRequest(
    "get",
    "/api/2.0/mlflow/users/{username}/sessions",
    { path: { username }, signal },
  );
  return body.sessions;
};

export const revokeUserSession = async (
  username: string,
  sessionPk: number,
): Promise<RevokeSessionsResult> =>
  apiRequest(
    "delete",
    "/api/2.0/mlflow/users/{username}/sessions/{session_pk}",
    { path: { username, session_pk: sessionPk } },
  );

export const revokeAllUserSessions = async (
  username: string,
): Promise<RevokeSessionsResult> =>
  apiRequest("delete", "/api/2.0/mlflow/users/{username}/sessions", {
    path: { username },
  });
