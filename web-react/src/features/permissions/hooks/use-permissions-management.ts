import { useState, useCallback } from "react";
import { useToast } from "../../../shared/components/toast/use-toast";
import { requestPermission } from "../utils/permission-utils";
import type {
  EntityPermission,
  PermissionLevel,
  PermissionItem,
  PermissionType,
  TracesPermission,
} from "../../../shared/types/entity";

interface UsePermissionsManagementProps {
  resourceId: string;
  resourceType: PermissionType;
  refresh: () => void;
}

export function usePermissionsManagement({
  resourceId,
  resourceType,
  refresh,
}: UsePermissionsManagementProps) {
  const { showToast } = useToast();
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [editingItem, setEditingItem] = useState<PermissionItem | null>(null);
  const [isSaving, setIsSaving] = useState(false);

  const handleEditClick = useCallback((item: EntityPermission) => {
    setEditingItem({
      name: item.name,
      permission: item.permission,
      kind: item.kind,
      traces_permission: item.traces_permission,
    });
    setIsModalOpen(true);
  }, []);

  const handleSavePermission = useCallback(
    async (
      newPermission: PermissionLevel,
      _regex?: string,
      _priority?: number,
      traces?: TracesPermission,
    ) => {
      if (!editingItem) return;

      setIsSaving(true);
      try {
        await requestPermission(
          {
            entityKind: editingItem.kind === "group" ? "group" : "user",
            entityName: editingItem.name,
            type: resourceType,
            identifier: resourceId,
          },
          "patch",
          { permission: newPermission, traces_permission: traces },
        );

        showToast(
          `Permission for ${editingItem.name} has been updated`,
          "success",
        );
        refresh();
        setIsModalOpen(false);
        setEditingItem(null);
      } catch {
        showToast("Failed to update permission", "error");
      } finally {
        setIsSaving(false);
      }
    },
    [editingItem, resourceId, resourceType, refresh, showToast],
  );

  const handleRemovePermission = useCallback(
    async (item: EntityPermission) => {
      try {
        await requestPermission(
          {
            entityKind: item.kind === "group" ? "group" : "user",
            entityName: item.name,
            type: resourceType,
            identifier: resourceId,
          },
          "delete",
        );

        showToast(`Permission for ${item.name} has been removed`, "success");
        refresh();
      } catch {
        showToast("Failed to remove permission", "error");
      }
    },
    [resourceId, resourceType, refresh, showToast],
  );

  const handleModalClose = useCallback(() => {
    setIsModalOpen(false);
    setEditingItem(null);
  }, []);

  const handleGrantPermission = useCallback(
    async (
      name: string,
      permission: PermissionLevel,
      kind: "user" | "group" = "user",
      traces?: TracesPermission,
    ) => {
      setIsSaving(true);
      try {
        await requestPermission(
          {
            entityKind: kind === "group" ? "group" : "user",
            entityName: name,
            type: resourceType,
            identifier: resourceId,
          },
          "post",
          { permission, traces_permission: traces },
        );

        showToast(`Permission for ${name} has been granted`, "success");
        refresh();
        return true;
      } catch {
        showToast("Failed to grant permission", "error");
        return false;
      } finally {
        setIsSaving(false);
      }
    },
    [resourceId, resourceType, refresh, showToast],
  );

  return {
    isModalOpen,
    editingItem,
    isSaving,
    handleEditClick,
    handleSavePermission,
    handleRemovePermission,
    handleModalClose,
    handleGrantPermission,
  };
}
