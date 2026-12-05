import {
  apiRequest,
  type ApiResponse,
} from "../../../core/services/typed-http";

/** A way a service account can sign in: "internal" or an OIDC provider. */
export type ServiceAccountSource = ApiResponse<
  "/api/2.0/mlflow/users/service-account-sources",
  "get"
>[number];

export const INTERNAL_SOURCE = "internal";

export const fetchServiceAccountSources = (
  signal?: AbortSignal,
): Promise<ServiceAccountSource[]> =>
  apiRequest("get", "/api/2.0/mlflow/users/service-account-sources", {
    signal,
  });

export const setServiceAccountSource = (
  username: string,
  source: string,
  subject?: string,
) =>
  apiRequest("put", "/api/2.0/mlflow/users/{username}/service-account-source", {
    path: { username },
    body: subject ? { source, subject } : { source },
  });

/** How a source reads in a list: the provider's name, or what internal means. */
export function sourceLabel(
  source: string | null | undefined,
  sources: ServiceAccountSource[],
): string {
  if (!source || source === INTERNAL_SOURCE) return "Internal (tokens)";
  return sources.find((s) => s.id === source)?.display_name ?? source;
}
