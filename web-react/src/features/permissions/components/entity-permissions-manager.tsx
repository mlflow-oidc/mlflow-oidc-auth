import { useSearch } from "../../../core/hooks/use-search";
import { EntityListTable } from "../../../shared/components/entity-list-table";
import PageStatus from "../../../shared/components/page/page-status";
import { SearchInput } from "../../../shared/components/search-input";
import { IconButton } from "../../../shared/components/icon-button";
import { faEdit, faTrash } from "@fortawesome/free-solid-svg-icons";
import { EditPermissionModal } from "../../users/components/edit-permission-modal";
import { usePermissionsManagement } from "../hooks/use-permissions-management";
import type { ColumnConfig } from "../../../shared/types/table";
import type {
  EntityPermission,
  PermissionType,
} from "../../../shared/types/entity";
import { useAllUsers } from "../../../core/hooks/use-all-users";
import { useAllServiceAccounts } from "../../../core/hooks/use-all-accounts";
import { useAllGroups } from "../../../core/hooks/use-all-groups";
import { nameOptions, userOptions } from "../../../shared/utils/picker-options";
import { traceLimitOf, tracesText } from "../../../shared/utils/trace-limit";
import { Button } from "../../../shared/components/button";
import { GrantPermissionModal } from "./grant-permission-modal";
import { GrantWorkspaceNotice } from "./grant-workspace-notice";
import { grantControlTitle } from "../hooks/use-grant-workspace-scope";
import { useGrantWorkspaceScope } from "../hooks/use-grant-workspace-scope";
import { use, useState } from "react";
import { RuntimeConfigContext } from "../../../shared/context/use-runtime-config";

interface EntityPermissionsManagerProps {
  resourceId: string;
  resourceName: string;
  resourceType: PermissionType;
  permissions: EntityPermission[];
  isLoading: boolean;
  error: Error | null;
  refresh: () => void;
}

