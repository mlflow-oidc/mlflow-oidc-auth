import { Link } from "react-router";
import PageStatus from "../../../shared/components/page/page-status";
import { useRoles } from "../../../core/hooks/use-roles";
import type {
  PermissionLevel,
  RegexPermissionType,
} from "../../../shared/types/entity";
import { tracesText } from "../../../shared/utils/trace-limit";
import { ROLE_TYPES, roleScope } from "../role-utils";

interface RolePatternsProps {
  type: RegexPermissionType;
  entityKind: "user" | "group";
  entityName: string;
  /** Only patterns containing this are listed. */
  searchTerm?: string;
}

/**
 * The patterns a user or group holds through roles, below their own. Read-only: each is changed on
 * its role. Takes no space when there are none.
 */
export const RolePatterns = ({
  type,
  entityKind,
  entityName,
  searchTerm = "",
}: RolePatternsProps) => {
  const isUser = entityKind === "user";
  const { roles, error, refresh } = useRoles(
    isUser ? entityName : undefined,
    isUser ? undefined : entityName,
  );
  if (error)
    return <PageStatus isLoading={false} error={error} onRetry={refresh} />;
  if (!roles) return null;

  const rows = roles.flatMap((role) =>
    role.grants
      .filter(
        ({ resource_type, regex }) =>
          ROLE_TYPES[resource_type]?.tab === type &&
          regex.toLowerCase().includes(searchTerm.toLowerCase()),
      )
      .map((grant) => ({ role, grant })),
  );
  if (rows.length === 0) return null;

  const headers = [
    "Pattern",
    "Role",
    "Scope",
    "Permission",
    ...(type === "experiments" ? ["Traces"] : []),
    "Priority",
  ];
  return (
    <section aria-labelledby="role-patterns-title" className="mt-6">
      <h3 id="role-patterns-title" className="mb-2 font-semibold">
        From roles
      </h3>
      <table className="w-full text-left text-sm">
        <thead>
          <tr className="border-b border-ui-border dark:border-ui-border-dark">
            {headers.map((header) => (
              <th key={header} scope="col" className="px-3 py-2 font-medium">
                {header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(({ role, grant }) => (
            <tr
              key={grant.id}
              className="border-b border-ui-border dark:border-ui-border-dark"
            >
              <td className="px-3 py-2 break-all">{grant.regex}</td>
              <td className="px-3 py-2 break-all">
                <Link
                  to={`/roles/${role.id}`}
                  className="underline text-btn-primary dark:text-btn-primary-dark"
                >
                  {role.name}
                </Link>
              </td>
              <td className="px-3 py-2">{roleScope(role)}</td>
              <td className="px-3 py-2">{grant.permission}</td>
              {type === "experiments" && (
                <td className="px-3 py-2">
                  {tracesText({
                    permission: grant.permission as PermissionLevel,
                    traces_permission: grant.traces_permission,
                  })}
                </td>
              )}
              <td className="px-3 py-2">{grant.priority}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
};
