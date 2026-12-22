import { useState, useEffect } from "react";
import { useToast } from "../../../shared/components/toast/use-toast";
import { requestPermission } from "../utils/permission-utils";
import { EditPermissionModal } from "../../users/components/edit-permission-modal";
import { useUserExperimentPermissions } from "../../../core/hooks/use-user-experiment-permissions";
import { useUserRegisteredModelPermissions } from "../../../core/hooks/use-user-model-permissions";
import { useUserPromptPermissions } from "../../../core/hooks/use-user-prompt-permissions";
import { useGroupExperimentPermissions } from "../../../core/hooks/use-group-experiment-permissions";
import { useGroupRegisteredModelPermissions } from "../../../core/hooks/use-group-model-permissions";
import { useGroupPromptPermissions } from "../../../core/hooks/use-group-prompt-permissions";
import { useUserGatewayEndpointPermissions } from "../../../core/hooks/use-user-gateway-endpoint-permissions";
import { useGroupGatewayEndpointPermissions } from "../../../core/hooks/use-group-gateway-endpoint-permissions";
import { useUserGatewaySecretPermissions } from "../../../core/hooks/use-user-gateway-secret-permissions";
import { useGroupGatewaySecretPermissions } from "../../../core/hooks/use-group-gateway-secret-permissions";
import { useUserGatewayModelPermissions } from "../../../core/hooks/use-user-gateway-model-permissions";
import { useGroupGatewayModelPermissions } from "../../../core/hooks/use-group-gateway-model-permissions";
import { useAllGatewayEndpoints } from "../../../core/hooks/use-all-gateway-endpoints";
import { useAllGatewaySecrets } from "../../../core/hooks/use-all-gateway-secrets";
import { useAllGatewayModels } from "../../../core/hooks/use-all-gateway-models";
import { useUserMcpServerPermissions } from "../../../core/hooks/use-user-mcp-server-permissions";
import { useGroupMcpServerPermissions } from "../../../core/hooks/use-group-mcp-server-permissions";
import { useAllMcpServers } from "../../../core/hooks/use-all-mcp-servers";
import { useUserSkillPermissions } from "../../../core/hooks/use-user-skill-permissions";
import { useGroupSkillPermissions } from "../../../core/hooks/use-group-skill-permissions";
import { useAllSkills } from "../../../core/hooks/use-all-skills";
import { EntityListTable } from "../../../shared/components/entity-list-table";
import PageStatus from "../../../shared/components/page/page-status";
import { SearchInput } from "../../../shared/components/search-input";
import { IconButton } from "../../../shared/components/icon-button";
import { GrantWorkspaceNotice } from "./grant-workspace-notice";
import { grantControlTitle } from "../hooks/use-grant-workspace-scope";
import { useGrantWorkspaceScope } from "../hooks/use-grant-workspace-scope";
import { faEdit, faTrash, faPlus } from "@fortawesome/free-solid-svg-icons";
import type {
  PermissionType,
  PermissionItem,
  PermissionLevel,
  ExperimentPermission,
  TracesPermission,
} from "../../../shared/types/entity";
import type { ColumnConfig } from "../../../shared/types/table";
import { useSearch } from "../../../core/hooks/use-search";
import { useAllExperiments } from "../../../core/hooks/use-all-experiments";
import { useAllModels } from "../../../core/hooks/use-all-models";
import { useAllPrompts } from "../../../core/hooks/use-all-prompts";
import { GrantPermissionModal } from "./grant-permission-modal";
import { traceLimitOf, tracesText } from "../../../shared/utils/trace-limit";
import { Button } from "../../../shared/components/button";

interface NormalPermissionsViewProps {
  type: PermissionType;
  entityKind: "user" | "group";
  entityName: string;
}

