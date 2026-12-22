import type {
  AnyPermissionItem,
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

/** The trace fields of a row; a row of anything but an experiment has none of them. */
type TraceFields = Pick<AnyPermissionItem, "permission"> & {
  /** On a grant's row the stored limit; on a row of a user's experiments the level that results. */
  traces_permission?: string;
  /** Only on a row of a user's experiments: the limit stored in the user's own grant, if any. */
  traces_limit?: string | null;
};

const isEffective = (item: TraceFields) => item.traces_limit !== undefined;

/** A value that is not a limit gives no traces on the server, so it reads as "No access" here. */
const toLimit = (value: string): TracesPermission =>
  isTracesPermission(value) ? value : "NO_PERMISSIONS";

/** The limit a resulting level amounts to. Traces have nothing to "use", so `USE` only reads them. */
export const limitBehind = (
  permission: string,
  traces: string,
  stored?: string | null,
): TracesPermission => {
  if (traces === permission && traces !== stored) return "INHERIT";
  return toLimit(traces === "USE" ? "READ" : traces);
};

/**
 * The trace limit an edit form starts from, or undefined where there is none to set. It is the
 * stored one. Where a user has no grant of their own, it is the limit behind what they have now.
 */
export function traceLimitOf(item: TraceFields): TracesPermission | undefined {
  const traces = item.traces_permission;
  if (traces === undefined) return undefined;
  if (item.traces_limit) return toLimit(item.traces_limit);
  return isEffective(item)
    ? limitBehind(item.permission, traces)
    : toLimit(traces);
}

/** The text of a "Traces" cell: what the grant, or the user, has on the traces. */
export function tracesText(item: TraceFields): string {
  const traces = item.traces_permission;
  if (item.permission === "NO_PERMISSIONS") return TRACES_LABELS.NO_PERMISSIONS;
  if (traces === undefined) return TRACES_LABELS.INHERIT;
  if (isEffective(item))
    return TRACES_LABELS[
      limitBehind(item.permission, traces, item.traces_limit)
    ];
  // A single MANAGE grant is never limited, whatever limit it still stores.
  return TRACES_LABELS[
    item.permission === "MANAGE" ? "INHERIT" : toLimit(traces)
  ];
}

/**
 * The trace limit to send with a permission, or undefined to send none, which leaves the stored
 * limit of an existing grant as it is. Sent only where the form offers a choice.
 *
 * @param initial - For an existing grant, the limit the form started from: a limit nobody changed
 * is not sent, so saving another field can never lift one that was set in the meantime.
 */
export function traceLimitToSave(
  type: PermissionType,
  permission: PermissionLevel,
  limit: TracesPermission | undefined,
  initial?: TracesPermission,
): TracesPermission | undefined {
  if (
    type !== "experiments" ||
    permission === "NO_PERMISSIONS" ||
    permission === "MANAGE" ||
    limit === initial
  )
    return undefined;
  return limit;
}
