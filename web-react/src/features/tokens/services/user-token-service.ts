import { apiRequest } from "../../../core/services/typed-http";
import {
  fetchListPage,
  type ListQuery,
  type PagedResult,
} from "../../../core/services/paged-list";
import type {
  CreateUserTokenRequest,
  UserToken,
  UserTokenWithSecret,
} from "../../../shared/types/user";

/**
 * Whose tokens a call addresses. `undefined` is the signed-in user (the `/users/current/tokens`
 * endpoints); a username is another account, through the admin-only `/users/{username}/tokens`
 * endpoints.
 */
export type TokenOwner = string | undefined;

/**
 * One page of an account's API tokens, expired ones included; searched on the token name.
 *
 * @param owner - The account, or `undefined` for the signed-in user.
 * @param query - Page window and search term; no `limit` returns every token.
 * @param signal - Optional abort signal.
 * @returns The page's tokens and the number of matching tokens. Never contains a secret.
 */
export async function listUserTokensPage(
  owner: TokenOwner,
  query: ListQuery,
  signal?: AbortSignal,
): Promise<PagedResult<UserToken>> {
  const options = {
    extract: (body: { tokens?: UserToken[] } | undefined) => body?.tokens ?? [],
    displayKey: (token: UserToken) => token.name,
  };
  return owner === undefined
    ? fetchListPage(
        "/api/2.0/mlflow/users/current/tokens",
        query,
        options,
        signal,
      )
    : fetchListPage(
        "/api/2.0/mlflow/users/{username}/tokens",
        query,
        { ...options, path: { username: owner } },
        signal,
      );
}

/**
 * Issue a new named token.
 *
 * @param owner - The account, or `undefined` for the signed-in user.
 * @param data - Name and ISO 8601 expiration.
 * @returns The token record plus its plaintext, which the server never returns again.
 */
export async function createUserToken(
  owner: TokenOwner,
  data: CreateUserTokenRequest,
): Promise<UserTokenWithSecret> {
  return owner === undefined
    ? apiRequest("post", "/api/2.0/mlflow/users/current/tokens", { body: data })
    : apiRequest("post", "/api/2.0/mlflow/users/{username}/tokens", {
        path: { username: owner },
        body: data,
      });
}

/**
 * Delete one token; it stops authenticating immediately.
 *
 * @param owner - The account, or `undefined` for the signed-in user.
 * @param tokenId - The token's id.
 */
export async function deleteUserToken(
  owner: TokenOwner,
  tokenId: number,
): Promise<{ deleted: number }> {
  return owner === undefined
    ? apiRequest("delete", "/api/2.0/mlflow/users/current/tokens/{token_id}", {
        path: { token_id: tokenId },
      })
    : apiRequest(
        "delete",
        "/api/2.0/mlflow/users/{username}/tokens/{token_id}",
        {
          path: { username: owner, token_id: tokenId },
        },
      );
}

/**
 * Admin only: revoke every token of an account.
 *
 * @param username - The account.
 * @returns How many tokens were revoked.
 */
export async function revokeAllUserTokens(
  username: string,
): Promise<{ revoked: number }> {
  return apiRequest("delete", "/api/2.0/mlflow/users/{username}/tokens", {
    path: { username },
  });
}
