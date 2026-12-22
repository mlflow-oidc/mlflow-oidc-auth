import type {
  AnyPermissionItem,
  GrantedPermission,
  PermissionLevel,
  PermissionType,
  TracesPermission,
} from "../types/entity";

/** How each trace limit is shown. A record, so the compiler insists every value has a text. */
export const TRACES_LABELS: Record<TracesPermission, string> = {
  INHERIT: "Follows experiment",
  READ: "Read only",
  NO_PERMISSIONS: "No access",
};

const isTracesPermission = (value: string): value is TracesPermission =>
  Object.prototype.hasOwnProperty.call(TRACES_LABELS, value);

/**
 * The trace limit of an experiment's row, or undefined for a row that has none (another resource).
 *
 * A grant's row carries its stored limit. A row of a user's experiments carries what the user may
 * do with the traces after any limit, which equals the permission when there is none. A value that
 * is neither gives no traces on the server, so it reads as "No access" here.
 */
export function traceLimitOf(
  item: Pick<AnyPermissionItem, "permission"> & { traces_permission?: string },
  isEffective = false,
): TracesPermission | undefined {
  const traces = item.traces_permission;
  if (traces === undefined) return undefined;
  if (isEffective && traces === (item.permission as string)) return "INHERIT";
  return isTracesPermission(traces) ? traces : "NO_PERMISSIONS";
}

/** The text of a "Traces" cell. */
export function tracesText(
  permission: GrantedPermission,
  limit: TracesPermission | undefined,
): string {
  if (permission === "NO_PERMISSIONS") return TRACES_LABELS.NO_PERMISSIONS;
  if (permission === "MANAGE" || limit === undefined)
    return TRACES_LABELS.INHERIT;
  return TRACES_LABELS[limit];
}

/**
 * The trace limit to save with a permission: what the form shows, or undefined where it shows
 * none (another resource, or no access to the experiment at all), which leaves it unchanged.
 */
export function traceLimitToSave(
  type: PermissionType,
  permission: PermissionLevel,
  limit: TracesPermission | undefined,
): TracesPermission | undefined {
  if (type !== "experiments" || permission === "NO_PERMISSIONS")
    return undefined;
  return permission === "MANAGE" && limit !== undefined ? "INHERIT" : limit;
}
