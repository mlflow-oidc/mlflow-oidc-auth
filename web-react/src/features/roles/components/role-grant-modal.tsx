import React, { useState } from "react";
import { Button } from "../../../shared/components/button";
import { Input } from "../../../shared/components/input";
import { Modal } from "../../../shared/components/modal";
import { PermissionLevelSelect } from "../../../shared/components/permission-level-select";
import { Select } from "../../../shared/components/select";
import { TracesSelect } from "../../../shared/components/traces-select";
import { useToast } from "../../../shared/components/toast/use-toast";
import { extractErrorMessage } from "../../../core/services/http";
import {
  createRoleGrant,
  updateRoleGrant,
} from "../../../core/services/role-service";
import type {
  PermissionLevel,
  RoleGrant,
  RoleResourceType,
  TracesPermission,
} from "../../../shared/types/entity";
import { isPermissionLevel } from "../../../shared/utils/permission-level";
import {
  traceLimitOf,
  traceLimitToSave,
} from "../../../shared/utils/trace-limit";
import { ROLE_TYPES } from "../role-utils";

/** What the server stores; larger values are refused. */
const MAX_PATTERN_LENGTH = 255;
const MAX_PRIORITY = 2 ** 31 - 1;

interface RoleGrantModalProps {
  roleId: number;
  /** The grant to change, or null to add one. */
  grant: RoleGrant | null;
  onClose: () => void;
  onSaved: () => void;
}

/** Adds or changes one grant of a role. Mount it to open it. */
export const RoleGrantModal = ({
  roleId,
  grant,
  onClose,
  onSaved,
}: RoleGrantModalProps) => {
  const { showToast } = useToast();
  const initialTraces =
    grant?.resource_type === "experiment"
      ? traceLimitOf({
          permission: grant.permission as PermissionLevel,
          traces_permission: grant.traces_permission,
        })
      : undefined;
  const [type, setType] = useState<RoleResourceType>(
    grant?.resource_type ?? "experiment",
  );
  const [regex, setRegex] = useState(grant?.regex ?? "");
  const [priority, setPriority] = useState(String(grant?.priority ?? 100));
  const [permission, setPermission] = useState<PermissionLevel | "">(() => {
    if (!grant) return "READ";
    return isPermissionLevel(grant.permission) ? grant.permission : "";
  });
  const [traces, setTraces] = useState<TracesPermission>(
    initialTraces ?? "INHERIT",
  );
  const [errors, setErrors] = useState<{ regex?: string; priority?: string }>(
    {},
  );
  const [isSaving, setIsSaving] = useState(false);
  const levels = ROLE_TYPES[type]?.levels;

  const changeType = (next: RoleResourceType) => {
    setType(next);
    // USE exists only for AI Gateway resources.
    if (permission === "USE" && !ROLE_TYPES[next]?.levels.startsWith("ai-"))
      setPermission("READ");
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (permission === "") return;
    const found = {
      regex: regex.trim() ? undefined : "A pattern is required.",
      priority:
        /^\d+$/.test(priority.trim()) && Number(priority) <= MAX_PRIORITY
          ? undefined
          : `Priority must be a whole number from 0 to ${MAX_PRIORITY}.`,
    };
    setErrors(found);
    if (found.regex || found.priority) return;

    setIsSaving(true);
    const limit =
      type === "experiment"
        ? traceLimitToSave("experiments", permission, traces, initialTraces)
        : undefined;
    const data = {
      regex,
      priority: Number(priority),
      permission,
      ...(limit ? { traces_permission: limit } : {}),
    };
    try {
      if (grant) await updateRoleGrant(roleId, grant.id, data);
      else await createRoleGrant(roleId, { ...data, resource_type: type });
      showToast(grant ? "Grant updated" : "Grant added", "success");
      onSaved();
    } catch (err) {
      const reason = extractErrorMessage(err, "Failed to save the grant");
      // The server knows Python's syntax and refuses slow patterns: show why next to the pattern.
      if (err instanceof Error && err.message.startsWith("HTTP 400"))
        setErrors({ regex: reason });
      else showToast(reason, "error");
      setIsSaving(false);
    }
  };

  return (
    <Modal
      isOpen
      onClose={isSaving ? () => undefined : onClose}
      title={grant ? "Edit grant" : "Add grant"}
    >
      <form onSubmit={(e) => void handleSubmit(e)} noValidate>
        <Select
          id="role-grant-type"
          label="Type"
          required
          // Changing it would turn one grant into another; add a new one instead.
          disabled={grant !== null}
          value={type}
          onChange={(e) => changeType(e.target.value as RoleResourceType)}
          options={Object.entries(ROLE_TYPES).map(([value, { label }]) => ({
            label,
            value,
          }))}
          containerClassName="mb-4"
        />
        <Input
          id="role-grant-regex"
          label="Pattern"
          required
          maxLength={MAX_PATTERN_LENGTH}
          value={regex}
          onChange={(e) => {
            setRegex(e.target.value);
            setErrors((now) => ({ ...now, regex: undefined }));
          }}
          placeholder="Python regex, e.g. ^team-a-.*"
          error={errors.regex}
          containerClassName="mb-4"
          reserveErrorSpace
        />
        <Input
          id="role-grant-priority"
          label="Priority"
          type="number"
          min="0"
          step="1"
          required
          value={priority}
          onChange={(e) => {
            setPriority(e.target.value);
            setErrors((now) => ({ ...now, priority: undefined }));
          }}
          error={errors.priority}
          containerClassName="mb-4"
          reserveErrorSpace
        />
        <PermissionLevelSelect
          id="role-grant-level"
          label="Level"
          type={levels}
          value={permission}
          onChange={setPermission}
          containerClassName="mb-4"
        />
        {type === "experiment" && (
          <TracesSelect
            permission={permission}
            value={traces}
            initial={initialTraces}
            onChange={setTraces}
          />
        )}
        <div className="flex justify-end space-x-3">
          <Button variant="ghost" onClick={onClose} disabled={isSaving}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            disabled={isSaving || permission === ""}
          >
            {isSaving ? "Saving..." : "Save"}
          </Button>
        </div>
      </form>
    </Modal>
  );
};
