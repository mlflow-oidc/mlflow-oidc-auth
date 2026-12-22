import { useCallback, useMemo, useState } from "react";
import {
  faCheck,
  faDesktop,
  faFolderMinus,
  faFolderPlus,
  faIdCard,
  faUserCheck,
  faUserSlash,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { SearchInput } from "../../shared/components/search-input";
import { usePagedList } from "../../core/hooks/use-paged-list";
import { useAllUserDetails } from "../../core/hooks/use-all-user-details";
import { EntityListTable } from "../../shared/components/entity-list-table";
import { useSearch } from "../../core/hooks/use-search";
import { useUser } from "../../core/hooks/use-user";
import PageContainer from "../../shared/components/page/page-container";
import PageStatus from "../../shared/components/page/page-status";
import { IconButton } from "../../shared/components/icon-button";
import { EntityNameLink } from "../../shared/components/entity-name-link";
import { Switch } from "../../shared/components/switch";
import { LifecycleBadge } from "../../shared/components/lifecycle-badge";
import { buildEntityRoute } from "../../shared/utils/string-utils";
import { useRuntimeConfig } from "../../shared/context/use-runtime-config";
import { useToast } from "../../shared/components/toast/use-toast";
import { extractErrorMessage } from "../../core/services/http";
import {
  fetchUsersPage,
  setCanCreateWorkspaces,
  setUserActive,
} from "../../core/services/user-service";
import { DeactivateUserModal } from "./components/deactivate-user-modal";
import { UserSessionsModal } from "./components/user-sessions-modal";
import { UserIdentitiesModal } from "./components/user-identities-modal";
import type { ColumnConfig } from "../../shared/types/table";
import type { UserDetails } from "../../shared/types/user";

const userHref = (username: string) =>
  buildEntityRoute("/users", username, "/experiments");

/**
 * Non-admin view: `GET /users/details` is admin-only, so non-admins keep
 * seeing the plain `string[]` username list from `GET /users`.
 */
function LegacyUsersView() {
  const {
    searchTerm,
    submittedTerm,
    handleInputChange,
    handleSearchSubmit,
    handleClearSearch,
  } = useSearch();

  const { isLoading, error, refresh, items, pagination } = usePagedList(
    fetchUsersPage,
    submittedTerm,
  );

  const tableData = items.map((username) => ({
    id: username,
    username,
  }));

  const columns: ColumnConfig<{ id: string; username: string }>[] = [
    {
      header: "Username",
      render: ({ username }) => (
        <EntityNameLink to={userHref(username)} title={username}>
          {username}
        </EntityNameLink>
      ),
    },
  ];

  return (
    <PageContainer title="Users">
      <PageStatus
        isLoading={isLoading}
        loadingText="Loading users list..."
        error={error}
        onRetry={refresh}
      />

      {!isLoading && !error && (
        <>
          <div className="mb-2">
            <SearchInput
              value={searchTerm}
              onInputChange={handleInputChange}
              onSubmit={handleSearchSubmit}
              onClear={handleClearSearch}
              placeholder="Search users..."
            />
          </div>
          <EntityListTable
            data={tableData}
            pagination={pagination}
            searchTerm={submittedTerm}
            columns={columns}
            getRowHref={({ username }) => userHref(username)}
          />
        </>
      )}
    </PageContainer>
  );
}

type UserRow = UserDetails & { id: string };

/**
 * Admin view: managed/inactive state plus activate/deactivate actions
 * (issue #320).
 *
 * Paginated client-side on purpose: the "Show inactive" filter is applied
 * locally on `active` (the endpoint has no such filter), so the whole list is
 * fetched and `EntityListTable` pages the filtered result — the counts stay
 * right whichever way the switch is set.
 */
function AdminUsersView() {
  const {
    searchTerm,
    submittedTerm,
    handleInputChange,
    handleSearchSubmit,
    handleClearSearch,
  } = useSearch();

  const { users, isLoading, error, refresh, updateLocalUser } =
    useAllUserDetails(false);
  const { showToast } = useToast();
  const { workspaces_enabled } = useRuntimeConfig();

  const [showInactive, setShowInactive] = useState(true);
  const [deactivatingUser, setDeactivatingUser] = useState<UserDetails | null>(
    null,
  );
  const [isDeactivating, setIsDeactivating] = useState(false);
  const [reactivatingUser, setReactivatingUser] = useState<UserDetails | null>(
    null,
  );
  const [isReactivating, setIsReactivating] = useState(false);
  const [sessionsUser, setSessionsUser] = useState<string | null>(null);
  const [identitiesUser, setIdentitiesUser] = useState<string | null>(null);

  const filteredUsers = useMemo(() => {
    return users
      .filter((user) =>
        user.username.toLowerCase().includes(submittedTerm.toLowerCase()),
      )
      .filter((user) => showInactive || user.active);
  }, [users, submittedTerm, showInactive]);

  const tableData: UserRow[] = filteredUsers.map((user) => ({
    ...user,
    id: user.username,
  }));

  const handleConfirmReactivate = useCallback(
    async (adminOverride: boolean) => {
      if (!reactivatingUser) return;
      setIsReactivating(true);
      try {
        const updated = await setUserActive(
          reactivatingUser.username,
          true,
          adminOverride,
        );
        updateLocalUser(reactivatingUser.username, updated);
        showToast(`${reactivatingUser.username} reactivated`, "success");
        setReactivatingUser(null);
      } catch (err) {
        showToast(
          extractErrorMessage(
            err,
            `Failed to reactivate ${reactivatingUser.username}`,
          ),
          "error",
        );
      } finally {
        setIsReactivating(false);
      }
    },
    [reactivatingUser, updateLocalUser, showToast],
  );

  const handleConfirmDeactivate = useCallback(
    async (adminOverride: boolean) => {
      if (!deactivatingUser) return;
      setIsDeactivating(true);
      try {
        const updated = await setUserActive(
          deactivatingUser.username,
          false,
          adminOverride,
        );
        updateLocalUser(deactivatingUser.username, updated);
        showToast(`${deactivatingUser.username} deactivated`, "success");
        setDeactivatingUser(null);
      } catch (err) {
        showToast(
          extractErrorMessage(
            err,
            `Failed to deactivate ${deactivatingUser.username}`,
          ),
          "error",
        );
      } finally {
        setIsDeactivating(false);
      }
    },
    [deactivatingUser, updateLocalUser, showToast],
  );

  const handleToggleWorkspaceCreation = useCallback(
    async (user: UserDetails) => {
      const allowed = !user.can_create_workspaces;
      try {
        updateLocalUser(
          user.username,
          await setCanCreateWorkspaces(user.username, allowed),
        );
        showToast(
          allowed
            ? `${user.username} can now create workspaces`
            : `${user.username} can no longer create workspaces`,
          "success",
        );
      } catch (err) {
        showToast(
          extractErrorMessage(err, `Failed to update ${user.username}`),
          "error",
        );
      }
    },
    [updateLocalUser, showToast],
  );

  const mutedClass = (active: boolean) => (active ? "" : "opacity-50");

  const columns: ColumnConfig<UserRow>[] = useMemo(
    () => [
      {
        header: "Username",
        render: (user) => (
          <EntityNameLink
            to={userHref(user.username)}
            className={mutedClass(user.active)}
            title={user.username}
          >
            {user.username}
          </EntityNameLink>
        ),
      },
      {
        header: "Display name",
        render: (user) => (
          <span
            className={`truncate block ${mutedClass(user.active)}`}
            title={user.display_name}
          >
            {user.display_name || "-"}
          </span>
        ),
      },
      {
        header: "State",
        render: (user) => (
          <LifecycleBadge variant="state" active={user.active} />
        ),
      },
      {
        header: "Managed by",
        render: (user) => (
          <LifecycleBadge variant="managed_by" managedBy={user.managed_by} />
        ),
      },
      {
        header: "Admin",
        render: (user) =>
          user.is_admin ? (
            <span
              aria-label="Administrator"
              title="Administrator"
              className="text-btn-primary dark:text-btn-primary-dark"
            >
              <FontAwesomeIcon icon={faCheck} className="text-xs" />
            </span>
          ) : null,
      },
      ...(workspaces_enabled
        ? [
            {
              header: "Creates workspaces",
              // Administrators always may, whatever the option says.
              render: (user: UserRow) =>
                user.is_admin || user.can_create_workspaces ? (
                  <span
                    aria-label="Can create workspaces"
                    title="Can create workspaces"
                    className="text-btn-primary dark:text-btn-primary-dark"
                  >
                    <FontAwesomeIcon icon={faCheck} className="text-xs" />
                  </span>
                ) : null,
            },
          ]
        : []),
      {
        header: "Actions",
        render: (user) => (
          <div className="flex space-x-2">
            {workspaces_enabled && !user.is_admin && (
              <IconButton
                icon={user.can_create_workspaces ? faFolderMinus : faFolderPlus}
                title={
                  user.can_create_workspaces
                    ? "Stop letting this user create workspaces"
                    : "Let this user create workspaces"
                }
                onClick={() => void handleToggleWorkspaceCreation(user)}
                muted
              />
            )}
            <IconButton
              icon={faDesktop}
              title="Sessions"
              onClick={() => setSessionsUser(user.username)}
              muted
            />
            <IconButton
              icon={faIdCard}
              title="Identities"
              onClick={() => setIdentitiesUser(user.username)}
              muted
            />
            {user.active ? (
              <IconButton
                icon={faUserSlash}
                title="Deactivate user"
                onClick={() => setDeactivatingUser(user)}
                muted
              />
            ) : (
              <IconButton
                icon={faUserCheck}
                title="Reactivate user"
                onClick={() => setReactivatingUser(user)}
                muted
              />
            )}
          </div>
        ),
        className: "flex-shrink-0",
      },
    ],
    [workspaces_enabled, handleToggleWorkspaceCreation],
  );

  return (
    <PageContainer title="Users">
      <PageStatus
        isLoading={isLoading}
        loadingText="Loading users list..."
        error={error}
        onRetry={refresh}
      />

      {!isLoading && !error && (
        <>
          <div className="mb-2 flex items-center gap-6">
            <SearchInput
              value={searchTerm}
              onInputChange={handleInputChange}
              onSubmit={handleSearchSubmit}
              onClear={handleClearSearch}
              placeholder="Search users..."
            />
            <Switch
              checked={showInactive}
              onChange={setShowInactive}
              label="Show inactive"
            />
          </div>

          <EntityListTable
            data={tableData}
            searchTerm={submittedTerm}
            columns={columns}
            getRowHref={(user) => userHref(user.username)}
          />

          <DeactivateUserModal
            isOpen={!!deactivatingUser}
            onClose={() => setDeactivatingUser(null)}
            onConfirm={(adminOverride) => {
              void handleConfirmDeactivate(adminOverride);
            }}
            user={deactivatingUser}
            isProcessing={isDeactivating}
          />

          <DeactivateUserModal
            isOpen={!!reactivatingUser}
            onClose={() => setReactivatingUser(null)}
            onConfirm={(adminOverride) => {
              void handleConfirmReactivate(adminOverride);
            }}
            user={reactivatingUser}
            isProcessing={isReactivating}
            targetActive
          />

          <UserSessionsModal
            username={sessionsUser}
            onClose={() => setSessionsUser(null)}
          />
          <UserIdentitiesModal
            username={identitiesUser}
            onClose={() => setIdentitiesUser(null)}
          />
        </>
      )}
    </PageContainer>
  );
}

export default function UsersPage() {
  const { currentUser } = useUser();
  const isAdmin = currentUser?.is_admin ?? false;

  return isAdmin ? <AdminUsersView /> : <LegacyUsersView />;
}
