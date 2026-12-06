import {
  supportsRegexPermissions,
  type PermissionType,
} from "../../../shared/types/entity";
import {
  GRANT_ROUTES,
  PATTERN_ROUTES,
  type EntityKind,
  type GrantBody,
  type PatternBody,
} from "./permission-requests";

interface TargetBase {
  entityKind: EntityKind;
  entityName: string;
  type: PermissionType;
}

/** A grant on one resource: create it (`post`), change it (`patch`) or remove it (`delete`). */
export interface GrantTarget extends TargetBase {
  isPattern?: false;
  identifier: string;
}

/** A regex rule: `identifier` is the rule's id, and is absent only when creating one. */
export interface PatternTarget extends TargetBase {
  isPattern: true;
  identifier?: string;
}

/**
 * Create, change or remove a grant or a regex rule.
 *
 * The route depends on the permission type, so it is picked at run time from the typed route
 * tables in `permission-requests.ts`, where every route is one `apiRequest` call checked against
 * the contract (path, parameters and body). The overloads tie the body to what that route takes:
 * `{ permission }` for a grant, `{ regex, priority, permission }` for a rule.
 */
export function requestPermission(
  target: GrantTarget,
  method: "post" | "patch",
  body: GrantBody,
): Promise<unknown>;
export function requestPermission(
  target: GrantTarget,
  method: "delete",
): Promise<unknown>;
export function requestPermission(
  target: PatternTarget,
  method: "post" | "patch",
  body: PatternBody,
): Promise<unknown>;
export function requestPermission(
  target: PatternTarget,
  method: "delete",
): Promise<unknown>;
export async function requestPermission(
  target: GrantTarget | PatternTarget,
  method: "post" | "patch" | "delete",
  body?: GrantBody | PatternBody,
): Promise<unknown> {
  const { entityKind, entityName, type } = target;
  if (target.identifier === "") {
    throw new Error("A permission target's identifier must not be empty");
  }
  if (target.isPattern) {
    // MCP servers and skills have user and group grants only; there is no pattern API.
    if (type === "mcp-servers" || type === "skills") {
      throw new Error(
        `Pattern permissions are not supported for ${type === "skills" ? "skills" : "MCP servers"}`,
      );
    }
    const routes = supportsRegexPermissions(type)
      ? PATTERN_ROUTES[type]?.[entityKind]
      : undefined;
    if (!routes) throw new Error("Unknown permission type");
    if (method === "post") {
      return routes.create(entityName, body as PatternBody);
    }
    const identifier = target.identifier;
    if (identifier === undefined) {
      throw new Error("A regex rule id is required to change or remove it");
    }
    return method === "patch"
      ? routes.update(entityName, identifier, body as PatternBody)
      : routes.remove(entityName, identifier);
  }
  const routes = GRANT_ROUTES[type]?.[entityKind];
  if (!routes) throw new Error("Unknown permission type");
  if (method === "post") {
    return routes.create(entityName, target.identifier, body as GrantBody);
  }
  return method === "patch"
    ? routes.update(entityName, target.identifier, body as GrantBody)
    : routes.remove(entityName, target.identifier);
}

/** How a pattern's workspace reads in a list: "*" (or an older server's none) is every workspace. */
export function patternWorkspaceLabel(
  workspace: string | null | undefined,
): string {
  return !workspace || workspace === "*" ? "All workspaces" : workspace;
}
