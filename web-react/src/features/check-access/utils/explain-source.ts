import type { EffectivePermission } from "../services/effective-permission-service";

type Decided = Pick<EffectivePermission, "source" | "groups" | "pattern">;

const list = (names: string[]): string => names.join(", ");

/** One sentence for what decided a permission, or null when the server does not say. */
export function explainSource(
  { source, groups, pattern }: Decided,
  workspace?: string | null,
): string | null {
  const held = groups ?? [];
  switch (source) {
    case "admin":
      return "Administrators can do everything.";
    case "user":
      return "A permission given to the user directly.";
    case "group":
      return `A group permission, held through ${list(held)}.`;
    case "regex":
      return pattern
        ? `The pattern ${pattern} on the user.`
        : "A pattern on the user.";
    case "group-regex":
      return pattern
        ? `The pattern ${pattern} on the group ${list(held)}.`
        : `A pattern on the group ${list(held)}.`;
    case "workspace":
      return `The permission on the workspace ${workspace ?? ""}, because no other permission covers this resource.`;
    case "default":
      return "The server's default permission, because no other permission covers this resource.";
    case "deactivated":
      return "This account is deactivated.";
    default:
      return null;
  }
}
