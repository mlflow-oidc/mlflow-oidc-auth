import { useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router";
import { faEdit, faPlus, faTrash } from "@fortawesome/free-solid-svg-icons";
import { Button } from "../../shared/components/button";
import { EntityListTable } from "../../shared/components/entity-list-table";
import { EntityNameLink } from "../../shared/components/entity-name-link";
import { IconButton } from "../../shared/components/icon-button";
import PageContainer from "../../shared/components/page/page-container";
import PageStatus from "../../shared/components/page/page-status";
import { useToast } from "../../shared/components/toast/use-toast";
import { useAllServiceAccounts } from "../../core/hooks/use-all-accounts";
import { useRole } from "../../core/hooks/use-roles";
import { fetchAllGroups } from "../../core/services/entity-service";
import { extractErrorMessage } from "../../core/services/http";
import {
  deleteRoleGrant,
  giveRole,
  takeRole,
} from "../../core/services/role-service";
import {
  fetchAllServiceAccounts,
  fetchAllUsers,
} from "../../core/services/user-service";
import type {
  PermissionLevel,
  Role,
  RoleGrant,
  RoleHolder,
} from "../../shared/types/entity";
import type { ColumnConfig } from "../../shared/types/table";
import { nameOptions, userOptions } from "../../shared/utils/picker-options";
import { buildEntityRoute } from "../../shared/utils/string-utils";
import { tracesText } from "../../shared/utils/trace-limit";
import { DeleteRoleModal } from "./components/delete-role-modal";
import { GiveRoleModal } from "./components/give-role-modal";
import { RoleFormModal } from "./components/role-form-modal";
import { RoleGrantModal } from "./components/role-grant-modal";
import { roleScope, roleTypeLabel } from "./role-utils";

const TABS = [
  { id: "grants", label: "Grants" },
  { id: "holders", label: "Given to" },
];

/** One role: what it grants and who has it (administrators only). */
export default function RolePage() {
  const { roleId = "", tab = "grants" } = useParams();
  if (!/^\d+$/.test(roleId) || !TABS.some(({ id }) => id === tab))
    return <Navigate to="/roles" replace />;
  return <RoleDetails key={roleId} roleId={Number(roleId)} tab={tab} />;
}

function RoleDetails({ roleId, tab }: { roleId: number; tab: string }) {
  const { role, error, refresh } = useRole(roleId);
  const navigate = useNavigate();
  const [open, setOpen] = useState<"edit" | "delete" | null>(null);

  // A refresh keeps the page in place, so the tables do not flash after each change.
  if (!role)
    return (
      <PageContainer title="Role">
        <PageStatus
          isLoading={!error}
          loadingText="Loading role..."
          error={error}
          onRetry={refresh}
        />
      </PageContainer>
    );

  return (
    <PageContainer title={`Role ${role.name}`}>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-4 text-sm">
        <div>
          <p>Scope: {roleScope(role)}</p>
          {role.description && (
            <p className="break-words text-ui-text-muted dark:text-ui-text-muted-dark">
              {role.description}
            </p>
          )}
        </div>
        <div className="flex gap-2">
          <Button
            variant="secondary"
            icon={faEdit}
            onClick={() => setOpen("edit")}
          >
            Edit
          </Button>
          <Button
            variant="secondary"
            icon={faTrash}
            onClick={() => setOpen("delete")}
          >
            Delete
          </Button>
        </div>
      </div>
      <nav
        aria-label="Role"
        className="mb-3 flex space-x-2 border-b border-btn-secondary-border dark:border-btn-secondary-border-dark"
      >
        {TABS.map(({ id, label }) => (
          <Link
            key={id}
            to={`/roles/${roleId}/${id}`}
            aria-current={tab === id ? "page" : undefined}
            className={`py-2 px-4 border-b-2 font-medium text-sm ${
              tab === id
                ? "border-btn-primary text-btn-primary dark:border-btn-primary-dark dark:text-btn-primary-dark"
                : "border-transparent text-text-primary dark:text-text-primary-dark hover:text-text-primary-hover dark:hover:text-text-primary-hover-dark"
            }`}
          >
            {label}
          </Link>
        ))}
      </nav>
      {tab === "grants" ? (
        <RoleGrants role={role} refresh={refresh} />
      ) : (
        <RoleHolders role={role} refresh={refresh} />
      )}
      {open === "edit" && (
        <RoleFormModal
          role={role}
          onClose={() => setOpen(null)}
          onSaved={() => {
            setOpen(null);
            refresh();
          }}
        />
      )}
      {open === "delete" && (
        <DeleteRoleModal
          role={role}
          onClose={() => setOpen(null)}
          onDeleted={() =>
            void navigate("/roles", { replace: true, state: { deleted: true } })
          }
        />
      )}
    </PageContainer>
  );
}

interface SectionProps {
  role: Role;
  refresh: () => void;
}

function RoleGrants({ role, refresh }: SectionProps) {
  const { showToast } = useToast();
  /** The grant being changed, "new" for one being added, or null. */
  const [editing, setEditing] = useState<RoleGrant | "new" | null>(null);

  const [isRemoving, setIsRemoving] = useState(false);

  const handleDelete = async (grant: RoleGrant) => {
    setIsRemoving(true);
    try {
      await deleteRoleGrant(role.id, grant.id);
      showToast("Grant removed", "success");
      refresh();
    } catch (err) {
      showToast(
        extractErrorMessage(err, "Failed to remove the grant"),
        "error",
      );
    } finally {
      setIsRemoving(false);
    }
  };

  const columns: ColumnConfig<RoleGrant>[] = [
    { header: "Type", render: (g) => roleTypeLabel(g.resource_type) },
    {
      header: "Pattern",
      render: (g) => (
        <code className="block truncate" title={g.regex}>
          {g.regex}
        </code>
      ),
    },
    { header: "Level", render: (g) => g.permission },
    {
      header: "Traces",
      render: (g) =>
        g.resource_type === "experiment"
          ? tracesText({
              permission: g.permission as PermissionLevel,
              traces_permission: g.traces_permission,
            })
          : "",
    },
    { header: "Priority", render: (g) => g.priority },
    {
      header: "Actions",
      className: "w-24",
      render: (g) => {
        const name = `${g.regex} on ${roleTypeLabel(g.resource_type)}`;
        return (
          <div className="flex space-x-2">
            <IconButton
              icon={faEdit}
              title={`Edit grant ${name}`}
              onClick={() => setEditing(g)}
            />
            <IconButton
              icon={faTrash}
              title={`Remove grant ${name}`}
              disabled={isRemoving}
              onClick={() => void handleDelete(g)}
            />
          </div>
        );
      },
    },
  ];

  return (
    <>
      <div className="mb-3 flex">
        <Button
          variant="secondary"
          icon={faPlus}
          className="h-8"
          onClick={() => setEditing("new")}
        >
          Add grant
        </Button>
      </div>
      {role.grants.length > 0 ? (
        <EntityListTable data={role.grants} columns={columns} searchTerm="" />
      ) : (
        <p className="p-4 italic">This role grants nothing yet.</p>
      )}
      {editing && (
        <RoleGrantModal
          roleId={role.id}
          grant={editing === "new" ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            refresh();
          }}
        />
      )}
    </>
  );
}

