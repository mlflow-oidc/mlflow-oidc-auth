import type { components } from "../../core/types/generated/openapi";
import type { Narrow } from "./contract";

type Schemas = components["schemas"];

export type ScimToken = Schemas["ScimTokenRecord"];

export type ScimTokenWithSecret = Schemas["ScimTokenCreatedResponse"] &
  /** Present on a rotate response: the id of the token this one replaces. */
  Partial<Pick<Schemas["ScimTokenRotatedResponse"], "replaces">>;

export type CreateScimTokenRequest = Schemas["CreateScimTokenRequest"];

/** How a recorded SCIM request ended. `auth_failed` rows carry no token. */
export type ScimActivityOutcome =
  | "ok"
  | "client_error"
  | "server_error"
  | "auth_failed";

/**
 * One `/scim/v2` request from the activity log (`GET /api/2.0/mlflow/scim/activity`).
 * `path` is a route template, e.g. `/Users/{user_id}`, never the concrete path; `error` is a
 * short SCIM error (`scimType: detail`), never a request body.
 */
export type ScimActivityEntry = Narrow<
  Schemas["ScimActivityRecord"],
  { outcome: ScimActivityOutcome }
>;

export type ScimActivityPage = Narrow<
  Schemas["ScimActivityPage"],
  { activity: ScimActivityEntry[] }
>;

export type ScimActivityQuery = {
  limit?: number;
  before?: number;
  outcome?: ScimActivityOutcome;
  token_id?: number;
};

export type ScimTokenStatus = Schemas["ScimTokenStatus"];

/** `GET /api/2.0/mlflow/scim/status`. */
export type ScimProvisioningStatus = Schemas["ScimProvisioningStatus"];
