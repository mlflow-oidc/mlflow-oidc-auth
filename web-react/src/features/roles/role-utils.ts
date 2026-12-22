import type {
  PermissionType,
  RegexPermissionType,
  Role,
  RoleResourceType,
} from "../../shared/types/entity";

interface RoleType {
  label: string;
  /** Whose permission levels it takes. */
  levels: PermissionType;
  /** The tab of a user or group that lists its patterns; scorers have none. */
  tab: RegexPermissionType | null;
}

/** What a role can grant, in the order it is offered. */
export const ROLE_TYPES: Record<RoleResourceType, RoleType> = {
  experiment: {
    label: "Experiments",
    levels: "experiments",
    tab: "experiments",
  },
  registered_model: { label: "Models", levels: "models", tab: "models" },
  prompt: { label: "Prompts", levels: "prompts", tab: "prompts" },
  scorer: { label: "Scorers", levels: "experiments", tab: null },
  gateway_endpoint: {
    label: "AI endpoints",
    levels: "ai-endpoints",
    tab: "ai-endpoints",
  },
  gateway_secret: {
    label: "AI secrets",
    levels: "ai-secrets",
    tab: "ai-secrets",
  },
  gateway_model_definition: {
    label: "AI models",
    levels: "ai-models",
    tab: "ai-models",
  },
};

/** The label of a type; one a newer server added is shown as the server names it. */
export const roleTypeLabel = (type: RoleResourceType): string =>
  (ROLE_TYPES[type] as RoleType | undefined)?.label ?? type;

export const roleScope = ({ workspace }: Pick<Role, "workspace">): string =>
  workspace === "*" ? "Every workspace" : workspace;

const count = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

/** Who holds a role, e.g. "2 groups, 1 user", or null when nobody does. */
export function holdersText(
  { users, groups }: Pick<Role, "users" | "groups">,
  separator = ", ",
): string | null {
  const parts = [
    ...(groups.length > 0 ? [count(groups.length, "group")] : []),
    ...(users.length > 0 ? [count(users.length, "user")] : []),
  ];
  return parts.length > 0 ? parts.join(separator) : null;
}

/** Whether losing the role could give someone access: it denies something, or limits traces. */
export const deniesAccess = ({ grants }: Pick<Role, "grants">): boolean =>
  grants.some(
    ({ permission, traces_permission }) =>
      permission === "NO_PERMISSIONS" || traces_permission !== "INHERIT",
  );