export function EntityPermissionsManager({
  resourceId,
  resourceName,
  resourceType,
  permissions,
  isLoading,
  error,
  refresh,
}: EntityPermissionsManagerProps) {
  const {
    isModalOpen,
    editingItem,
    isSaving,
    handleEditClick,
    handleSavePermission,
    handleRemovePermission,
    handleModalClose,
    handleGrantPermission,
  } = usePermissionsManagement({
    resourceId,
    resourceType,
    refresh,
  });

  const scope = useGrantWorkspaceScope(resourceType);
  // With the lists restricted the pickers may not include the grantee, so a typed name is
  // accepted and an empty list does not mean there is no one left to grant.
  const restrictListing =
    use(RuntimeConfigContext)?.restrict_user_and_group_listing ?? false;
  const { allUsers } = useAllUsers();
  const { allServiceAccounts } = useAllServiceAccounts();
  const { allGroups } = useAllGroups();

  const [isAddUserModalOpen, setIsAddUserModalOpen] = useState(false);
  const [isAddAccountModalOpen, setIsAddAccountModalOpen] = useState(false);
  const [isAddGroupModalOpen, setIsAddGroupModalOpen] = useState(false);

  const existingNames = new Set(permissions.map((p) => p.name));

  const availableUsers = userOptions(
    (allUsers || []).filter((user) => !existingNames.has(user.username)),
  );
  const availableAccounts = nameOptions(
    (allServiceAccounts || []).filter((name) => !existingNames.has(name)),
  );
  const availableGroups = nameOptions(
    (allGroups || []).filter((name) => !existingNames.has(name)),
  );

  const {
    searchTerm,
    submittedTerm,
    handleInputChange,
    handleSearchSubmit,
    handleClearSearch,
  } = useSearch();

  const filteredPermissions = permissions.filter((p) =>
    p.name.toLowerCase().includes(submittedTerm.toLowerCase()),
  );

  const columns: ColumnConfig<EntityPermission>[] = [
    {
      header: "Name",
      render: (item) => item.name,
    },
    {
      header: "Permission",
      render: (item) => item.permission,
    },
    ...(resourceType === "experiments"
      ? [
          {
            header: "Traces",
            render: (item: EntityPermission) =>
              tracesText(item.permission, traceLimitOf(item)),
          },
        ]
      : []),
    {
      header: "Kind",
      render: (item) => item.kind,
    },
    {
      header: "Actions",
      render: (item) => (
        <div className="flex space-x-2">
          <IconButton
            icon={faEdit}
            title={grantControlTitle(scope, "Edit permission")}
            onClick={() => handleEditClick(item)}
            disabled={!scope.canChange}
          />
          <IconButton
            icon={faTrash}
            title={grantControlTitle(scope, "Remove permission")}
            onClick={() => void handleRemovePermission(item)}
            disabled={!scope.canChange}
          />
        </div>
      ),
      className: "w-24",
    },
  ];

  return (
    <>
      <PageStatus
        isLoading={isLoading}
        loadingText="Loading permissions list..."
        error={error}
        onRetry={refresh}
      />

      {!isLoading && !error && (
        <>
          <GrantWorkspaceNotice scope={scope} />
          <div className="flex items-center space-x-2 mb-4">
            <Button
              variant="secondary"
              onClick={() => setIsAddUserModalOpen(true)}
              disabled={
                !scope.canChange ||
                (!restrictListing && availableUsers.length === 0)
              }
              title={grantControlTitle(
                scope,
                !restrictListing && availableUsers.length === 0
                  ? "All users already have permissions"
                  : "Add user permission",
              )}
            >
              + Add
            </Button>
            <Button
              variant="secondary"
              onClick={() => setIsAddAccountModalOpen(true)}
              disabled={
                !scope.canChange ||
                (!restrictListing && availableAccounts.length === 0)
              }
              title={grantControlTitle(
                scope,
                !restrictListing && availableAccounts.length === 0
                  ? "All service accounts already have permissions"
                  : "Add service account permission",
              )}
            >
              + Add Service Account
            </Button>
            <Button
              variant="secondary"
              onClick={() => setIsAddGroupModalOpen(true)}
              disabled={
                !scope.canChange ||
                (!restrictListing && availableGroups.length === 0)
              }
              title={grantControlTitle(
                scope,
                !restrictListing && availableGroups.length === 0
                  ? "All groups already have permissions"
                  : "Add group permission",
              )}
            >
              + Add Group
            </Button>
          </div>
          <div className="mb-2">
            <SearchInput
              value={searchTerm}
              onInputChange={handleInputChange}
              onSubmit={handleSearchSubmit}
              onClear={handleClearSearch}
              placeholder="Search permissions..."
            />
          </div>

          <EntityListTable
            data={filteredPermissions}
            columns={columns}
            searchTerm={submittedTerm}
          />
        </>
      )}

      {isModalOpen && editingItem && (
        <EditPermissionModal
          isOpen={isModalOpen}
          onClose={handleModalClose}
          onSave={handleSavePermission}
          item={editingItem}
          username={editingItem?.name || ""}
          resourceId={resourceId}
          type={resourceType}
          isLoading={isSaving}
          key={editingItem.name}
        />
      )}

      {isAddUserModalOpen && (
        <GrantPermissionModal
          isOpen={isAddUserModalOpen}
          onClose={() => setIsAddUserModalOpen(false)}
          onSave={async (username, permission, traces) => {
            const success = await handleGrantPermission(
              username,
              permission,
              "user",
              traces,
            );
            if (success) setIsAddUserModalOpen(false);
          }}
          title={`Grant user permissions for ${resourceName}`}
          label="User"
          options={availableUsers}
          allowCustomValue={restrictListing}
          type={resourceType}
          isLoading={isSaving}
        />
      )}

      {isAddAccountModalOpen && (
        <GrantPermissionModal
          isOpen={isAddAccountModalOpen}
          onClose={() => setIsAddAccountModalOpen(false)}
          onSave={async (username, permission, traces) => {
            const success = await handleGrantPermission(
              username,
              permission,
              "user",
              traces,
            );
            if (success) setIsAddAccountModalOpen(false);
          }}
          title={`Grant service account permissions for ${resourceName}`}
          label="Service account"
          options={availableAccounts}
          allowCustomValue={restrictListing}
          type={resourceType}
          isLoading={isSaving}
        />
      )}

      {isAddGroupModalOpen && (
        <GrantPermissionModal
          isOpen={isAddGroupModalOpen}
          onClose={() => setIsAddGroupModalOpen(false)}
          onSave={async (name, permission, traces) => {
            const success = await handleGrantPermission(
              name,
              permission,
              "group",
              traces,
            );
            if (success) setIsAddGroupModalOpen(false);
          }}
          title={`Grant group permissions for ${resourceName}`}
          label="Group"
          options={availableGroups}
          allowCustomValue={restrictListing}
          type={resourceType}
          isLoading={isSaving}
        />
      )}
    </>
  );
}
