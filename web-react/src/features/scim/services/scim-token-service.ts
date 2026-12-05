import { apiRequest } from "../../../core/services/typed-http";
import { createListFetcher } from "../../../core/services/paged-list";
import type {
  ScimToken,
  ScimTokenWithSecret,
  CreateScimTokenRequest,
} from "../../../shared/types/scim";

/** Paginated SCIM tokens; searched on the token name. */
export const fetchScimTokensPage = createListFetcher(
  "/api/2.0/mlflow/scim/tokens",
  {
    extract: (body) => body ?? [],
    displayKey: (token) => token.name,
  },
);

export const createScimToken = async (
  data: CreateScimTokenRequest,
): Promise<ScimTokenWithSecret> =>
  apiRequest("post", "/api/2.0/mlflow/scim/tokens", { body: data });

export const rotateScimToken = async (
  tokenId: number,
): Promise<ScimTokenWithSecret> =>
  apiRequest("post", "/api/2.0/mlflow/scim/tokens/{token_id}/rotate", {
    path: { token_id: tokenId },
  });

export const revokeScimToken = async (tokenId: number): Promise<ScimToken> =>
  apiRequest("delete", "/api/2.0/mlflow/scim/tokens/{token_id}", {
    path: { token_id: tokenId },
  });
