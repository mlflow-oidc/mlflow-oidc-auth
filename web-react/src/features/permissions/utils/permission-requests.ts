/**
 * Every grant mutation the permission pages make, as one typed `apiRequest` call per route.
 *
 * The route depends on the permission type and on whether the grant is a user's or a group's, which
 * is only known at run time. Rather than pick a path from a table and cast the call, each entry
 * below names its contract path and passes its body to `apiRequest`, so a route or a body field
 * (e.g. a pattern's `priority`) that the server renames or retypes fails `tsc` here.
 *

 * A route cannot be built by one generic helper: `apiRequest` types its options per literal path,
 * and a call through a generic path parameter is not assignable. One explicit call per route is
 * what keeps each checked.
 */
import { apiRequest } from "../../../core/services/typed-http";
import type {
  PermissionLevel,
  PermissionType,
  RegexPermissionType,
  TracesPermission,
} from "../../../shared/types/entity";

export type EntityKind = "user" | "group";

/** The body of a grant on a resource. */
export interface GrantBody {
  permission: PermissionLevel;
  /** Experiments only. Left out, a grant keeps the trace limit it has. */
  traces_permission?: TracesPermission;
}

/** The body of a regex (pattern) permission, to create one or to change one. */
export interface PatternBody {
  regex: string;
  priority: number;
  permission: PermissionLevel;
  /** Experiments only. Left out, a pattern keeps the trace limit it has. */
  traces_permission?: TracesPermission;
}

/**
 * A regex rule's id for the routes whose contract types `id` as an integer. (The user routes of
 * experiment, model and prompt rules type it as a string, and take it as is.)
 *
 * @throws Error when the id is not an integer, rather than sending `NaN` to the server.
 */
export function toRuleId(id: string): number {
  if (!/^\d+$/.test(id)) throw new Error(`Invalid regex rule id "${id}"`);
  return Number(id);
}

interface GrantRoutes {
  create: (
    entity: string,
    resource: string,
    body: GrantBody,
  ) => Promise<unknown>;
  update: (
    entity: string,
    resource: string,
    body: GrantBody,
  ) => Promise<unknown>;
  remove: (entity: string, resource: string) => Promise<unknown>;
}

interface PatternRoutes {
  create: (entity: string, body: PatternBody) => Promise<unknown>;
  update: (entity: string, id: string, body: PatternBody) => Promise<unknown>;
  remove: (entity: string, id: string) => Promise<unknown>;
}

export const GRANT_ROUTES: Record<
  PermissionType,
  Record<EntityKind, GrantRoutes>
> = {
  experiments: {
    user: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/experiments/{experiment_id}",
          {
            path: { username: entity, experiment_id: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/experiments/{experiment_id}",
          {
            path: { username: entity, experiment_id: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/experiments/{experiment_id}",
          {
            path: { username: entity, experiment_id: resource },
          },
        ),
    },
    group: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/experiments/{experiment_id}",
          {
            path: { group_name: entity, experiment_id: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/experiments/{experiment_id}",
          {
            path: { group_name: entity, experiment_id: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/experiments/{experiment_id}",
          {
            path: { group_name: entity, experiment_id: resource },
          },
        ),
    },
  },
  models: {
    user: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/registered-models/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/registered-models/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/registered-models/{name}",
          {
            path: { username: entity, name: resource },
          },
        ),
    },
    group: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models/{name}",
          {
            path: { group_name: entity, name: resource },
          },
        ),
    },
  },
  prompts: {
    user: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/prompts/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/prompts/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/prompts/{name}",
          {
            path: { username: entity, name: resource },
          },
        ),
    },
    group: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/prompts/{prompt_name}",
          {
            path: { group_name: entity, prompt_name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/prompts/{prompt_name}",
          {
            path: { group_name: entity, prompt_name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/prompts/{prompt_name}",
          {
            path: { group_name: entity, prompt_name: resource },
          },
        ),
    },
  },
  "ai-endpoints": {
    user: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints/{name}",
          {
            path: { username: entity, name: resource },
          },
        ),
    },
    group: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints/{name}",
          {
            path: { group_name: entity, name: resource },
          },
        ),
    },
  },
  "ai-secrets": {
    user: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets/{name}",
          {
            path: { username: entity, name: resource },
          },
        ),
    },
    group: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets/{name}",
          {
            path: { group_name: entity, name: resource },
          },
        ),
    },
  },
  "ai-models": {
    user: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions/{name}",
          {
            path: { username: entity, name: resource },
          },
        ),
    },
    group: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions/{name}",
          {
            path: { group_name: entity, name: resource },
          },
        ),
    },
  },
  "mcp-servers": {
    user: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/mcp-servers/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/mcp-servers/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/mcp-servers/{name}",
          {
            path: { username: entity, name: resource },
          },
        ),
    },
    group: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/mcp-servers/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/mcp-servers/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/mcp-servers/{name}",
          {
            path: { group_name: entity, name: resource },
          },
        ),
    },
  },
  skills: {
    user: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/skills/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/skills/{name}",
          {
            path: { username: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/skills/{name}",
          {
            path: { username: entity, name: resource },
          },
        ),
    },
    group: {
      create: (entity, resource, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/skills/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      update: (entity, resource, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/skills/{name}",
          {
            path: { group_name: entity, name: resource },
            body,
          },
        ),
      remove: (entity, resource) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/skills/{name}",
          {
            path: { group_name: entity, name: resource },
          },
        ),
    },
  },
};

