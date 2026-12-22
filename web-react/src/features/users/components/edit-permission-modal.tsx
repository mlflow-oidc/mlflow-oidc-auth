import React, { useState } from "react";
import { Button } from "../../../shared/components/button";
import { Modal } from "../../../shared/components/modal";
import { Input } from "../../../shared/components/input";
import { PermissionLevelSelect } from "../../../shared/components/permission-level-select";
import { TracesSelect } from "../../../shared/components/traces-select";
import {
  traceLimitOf,
  traceLimitToSave,
} from "../../../shared/utils/trace-limit";
import { isPermissionLevel } from "../../../shared/utils/permission-level";
import type {
  PermissionLevel,
  PermissionType,
  AnyPermissionItem,
  TracesPermission,
} from "../../../shared/types/entity";

interface EditPermissionModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSave: (
    newPermission: PermissionLevel,
    regex?: string,
    priority?: number,
    traces?: TracesPermission,
  ) => Promise<void>;
  /** Saving creates a grant: the item's permission comes from somewhere else (a group, a pattern). */
  isNewGrant?: boolean;
  item: AnyPermissionItem | null;
  username: string;
  resourceId?: string;
  type: PermissionType;
  isLoading?: boolean;
}

export const EditPermissionModal: React.FC<EditPermissionModalProps> = ({
  isOpen,
  onClose,
  onSave,
  item,
  username,
  resourceId,
  type,
  isLoading = false,
  isNewGrant = false,
}) => {
  // A permission that is not a known level starts unselected: defaulting it to READ would let
  // "Ok" silently overwrite the grant.
  const [selectedPermission, setSelectedPermission] = useState<
    PermissionLevel | ""
  >(() => (item && isPermissionLevel(item.permission) ? item.permission : ""));
  const [regex, setRegex] = useState<string>(
    item && "regex" in item ? item.regex : "",
  );
  const [priority, setPriority] = useState<number>(
    item && "priority" in item ? item.priority : 0,
  );

  // Undefined for anything but an experiment: the field is not shown.
  const [initialTraces] = useState(() =>
    item && type === "experiments" ? traceLimitOf(item) : undefined,
  );
  const [traces, setTraces] = useState(initialTraces);

  if (!isOpen || !item) return null;

  const handleSave = async () => {
    if (selectedPermission === "") return;
    const isRegex = "regex" in item;
    const limit = traceLimitToSave(
      type,
      selectedPermission,
      traces,
      isNewGrant ? undefined : initialTraces,
    );
    await onSave(
      selectedPermission,
      isRegex ? regex : undefined,
      isRegex ? priority : undefined,
      limit,
    );
  };

  const isRegexRule = "regex" in item;
  const identifier = "name" in item ? item.name : item.regex;
  const displayResourceId = resourceId || identifier;
  const title = isRegexRule
    ? `Manage Regex Rule ${identifier}`
    : `Edit ${type.charAt(0).toUpperCase() + type.slice(1, -1)} ${displayResourceId} permissions for ${username}`;

  return (
    <Modal isOpen={isOpen} onClose={onClose} title={title}>
      {isRegexRule && (
        <>
          <Input
            id="regex-pattern"
            label="Regex Pattern"
            type="text"
            value={regex}
            onChange={(e) => setRegex(e.target.value)}
            className="opacity-70 cursor-not-allowed"
            required
            readOnly
            containerClassName="mb-4"
          />
          <Input
            id="priority"
            label="Priority"
            type="number"
            value={priority}
            onChange={(e) => setPriority(parseInt(e.target.value, 10))}
            required
            containerClassName="mb-4"
          />
        </>
      )}

      <PermissionLevelSelect
        id="permission-level"
        label="Permission Level"
        value={selectedPermission}
        onChange={(val) => setSelectedPermission(val)}
        type={type}
        containerClassName="mb-4"
      />
      {traces !== undefined && (
        <TracesSelect
          permission={selectedPermission}
          value={traces}
          initial={isNewGrant ? undefined : initialTraces}
          onChange={setTraces}
        />
      )}

      <div className="flex justify-end space-x-3">
        <Button onClick={onClose} variant="ghost" disabled={isLoading}>
          Cancel
        </Button>
        <Button
          onClick={() => {
            void handleSave();
          }}
          variant="primary"
          disabled={isLoading || selectedPermission === ""}
        >
          {isLoading ? "Saving..." : "Ok"}
        </Button>
      </div>
    </Modal>
  );
};
