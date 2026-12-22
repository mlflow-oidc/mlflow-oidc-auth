import { useMemo, useState } from "react";
import { faPlus, faTrash } from "@fortawesome/free-solid-svg-icons";
import { Button } from "../../../shared/components/button";
import { EntityListTable } from "../../../shared/components/entity-list-table";
import { EntityNameLink } from "../../../shared/components/entity-name-link";
import { IconButton } from "../../../shared/components/icon-button";
import PageStatus from "../../../shared/components/page/page-status";
import { useToast } from "../../../shared/components/toast/use-toast";
import { useRoles } from "../../../core/hooks/use-roles";
import { extractErrorMessage } from "../../../core/services/http";
import {
  fetchRoles,
  giveRole,
  takeRole,
} from "../../../core/services/role-service";
import type { Role, RoleHolder } from "../../../shared/types/entity";
import type { ColumnConfig } from "../../../shared/types/table";
import { roleScope } from "../role-utils";
import { GiveRoleModal } from "./give-role-modal";

const roleOptions = async (signal?: AbortSignal) =>
  (await fetchRoles(undefined, signal)).map((role) => ({
    label: `${role.name} (${roleScope(role)})`,
    value: String(role.id),
  }));

interface HeldRolesProps {
  entityKind: "user" | "group";
  entityName: string;
}

/** The roles one user or group was given, with adding and removing. Administrators only. */
export const HeldRoles = ({ entityKind, entityName }: HeldRolesProps) => {
  const isUser = entityKind === "user";
  const { roles, error, refresh } = useRoles(
    isUser ? entityName : undefined,
    isUser ? undefined : entityName,
  );
  const holder = useMemo<RoleHolder>(
    () => (isUser ? { username: entityName } : { group_name: entityName }),
    [isUser, entityName],
  );
  const { showToast } = useToast();
  const [isGiving, setIsGiving] = useState(false);
  const [isTaking, setIsTaking] = useState(false);

  const handleTake = async (role: Role) => {
    setIsTaking(true);
    try {
      await takeRole(role.id, holder);
      showToast(`Role "${role.name}" removed from ${entityName}`, "success");
      refresh();
    } catch (err) {
      showToast(extractErrorMessage(err, "Failed to remove the role"), "error");
    } finally {
      setIsTaking(false);
    }
  };

  const columns: ColumnConfig<Role>[] = [
    {
      header: "Name",
      render: (role) => (
        <EntityNameLink to={`/roles/${role.id}`} title={role.name}>
          {role.name}
        </EntityNameLink>
      ),
    },
    { header: "Scope", render: roleScope },
    { header: "Grants", render: (role) => role.grants.length },
    {
      header: "Actions",
      className: "w-24",
      render: (role) => (
        <IconButton
          icon={faTrash}
          title={`Remove role ${role.name}`}
          disabled={isTaking}
          onClick={() => void handleTake(role)}
        />
      ),
    },
  ];

  // A refresh keeps the table in place.
  if (!roles)
    return (
      <PageStatus
        isLoading={!error}
        loadingText="Loading roles..."
        error={error}
        onRetry={refresh}
      />
    );

  return (
    <>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-4">
        <p className="text-sm text-ui-text-muted dark:text-ui-text-muted-dark">
          {isUser
            ? "Roles given to this user directly. Roles of the user's groups count too and are listed on each group."
            : "The patterns of these roles count as the group's own, for every member."}
        </p>
        <Button
          variant="secondary"
          icon={faPlus}
          className="whitespace-nowrap h-8"
          onClick={() => setIsGiving(true)}
        >
          Add role
        </Button>
      </div>
      {roles.length > 0 ? (
        <EntityListTable data={roles} columns={columns} searchTerm="" />
      ) : (
        <p className="p-4 italic">No roles given.</p>
      )}
      {isGiving && (
        <GiveRoleModal
          title={`Give a role to ${entityName}`}
          label="Role"
          loadOptions={roleOptions}
          taken={roles.map(({ id }) => String(id))}
          onGive={(id) => giveRole(Number(id), holder)}
          onClose={() => setIsGiving(false)}
          onSaved={() => {
            setIsGiving(false);
            refresh();
          }}
        />
      )}
    </>
  );
};