export const NormalPermissionsView = ({
  type,
  entityKind,
  entityName,
}: NormalPermissionsViewProps) => {
  const scope = useGrantWorkspaceScope(type);
  const { showToast } = useToast();
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [editingItem, setEditingItem] = useState<PermissionItem | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [isGrantModalOpen, setIsGrantModalOpen] = useState(false);

  const {
    searchTerm,
    submittedTerm,
    handleInputChange,
    handleSearchSubmit,
    handleClearSearch,
  } = useSearch();

  useEffect(() => {
    handleClearSearch();
  }, [type, handleClearSearch]);

  const userExperimentHook = useUserExperimentPermissions({
    username: entityKind === "user" ? entityName : null,
  });
  const userModelHook = useUserRegisteredModelPermissions({
    username: entityKind === "user" ? entityName : null,
  });
  const userPromptHook = useUserPromptPermissions({
    username: entityKind === "user" ? entityName : null,
  });

  const groupExperimentHook = useGroupExperimentPermissions({
    groupName: entityKind === "group" ? entityName : null,
  });
  const groupModelHook = useGroupRegisteredModelPermissions({
    groupName: entityKind === "group" ? entityName : null,
  });
  const groupPromptHook = useGroupPromptPermissions({
    groupName: entityKind === "group" ? entityName : null,
  });
  const userGatewayEndpointHook = useUserGatewayEndpointPermissions({
    username: entityKind === "user" ? entityName : null,
  });
  const groupGatewayEndpointHook = useGroupGatewayEndpointPermissions({
    groupName: entityKind === "group" ? entityName : null,
  });
  const userGatewaySecretHook = useUserGatewaySecretPermissions({
    username: entityKind === "user" ? entityName : null,
  });
  const groupGatewaySecretHook = useGroupGatewaySecretPermissions({
    groupName: entityKind === "group" ? entityName : null,
  });
  const userGatewayModelHook = useUserGatewayModelPermissions({
    username: entityKind === "user" ? entityName : null,
  });
  const groupGatewayModelHook = useGroupGatewayModelPermissions({
    groupName: entityKind === "group" ? entityName : null,
  });
  const userMcpServerHook = useUserMcpServerPermissions({
    username: entityKind === "user" ? entityName : null,
  });
  const groupMcpServerHook = useGroupMcpServerPermissions({
    groupName: entityKind === "group" ? entityName : null,
  });
  const userSkillHook = useUserSkillPermissions({
    username: entityKind === "user" ? entityName : null,
  });
  const groupSkillHook = useGroupSkillPermissions({
    groupName: entityKind === "group" ? entityName : null,
  });

  const activeHook =
    entityKind === "user"
      ? {
          experiments: userExperimentHook,
          models: userModelHook,
          prompts: userPromptHook,
          "ai-endpoints": userGatewayEndpointHook,
          "ai-secrets": userGatewaySecretHook,
          "ai-models": userGatewayModelHook,
          "mcp-servers": userMcpServerHook,
          skills: userSkillHook,
        }[type]
      : {
          experiments: groupExperimentHook,
          models: groupModelHook,
          prompts: groupPromptHook,
          "ai-endpoints": groupGatewayEndpointHook,
          "ai-secrets": groupGatewaySecretHook,
          "ai-models": groupGatewayModelHook,
          "mcp-servers": groupMcpServerHook,
          skills: groupSkillHook,
        }[type];

  const { isLoading, error, refresh, permissions } = activeHook;

  const { allExperiments } = useAllExperiments();
  const { allModels } = useAllModels();
  const { allPrompts } = useAllPrompts();
  const { allGatewayEndpoints } = useAllGatewayEndpoints();
  const { allGatewaySecrets } = useAllGatewaySecrets();
  const { allGatewayModels } = useAllGatewayModels();
  const { allMcpServers } = useAllMcpServers();
  const { allSkills } = useAllSkills();

  const getAvailableEntities = () => {
    if (type === "experiments") {
      const existingIds = new Set(
        permissions.map((p: PermissionItem) => (p as ExperimentPermission).id),
      );
      return (allExperiments || [])
        .filter((e) => !existingIds.has(e.id))
        .map((e) => ({ label: e.name, value: e.id }));
    }

    const existingNames = new Set(
      permissions.map((p: PermissionItem) => p.name),
    );
    if (type === "models") {
      return (allModels || [])
        .filter((m) => !existingNames.has(m.name))
        .map((m) => m.name);
    }
    if (type === "prompts") {
      return (allPrompts || [])
        .filter((p) => !existingNames.has(p.name))
        .map((p) => p.name);
    }
    if (type === "ai-endpoints") {
      return (allGatewayEndpoints || [])
        .filter((e) => !existingNames.has(e.name))
        .map((e) => e.name);
    }
    if (type === "ai-secrets") {
      return (allGatewaySecrets || [])
        .filter((s) => !existingNames.has(s.key))
        .map((s) => s.key);
    }
    if (type === "ai-models") {
      return (allGatewayModels || [])
        .filter((m) => !existingNames.has(m.name))
        .map((m) => m.name);
    }
    if (type === "mcp-servers") {
      return (allMcpServers || [])
        .filter((s) => !existingNames.has(s.name))
        .map((s) => s.name);
    }
    if (type === "skills") {
      return (allSkills || [])
        .filter((s) => !existingNames.has(s.name))
        .map((s) => s.name);
    }
    return [];
  };

  const availableEntities = getAvailableEntities();

  const handleEditClick = (item: PermissionItem) => {
    setEditingItem(item);
    setIsModalOpen(true);
  };

  const handleModalClose = () => {
    setIsModalOpen(false);
    setEditingItem(null);
  };

  const handleSavePermission = async (
    newPermission: PermissionLevel,
    _regex?: string,
    _priority?: number,
    traces?: TracesPermission,
  ) => {
    if (!entityName || !editingItem) return;

    setIsSaving(true);
    try {
      const identifier =
        "id" in editingItem ? String(editingItem.id) : editingItem.name;

      const target = { entityKind, entityName, type, identifier };

      const isTargetType =
        entityKind === "user"
          ? editingItem.kind === "user" ||
            editingItem.kind === "service-account"
          : editingItem.kind === "group";
      const isCreate = !isTargetType;
      const method = isCreate ? "post" : "patch";

      await requestPermission(target, method, {
        permission: newPermission,
        traces_permission: traces,
      });

      showToast(
        `Permission for ${editingItem.name} has been updated`,
        "success",
      );
      refresh();
      handleModalClose();
    } catch {
      showToast("Failed to update permission", "error");
    } finally {
      setIsSaving(false);
    }
  };

  const handleGrantPermission = async (
    identifier: string,
    permission: PermissionLevel,
    traces?: TracesPermission,
  ) => {
    if (!entityName) return;

    setIsSaving(true);
    try {
      await requestPermission(
        { entityKind: "group", entityName, type, identifier },
        "post",
        { permission, traces_permission: traces },
      );

      const entityDisplayName =
        type === "experiments"
          ? allExperiments?.find((e) => e.id === identifier)?.name || identifier
          : identifier;

      showToast(
        `Permission for ${entityDisplayName} has been granted`,
        "success",
      );
      refresh();
      setIsGrantModalOpen(false);
    } catch {
      showToast("Failed to grant permission", "error");
    } finally {
      setIsSaving(false);
    }
  };

  const handleRemovePermission = async (item: PermissionItem) => {
    if (!entityName) return;

    try {
      const identifier = "id" in item ? item.id : item.name;
      await requestPermission(
        { entityKind, entityName, type, identifier: String(identifier) },
        "delete",
      );

      showToast(`Permission for ${item.name} has been removed`, "success");
      refresh();
    } catch {
      showToast("Failed to remove permission", "error");
    }
  };

  const permissionColumns: ColumnConfig<PermissionItem>[] = [
    {
      header: "Name",
      render: (item) => (
        <span className="truncate block" title={item.name}>
          {item.name}
        </span>
      ),
    },
    { header: "Permission", render: (item) => item.permission },
    ...(type === "experiments"
      ? [
          {
            header: "Traces",
            render: (item: PermissionItem) =>
              tracesText(
                item.permission,
                traceLimitOf(item, entityKind === "user"),
              ),
          },
        ]
      : []),
    { header: "Kind", render: (item) => item.kind },
    {
      header: "Actions",
      render: (item) => {
        const isFallback = item.kind === "fallback";
        const isTargetType =
          entityKind === "user"
            ? item.kind === "user" || item.kind === "service-account"
            : item.kind === "group";
        const isCreate = !isTargetType || isFallback;
        const editIcon = isCreate ? faPlus : faEdit;
        const deleteDisabled = !isTargetType;

        return (
          <div className="flex space-x-2">
            <IconButton
              icon={editIcon}
              title={grantControlTitle(
                scope,
                isCreate ? "Add permission" : "Edit permission",
              )}
              onClick={() => handleEditClick(item)}
              disabled={!scope.canChange}
            />
            <IconButton
              icon={faTrash}
              title={grantControlTitle(scope, "Remove permission")}
              onClick={() => {
                void handleRemovePermission(item);
              }}
              disabled={deleteDisabled || !scope.canChange}
            />
          </div>
        );
      },
      className: "w-24",
    },
  ];

  const filteredData = permissions.filter((p: PermissionItem) =>
    p.name.toLowerCase().includes(submittedTerm.toLowerCase()),
  );

  return (
    <>
      <PageStatus
        isLoading={isLoading}
        loadingText="Loading permissions..."
        error={error}
        onRetry={refresh}
      />

      {!isLoading && !error && (
        <>
          <GrantWorkspaceNotice scope={scope} />
          <div className="mt-2 mb-3 flex items-center gap-6">
            <SearchInput
              value={searchTerm}
              onInputChange={handleInputChange}
              onSubmit={handleSearchSubmit}
              onClear={handleClearSearch}
              placeholder={`Search ${type}...`}
            />
            {entityKind === "group" && (
              <Button
                variant="secondary"
                onClick={() => setIsGrantModalOpen(true)}
                disabled={!scope.canChange || availableEntities.length === 0}
                title={grantControlTitle(scope, undefined)}
                icon={faPlus}
                className="whitespace-nowrap h-8 mb-1 mt-2"
              >
                Add{" "}
                {type === "experiments"
                  ? "experiment"
                  : type === "models"
                    ? "model"
                    : type === "prompts"
                      ? "prompt"
                      : type === "ai-secrets"
                        ? "secret"
                        : type === "ai-models"
                          ? "AI model"
                          : type === "mcp-servers"
                            ? "MCP server"
                            : type === "skills"
                              ? "skill"
                              : "AI endpoint"}
              </Button>
            )}
          </div>
          <EntityListTable
            data={filteredData}
            columns={permissionColumns}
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
          username={entityName}
          type={type}
          isLoading={isSaving}
          isEffective={entityKind === "user"}
          key={"id" in editingItem ? String(editingItem.id) : editingItem.name}
        />
      )}

      <GrantPermissionModal
        isOpen={isGrantModalOpen}
        onClose={() => setIsGrantModalOpen(false)}
        onSave={handleGrantPermission}
        title={`Grant ${
          type === "experiments"
            ? "experiment"
            : type === "models"
              ? "model"
              : type === "prompts"
                ? "prompt"
                : type === "ai-secrets"
                  ? "secret"
                  : type === "ai-models"
                    ? "AI model"
                    : type === "mcp-servers"
                      ? "MCP server"
                      : type === "skills"
                        ? "skill"
                        : "AI Endpoint"
        } permissions for ${entityName}`}
        label={
          type === "experiments"
            ? "Experiment"
            : type === "models"
              ? "Model"
              : type === "prompts"
                ? "Prompt"
                : type === "ai-secrets"
                  ? "Secret"
                  : type === "ai-models"
                    ? "AI Model"
                    : type === "mcp-servers"
                      ? "MCP Server"
                      : type === "skills"
                        ? "Skill"
                        : "AI Endpoint"
        }
        options={availableEntities}
        type={type}
        isLoading={isSaving}
        key={isGrantModalOpen ? "open" : "closed"}
      />
    </>
  );
};
