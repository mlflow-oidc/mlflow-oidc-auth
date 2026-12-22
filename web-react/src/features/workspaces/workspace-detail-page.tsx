import { useState } from "react";
import { Navigate, useParams } from "react-router";
import { useWorkspaceUsers } from "../../core/hooks/use-workspace-users";
import { useWorkspaceGroups } from "../../core/hooks/use-workspace-groups";
import { useAllUsers } from "../../core/hooks/use-all-users";
import { useAllServiceAccounts } from "../../core/hooks/use-all-accounts";
import { useAllGroups } from "../../core/hooks/use-all-groups";
import { useUser } from "../../core/hooks/use-user";
import { useRuntimeConfig } from "../../shared/context/use-runtime-config";
import {
  grantWorkspaceGroup,
  grantWorkspaceUser,
  removeWorkspaceGroup,
  removeWorkspaceUser,
  updateWorkspaceGroup,
  updateWorkspaceUser,
} from "../../core/services/workspace-service";
import { useToast } from "../../shared/components/toast/use-toast";
import {
  mergeOptions,
  nameOptions,
  userOptions,
} from "../../shared/utils/picker-options";
import { Button } from "../../shared/components/button";
import PageContainer from "../../shared/components/page/page-container";
import { GrantPermissionModal } from "../permissions/components/grant-permission-modal";
import type { PermissionLevel } from "../../shared/types/entity";
import WorkspaceMembersSection from "./components/workspace-members-section";
import { BulkAssignModal } from "./components/bulk-assign-modal";

