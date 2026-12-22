import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";
import { faPlus, faTrash } from "@fortawesome/free-solid-svg-icons";
import { Button } from "../../shared/components/button";
import { EntityListTable } from "../../shared/components/entity-list-table";
import { EntityNameLink } from "../../shared/components/entity-name-link";
import { IconButton } from "../../shared/components/icon-button";
import PageContainer from "../../shared/components/page/page-container";
import PageStatus from "../../shared/components/page/page-status";
import { SearchInput } from "../../shared/components/search-input";
import { useRoles } from "../../core/hooks/use-roles";
import { useSearch } from "../../core/hooks/use-search";
import type { Role } from "../../shared/types/entity";
import type { ColumnConfig } from "../../shared/types/table";
import { DeleteRoleModal } from "./components/delete-role-modal";
import { RoleFormModal } from "./components/role-form-modal";
import { holdersText, roleScope } from "./role-utils";

const roleHref = (role: Role) => `/roles/${role.id}`;

/** Every role (administrators only; the route and the API both enforce it). */
export default function RolesPage() {
  const { roles, isLoading, error, refresh } = useRoles();
  const navigate = useNavigate();
  const headingRef = useRef<HTMLHeadingElement>(null);
  // A delete takes away the button that had the focus, here or on the role's own page. An effect,
  // because a closing dialog gives the focus back to that button first.
  const { state } = useLocation() as { state: { deleted?: boolean } | null };
  const [deletions, setDeletions] = useState(state?.deleted ? 1 : 0);
  useEffect(() => {
    if (deletions > 0) headingRef.current?.focus();
  }, [deletions]);
  const [isCreating, setIsCreating] = useState(false);
  const [deleting, setDeleting] = useState<Role | null>(null);
  const {
    searchTerm,
    submittedTerm,
    handleInputChange,
    handleSearchSubmit,
    handleClearSearch,
  } = useSearch();

  const columns: ColumnConfig<Role>[] = [
    {
      header: "Name",
      render: (role) => (
        <EntityNameLink to={roleHref(role)} title={role.name}>
          {role.name}
        </EntityNameLink>
      ),
    },
    { header: "Scope", render: roleScope },
    { header: "Grants", render: (role) => role.grants.length },
    { header: "Given to", render: (role) => holdersText(role) ?? "Nobody" },
    {
      header: "Actions",
      className: "w-24",
      render: (role) => (
        <IconButton
          icon={faTrash}
          title={`Delete role ${role.name}`}
          muted
          onClick={() => setDeleting(role)}
        />
      ),
    },
  ];

  const createButton = (
    <Button
      variant="secondary"
      icon={faPlus}
      className="whitespace-nowrap h-8"
      onClick={() => setIsCreating(true)}
    >
      Create role
    </Button>
  );

  return (
    <PageContainer title="Roles" headingRef={headingRef}>
      {isLoading || error || !roles ? (
        <PageStatus
          isLoading={isLoading || !error}
          loadingText="Loading roles..."
          error={error}
          onRetry={refresh}
        />
      ) : roles.length === 0 ? (
        <div className="flex flex-col items-start gap-4 p-4">
          <p>
            No roles yet. A role is a set of patterns you can give to several
            groups.
          </p>
          {createButton}
        </div>
      ) : (
        <>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-x-6 gap-y-2">
            <SearchInput
              value={searchTerm}
              onInputChange={handleInputChange}
              onSubmit={handleSearchSubmit}
              onClear={handleClearSearch}
              placeholder="Search roles..."
            />
            {createButton}
          </div>
          <EntityListTable
            data={roles.filter(({ name }) =>
              name.toLowerCase().includes(submittedTerm.toLowerCase()),
            )}
            columns={columns}
            searchTerm={submittedTerm}
            getRowHref={roleHref}
          />
        </>
      )}
      {isCreating && (
        <RoleFormModal
          role={null}
          onClose={() => setIsCreating(false)}
          onSaved={(role) => void navigate(roleHref(role))}
        />
      )}
      {deleting && (
        <DeleteRoleModal
          role={deleting}
          onClose={() => setDeleting(null)}
          onDeleted={() => {
            setDeleting(null);
            setDeletions((n) => n + 1);
            refresh();
          }}
        />
      )}
    </PageContainer>
  );
}
