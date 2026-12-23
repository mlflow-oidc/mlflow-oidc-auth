import { useState } from "react";
import { Button } from "../../../shared/components/button";
import { Modal } from "../../../shared/components/modal";
import { useToast } from "../../../shared/components/toast/use-toast";
import { extractErrorMessage } from "../../../core/services/http";
import { deleteRole } from "../../../core/services/role-service";
import type { Role } from "../../../shared/types/entity";
import { deniesAccess, holdersText } from "../role-utils";

interface DeleteRoleModalProps {
  role: Role;
  onClose: () => void;
  onDeleted: () => void;
}

/** Confirms a delete with who it affects. Mount it to open it. */
export const DeleteRoleModal = ({
  role,
  onClose,
  onDeleted,
}: DeleteRoleModalProps) => {
  const { showToast } = useToast();
  const [isDeleting, setIsDeleting] = useState(false);
  const holders = holdersText(role, " and ");
  const single = role.users.length + role.groups.length === 1;

  const handleDelete = async () => {
    setIsDeleting(true);
    try {
      await deleteRole(role.id);
      showToast(`Role "${role.name}" deleted`, "success");
      onDeleted();
    } catch (err) {
      showToast(
        extractErrorMessage(err, `Failed to delete role "${role.name}"`),
        "error",
      );
      setIsDeleting(false);
    }
  };

  return (
    <Modal
      isOpen
      onClose={isDeleting ? () => undefined : onClose}
      title="Delete role"
    >
      <div className="text-ui-text dark:text-ui-text-dark">
        <p className="mb-4">
          <span className="font-bold break-all">{role.name}</span> will be
          deleted.{" "}
          {holders
            ? `${holders} ${single ? "loses" : "lose"} the access it gives.`
            : "Nobody has this role."}{" "}
          This cannot be undone.
        </p>
        {holders && deniesAccess(role) && (
          <p className="mb-4 p-3 rounded border border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-700 dark:bg-amber-900/30 dark:text-amber-300 text-sm">
            This role also blocks access. Deleting it may give people access
            they do not have now.
          </p>
        )}
        <div className="flex justify-end space-x-3">
          <Button variant="ghost" onClick={onClose} disabled={isDeleting}>
            Cancel
          </Button>
          <Button
            variant="danger"
            onClick={() => void handleDelete()}
            disabled={isDeleting}
          >
            {isDeleting ? "Deleting..." : "Delete role"}
          </Button>
        </div>
      </div>
    </Modal>
  );
};