export default function WorkspaceDetailPage() {
  const {
    workspaces_enabled,
    restrict_user_and_group_listing: restrictListing = false,
  } = useRuntimeConfig();
  const { workspaceName } = useParams<{ workspaceName: string }>();
  const { showToast } = useToast();
  const { currentUser } = useUser();
  const isAdmin = currentUser?.is_admin ?? false;

  // Add modal state
  const [isAddUserModalOpen, setIsAddUserModalOpen] = useState(false);
  const [isAddAccountModalOpen, setIsAddAccountModalOpen] = useState(false);
  const [isAddGroupModalOpen, setIsAddGroupModalOpen] = useState(false);
  const [bulkAssignTarget, setBulkAssignTarget] = useState<
    "users" | "groups" | null
  >(null);
  const [isSaving, setIsSaving] = useState(false);

  // Fetch workspace members
  const {
    workspaceUsers,
    isLoading: isUsersLoading,
    error: usersError,
    refresh: refreshUsers,
  } = useWorkspaceUsers({ workspace: workspaceName });

  const {
    workspaceGroups,
    isLoading: isGroupsLoading,
    error: groupsError,
    refresh: refreshGroups,
  } = useWorkspaceGroups({ workspace: workspaceName });

  // Fetch all available users/groups (same pattern as EntityPermissionsManager)
  const { allUsers } = useAllUsers();
  const { allServiceAccounts } = useAllServiceAccounts();
  const { allGroups } = useAllGroups();

  if (!workspaces_enabled) return <Navigate to="/" replace />;
  if (!workspaceName) {
    return <div>Workspace name is required.</div>;
  }

  // Compute available options (filter out already-assigned)
  const existingUsernames = new Set(workspaceUsers.map((wu) => wu.username));
  const existingGroupNames = new Set(
    workspaceGroups.map((wg) => wg.group_name),
  );

  const availableUsers = userOptions(
    (allUsers || []).filter((user) => !existingUsernames.has(user.username)),
  );
  const availableAccounts = nameOptions(
    (allServiceAccounts || []).filter((name) => !existingUsernames.has(name)),
  );
  const availableGroups = nameOptions(
    (allGroups || []).filter((name) => !existingGroupNames.has(name)),
  );

  // Derive canManage: admin OR user has direct MANAGE OR user's group has MANAGE
  const userGroupNames = new Set(
    (currentUser?.groups ?? []).map((g) => g.group_name),
  );
  const canManage =
    isAdmin ||
    workspaceUsers.some(
      (wu) =>
        wu.username === currentUser?.username && wu.permission === "MANAGE",
    ) ||
    workspaceGroups.some(
      (wg) =>
        wg.group_name &&
        userGroupNames.has(wg.group_name) &&
        wg.permission === "MANAGE",
    );

  const handleGrantUser = async (
    name: string,
    permission: PermissionLevel,
  ): Promise<boolean> => {
    try {
      await grantWorkspaceUser(workspaceName, name, permission);
      showToast(`Permission for ${name} has been granted`, "success");
      refreshUsers();
      return true;
    } catch {
      showToast("Failed to grant permission", "error");
      return false;
    }
  };

  const handleUpdateUser = async (
    name: string,
    permission: PermissionLevel,
  ): Promise<void> => {
    try {
      await updateWorkspaceUser(workspaceName, name, permission);
      showToast(`Permission for ${name} has been updated`, "success");
      refreshUsers();
    } catch {
      showToast("Failed to update permission", "error");
    }
  };

  const handleRemoveUser = async (name: string): Promise<void> => {
    try {
      await removeWorkspaceUser(workspaceName, name);
      showToast(`Permission for ${name} has been removed`, "success");
      refreshUsers();
    } catch {
      showToast("Failed to remove permission", "error");
    }
  };

  const handleGrantGroup = async (
    name: string,
    permission: PermissionLevel,
  ): Promise<boolean> => {
    try {
      await grantWorkspaceGroup(workspaceName, name, permission);
      showToast(`Permission for ${name} has been granted`, "success");
      refreshGroups();
      return true;
    } catch {
      showToast("Failed to grant permission", "error");
      return false;
    }
  };

  const handleUpdateGroup = async (
    name: string,
    permission: PermissionLevel,
  ): Promise<void> => {
    try {
      await updateWorkspaceGroup(workspaceName, name, permission);
      showToast(`Permission for ${name} has been updated`, "success");
      refreshGroups();
    } catch {
      showToast("Failed to update permission", "error");
    }
  };

  const handleRemoveGroup = async (name: string): Promise<void> => {
    try {
      await removeWorkspaceGroup(workspaceName, name);
      showToast(`Permission for ${name} has been removed`, "success");
      refreshGroups();
    } catch {
      showToast("Failed to remove permission", "error");
    }
  };

  // With the lists restricted, only managers may list a workspace's members: the server answers
  // a reader with 403, which is shown as a notice rather than an error.
  const membersHidden = (error: Error | null) =>
    restrictListing &&
    !isAdmin &&
    (error?.message.startsWith("HTTP 403") ?? false);
  const membersHiddenNotice = (
    <p className="text-sm text-text-primary dark:text-text-primary-dark mb-4">
      Only managers of this workspace can see its members.
    </p>
  );

  const userMembers = workspaceUsers.map((wu) => ({
    name: wu.username,
    permission: wu.permission,
  }));

  const groupMembers = workspaceGroups.map((wg) => ({
    name: wg.group_name,
    permission: wg.permission,
  }));

  return (
    <PageContainer title={`Permissions for Workspace ${workspaceName}`}>
      {/* User section action buttons */}
      {canManage && (
        <div className="flex items-center space-x-2 mb-2">
          <Button
            variant="secondary"
            onClick={() => setIsAddUserModalOpen(true)}
            disabled={!restrictListing && availableUsers.length === 0}
            title={
              !restrictListing && availableUsers.length === 0
                ? "All users already have permissions"
                : "Add user permission"
            }
          >
            + Add User
          </Button>
          <Button
            variant="secondary"
            onClick={() => setIsAddAccountModalOpen(true)}
            disabled={!restrictListing && availableAccounts.length === 0}
            title={
              !restrictListing && availableAccounts.length === 0
                ? "All service accounts already have permissions"
                : "Add service account permission"
            }
          >
            + Add Service Account
          </Button>
          {isAdmin && (
            <Button
              variant="secondary"
              onClick={() => setBulkAssignTarget("users")}
            >
              Bulk Assign Users
            </Button>
          )}
        </div>
      )}

      {membersHidden(usersError) ? (
        membersHiddenNotice
      ) : (
        <WorkspaceMembersSection
          title="Users"
          members={userMembers}
          isLoading={isUsersLoading}
          error={usersError}
          onUpdate={handleUpdateUser}
          onRemove={handleRemoveUser}
          onRefresh={refreshUsers}
          nameLabel="Username"
          canManage={canManage}
        />
      )}

      {/* Group section action buttons */}
      {canManage && (
        <div className="flex items-center space-x-2 mb-2">
          <Button
            variant="secondary"
            onClick={() => setIsAddGroupModalOpen(true)}
            disabled={!restrictListing && availableGroups.length === 0}
            title={
              !restrictListing && availableGroups.length === 0
                ? "All groups already have permissions"
                : "Add group permission"
            }
          >
            + Add Group
          </Button>
          {isAdmin && (
            <Button
              variant="secondary"
              onClick={() => setBulkAssignTarget("groups")}
            >
              Bulk Assign Groups
            </Button>
          )}
        </div>
      )}

      {membersHidden(groupsError) ? (
        membersHiddenNotice
      ) : (
        <WorkspaceMembersSection
          title="Groups"
          members={groupMembers}
          isLoading={isGroupsLoading}
          error={groupsError}
          onUpdate={handleUpdateGroup}
          onRemove={handleRemoveGroup}
          onRefresh={refreshGroups}
          nameLabel="Group Name"
          canManage={canManage}
        />
      )}

      {/* Grant permission modals — same pattern as EntityPermissionsManager */}
      {isAddUserModalOpen && (
        <GrantPermissionModal
          isOpen={isAddUserModalOpen}
          onClose={() => setIsAddUserModalOpen(false)}
          onSave={async (username, permission) => {
            setIsSaving(true);
            try {
              const success = await handleGrantUser(username, permission);
              if (success) setIsAddUserModalOpen(false);
            } finally {
              setIsSaving(false);
            }
          }}
          title={`Grant user permissions for workspace ${workspaceName}`}
          label="User"
          options={availableUsers}
          allowCustomValue={restrictListing}
          type="experiments"
          isLoading={isSaving}
        />
      )}

      {isAddAccountModalOpen && (
        <GrantPermissionModal
          isOpen={isAddAccountModalOpen}
          onClose={() => setIsAddAccountModalOpen(false)}
          onSave={async (username, permission) => {
            setIsSaving(true);
            try {
              const success = await handleGrantUser(username, permission);
              if (success) setIsAddAccountModalOpen(false);
            } finally {
              setIsSaving(false);
            }
          }}
          title={`Grant service account permissions for workspace ${workspaceName}`}
          label="Service Account"
          options={availableAccounts}
          allowCustomValue={restrictListing}
          type="experiments"
          isLoading={isSaving}
        />
      )}

      {isAddGroupModalOpen && (
        <GrantPermissionModal
          isOpen={isAddGroupModalOpen}
          onClose={() => setIsAddGroupModalOpen(false)}
          onSave={async (name, permission) => {
            setIsSaving(true);
            try {
              const success = await handleGrantGroup(name, permission);
              if (success) setIsAddGroupModalOpen(false);
            } finally {
              setIsSaving(false);
            }
          }}
          title={`Grant group permissions for workspace ${workspaceName}`}
          label="Group"
          options={availableGroups}
          allowCustomValue={restrictListing}
          type="experiments"
          isLoading={isSaving}
        />
      )}

      {/* Bulk assign modals — multi-select from available options */}
      <BulkAssignModal
        isOpen={bulkAssignTarget === "users"}
        onClose={() => setBulkAssignTarget(null)}
        onGrant={handleGrantUser}
        onSuccess={refreshUsers}
        title="Bulk Assign Users"
        nameLabel="Users"
        options={mergeOptions(availableUsers, availableAccounts)}
      />
      <BulkAssignModal
        isOpen={bulkAssignTarget === "groups"}
        onClose={() => setBulkAssignTarget(null)}
        onGrant={handleGrantGroup}
        onSuccess={refreshGroups}
        title="Bulk Assign Groups"
        nameLabel="Groups"
        options={availableGroups}
      />
    </PageContainer>
  );
}