const HOLDER_KINDS = {
  user: {
    label: "User",
    route: "/users",
    load: async (signal?: AbortSignal) =>
      userOptions(await fetchAllUsers(signal)),
  },
  account: {
    label: "Service account",
    route: "/service-accounts",
    load: async (signal?: AbortSignal) =>
      nameOptions(await fetchAllServiceAccounts(signal)),
  },
  group: {
    label: "Group",
    route: "/groups",
    load: async (signal?: AbortSignal) =>
      nameOptions(await fetchAllGroups(signal)),
  },
};
type HolderKind = keyof typeof HOLDER_KINDS;

function RoleHolders({ role, refresh }: SectionProps) {
  const { showToast } = useToast();
  const [adding, setAdding] = useState<HolderKind | null>(null);
  const [isRemoving, setIsRemoving] = useState(false);
  // The role names both as users. Until the list is there, or without it, they show as users.
  const { allServiceAccounts } = useAllServiceAccounts();
  const accounts = new Set(allServiceAccounts);
  const toRow = (kind: HolderKind, name: string) => ({
    id: `${kind}:${name}`,
    kind,
    name,
  });
  type Row = ReturnType<typeof toRow>;
  const rows = [
    ...role.groups.map((name) => toRow("group", name)),
    ...role.users.map((name) =>
      toRow(accounts.has(name) ? "account" : "user", name),
    ),
  ];
  const toHolder = (name: string, kind: HolderKind): RoleHolder =>
    kind === "group" ? { group_name: name } : { username: name };

  const handleTake = async ({ name, kind }: Row) => {
    setIsRemoving(true);
    try {
      await takeRole(role.id, toHolder(name, kind));
      showToast(`Role removed from ${name}`, "success");
      refresh();
    } catch (err) {
      showToast(extractErrorMessage(err, "Failed to remove the role"), "error");
    } finally {
      setIsRemoving(false);
    }
  };

  const columns: ColumnConfig<Row>[] = [
    {
      header: "Name",
      render: ({ name, kind }) => (
        <EntityNameLink
          to={buildEntityRoute(HOLDER_KINDS[kind].route, name, "/roles")}
          title={name}
        >
          {name}
        </EntityNameLink>
      ),
    },
    { header: "Kind", render: ({ kind }) => HOLDER_KINDS[kind].label },
    {
      header: "Actions",
      className: "w-24",
      render: (row) => (
        <IconButton
          icon={faTrash}
          title={`Remove role from ${row.name}`}
          disabled={isRemoving}
          onClick={() => void handleTake(row)}
        />
      ),
    },
  ];

  return (
    <>
      <div className="mb-3 flex flex-wrap gap-2">
        {(Object.keys(HOLDER_KINDS) as HolderKind[]).map((kind) => (
          <Button
            key={kind}
            variant="secondary"
            icon={faPlus}
            className="h-8"
            onClick={() => setAdding(kind)}
          >
            Add {HOLDER_KINDS[kind].label.toLowerCase()}
          </Button>
        ))}
      </div>
      {rows.length > 0 ? (
        <EntityListTable data={rows} columns={columns} searchTerm="" />
      ) : (
        <p className="p-4 italic">Nobody has this role.</p>
      )}
      {adding && (
        <GiveRoleModal
          title={`Give ${role.name} to a ${HOLDER_KINDS[adding].label.toLowerCase()}`}
          label={HOLDER_KINDS[adding].label}
          loadOptions={HOLDER_KINDS[adding].load}
          taken={adding === "group" ? role.groups : role.users}
          onGive={(name) => giveRole(role.id, toHolder(name, adding))}
          onClose={() => setAdding(null)}
          onSaved={() => {
            setAdding(null);
            refresh();
          }}
        />
      )}
    </>
  );
}
