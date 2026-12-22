import { apiRequest } from "../../../core/services/typed-http";
import type { components } from "../../../core/types/generated/openapi";

export type EffectivePermission = components["schemas"]["EffectivePermission"];
export type ResourceType = EffectivePermission["resource_type"];

/** What the page asks. No `username` means the signed-in user. */
export interface AccessQuestion {
  username?: string;
  type: ResourceType;
  resource: string;
  scorer?: string;
}

export const fetchEffectivePermission = (
  { username, type, resource, scorer }: AccessQuestion,
  signal?: AbortSignal,
): Promise<EffectivePermission> =>
  apiRequest("get", "/api/2.0/mlflow/permissions/effective", {
    query: {
      resource_type: type,
      resource_id: resource,
      ...(scorer ? { scorer_name: scorer } : {}),
      ...(username ? { username } : {}),
    },
    signal,
  });
