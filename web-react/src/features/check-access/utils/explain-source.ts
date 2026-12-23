import type { EffectivePermission } from "../services/effective-permission-service";

type Decided = Pick<
  EffectivePermission,
  "source" | "groups" | "pattern" | "role"
>;

const list = (names: string[]): string => names.join(", ");

/** One sentence for what decided a permission, or null when the server does not say. */
export function explainSource(
  { source, groups, pattern, role }: Decided,
  workspace?: string | null,
): string | null {
  const held = groups ?? [];
  if (role) {
    const via = held.length > 0 ? `the group ${list(held)}` : "the user";
    return `The role ${role}, given to ${via}${pattern ? `, with the pattern ${pattern}` : ""}.`;
  }
  switch (source) {
    case "admin":
      return "Administrators can do everything.";
    case "user":
      return "A permission given to the user directly.";
    case "group":
      return held.length > 0
        ? `A group permission, held through ${list(held)}.`
        : "A group permission.";
    case "regex":
      return pattern
        ? `The pattern ${pattern} on the user.`
        : "A pattern on the user.";
    case "group-regex":
      return (
        (pattern ? `The pattern ${pattern}` : "A pattern") +
        (held.length > 0
          ? ` on the group ${list(held)}.`
          : " on one of the user's groups.")
      );
    case "workspace":
      return `The permission on ${workspace ? `the workspace ${workspace}` : "its workspace"}, because no other permission covers this resource.`;
    case "default":
      return "The server's default permission, because no other permission covers this resource.";
    case "deactivated":
      return "This account is deactivated.";
    default:
      return null;
  }
}
