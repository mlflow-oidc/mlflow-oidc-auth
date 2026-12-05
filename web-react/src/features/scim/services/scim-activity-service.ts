import { narrowTo } from "../../../shared/types/contract";
import { apiRequest } from "../../../core/services/typed-http";
import type {
  ScimActivityPage,
  ScimActivityQuery,
  ScimProvisioningStatus,
} from "../../../shared/types/scim";

export const fetchScimStatus = (
  signal?: AbortSignal,
): Promise<ScimProvisioningStatus> =>
  apiRequest("get", "/api/2.0/mlflow/scim/status", { signal });

export const fetchScimActivity = async (
  query: ScimActivityQuery = {},
  signal?: AbortSignal,
): Promise<ScimActivityPage> =>
  // The contract types the record's `outcome` as a plain string; the server only records the
  // values `ScimActivityOutcome` names.
  narrowTo<ScimActivityPage>()(
    await apiRequest("get", "/api/2.0/mlflow/scim/activity", {
      signal,
      query: {
        limit: query.limit,
        before: query.before,
        outcome: query.outcome,
        token_id: query.token_id,
      },
    }),
  );