/** MCP servers and skills have no pattern API. */
export const PATTERN_ROUTES: Record<
  RegexPermissionType,
  Record<EntityKind, PatternRoutes>
> = {
  experiments: {
    user: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/experiment-patterns",
          {
            path: { username: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/experiment-patterns/{id}",
          {
            path: { username: entity, id },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/experiment-patterns/{id}",
          {
            path: { username: entity, id },
          },
        ),
    },
    group: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/experiment-patterns",
          {
            path: { group_name: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/experiment-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/experiment-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
          },
        ),
    },
  },
  models: {
    user: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/registered-models-patterns",
          {
            path: { username: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/registered-models-patterns/{id}",
          {
            path: { username: entity, id },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/registered-models-patterns/{id}",
          {
            path: { username: entity, id },
          },
        ),
    },
    group: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models-patterns",
          {
            path: { group_name: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/registered-models-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
          },
        ),
    },
  },
  prompts: {
    user: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/prompts-patterns",
          {
            path: { username: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/prompts-patterns/{id}",
          {
            path: { username: entity, id },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/prompts-patterns/{id}",
          {
            path: { username: entity, id },
          },
        ),
    },
    group: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/prompts-patterns",
          {
            path: { group_name: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/prompts-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/prompts-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
          },
        ),
    },
  },
  "ai-endpoints": {
    user: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints-patterns",
          {
            path: { username: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints-patterns/{id}",
          {
            path: { username: entity, id: toRuleId(id) },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/endpoints-patterns/{id}",
          {
            path: { username: entity, id: toRuleId(id) },
          },
        ),
    },
    group: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints-patterns",
          {
            path: { group_name: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/endpoints-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
          },
        ),
    },
  },
  "ai-secrets": {
    user: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets-patterns",
          {
            path: { username: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets-patterns/{id}",
          {
            path: { username: entity, id: toRuleId(id) },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/secrets-patterns/{id}",
          {
            path: { username: entity, id: toRuleId(id) },
          },
        ),
    },
    group: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets-patterns",
          {
            path: { group_name: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/secrets-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
          },
        ),
    },
  },
  "ai-models": {
    user: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions-patterns",
          {
            path: { username: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions-patterns/{id}",
          {
            path: { username: entity, id: toRuleId(id) },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/users/{username}/gateways/model-definitions-patterns/{id}",
          {
            path: { username: entity, id: toRuleId(id) },
          },
        ),
    },
    group: {
      create: (entity, body) =>
        apiRequest(
          "post",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions-patterns",
          {
            path: { group_name: entity },
            body,
          },
        ),
      update: (entity, id, body) =>
        apiRequest(
          "patch",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
            body,
          },
        ),
      remove: (entity, id) =>
        apiRequest(
          "delete",
          "/api/2.0/mlflow/permissions/groups/{group_name}/gateways/model-definitions-patterns/{id}",
          {
            path: { group_name: entity, id: toRuleId(id) },
          },
        ),
    },
  },
};
