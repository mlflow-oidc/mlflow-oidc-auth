import React, { useState } from "react";
import { Modal } from "../../../shared/components/modal";
import { Button } from "../../../shared/components/button";
import { Switch } from "../../../shared/components/switch";
import { useToast } from "../../../shared/components/toast/use-toast";
import { deleteGroup } from "../../../core/services/entity-service";
import { extractErrorMessage } from "../../../core/services/http";

interface DeleteGroupModalProps {
  isOpen: boolean;
  onClose: () => void;
  onDeleted: () => void;
  groupName: string;
  /** The group or one of its memberships is owned by a directory (SCIM or a sign-in). */
  directoryManaged?: boolean;
}

/**
 * Confirmation before an admin deletes a group. Deleting removes its memberships and every
 * permission granted to it. A group or membership a directory (SCIM) owns is refused unless the
 * ownership guard is overridden.
 */
export const DeleteGroupModal: React.FC<DeleteGroupModalProps> = ({
  isOpen,
  onClose,
  onDeleted,
  groupName,
  directoryManaged = false,
}) => {
  const [adminOverride, setAdminOverride] = useState(false);
  const [isProcessing, setIsProcessing] = useState(false);
  const { showToast } = useToast();

  const handleDelete = async () => {
    setIsProcessing(true);
    try {
      await deleteGroup(groupName, adminOverride);
      showToast(`Group "${groupName}" deleted`, "success");
      onDeleted();
    } catch (err) {
      console.error("Failed to delete group:", err);
      showToast(
        extractErrorMessage(err, `Failed to delete group "${groupName}"`),
        "error",
      );
    } finally {
      setIsProcessing(false);
    }
  };

  return (
    <Modal isOpen={isOpen} onClose={onClose} title="Delete group">
      <div className="text-ui-text dark:text-ui-text-dark">
        <p className="mb-4">
          The group <span className="font-bold">{groupName}</span> will be
          deleted, along with its memberships and every permission granted to
          it. This cannot be undone.
        </p>
        <div className="mb-4 p-3 rounded border border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-700 dark:bg-amber-900/30 dark:text-amber-300 text-sm space-y-3">
          {directoryManaged && (
            <p className="font-semibold">
              This group or some of its memberships are directory-managed.
            </p>
          )}
          <p>
            A group or membership a directory (SCIM) manages is refused unless
            you override the ownership guard.
          </p>
          <Switch
            checked={adminOverride}
            onChange={setAdminOverride}
            label="Override ownership guard"
            disabled={isProcessing}
          />
        </div>
        <div className="flex justify-end space-x-3">
          <Button variant="ghost" onClick={onClose} disabled={isProcessing}>
            Cancel
          </Button>
          <Button
            variant="danger"
            onClick={() => {
              void handleDelete();
            }}
            disabled={isProcessing}
          >
            {isProcessing ? "Deleting..." : "Delete group"}
          </Button>
        </div>
      </div>
    </Modal>
  );
};
