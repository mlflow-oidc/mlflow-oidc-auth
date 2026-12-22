import React, { use, useState } from "react";
import { Button } from "../../../shared/components/button";
import { Modal } from "../../../shared/components/modal";
import { RuntimeConfigContext } from "../../../shared/context/use-runtime-config";
import { Input } from "../../../shared/components/input";
import { PermissionLevelSelect } from "../../../shared/components/permission-level-select";
import { TracesSelect } from "../../../shared/components/traces-select";
import { traceLimitToSave } from "../../../shared/utils/trace-limit";
import type {
  PermissionLevel,
  PermissionType,
  TracesPermission,
} from "../../../shared/types/entity";
import { useSelectedWorkspace } from "../../../shared/context/use-workspace";

interface AddRegexRuleModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSave: (
    regex: string,
    permission: PermissionLevel,
    priority: number,
    traces?: TracesPermission,
  ) => Promise<void>;
  type: PermissionType;
  isLoading?: boolean;
}

export const AddRegexRuleModal: React.FC<AddRegexRuleModalProps> = ({
  isOpen,
  onClose,
  onSave,
  type,
  isLoading = false,
}) => {
  const workspacesEnabled = Boolean(
    use(RuntimeConfigContext)?.workspaces_enabled,
  );
  const selectedWorkspace = useSelectedWorkspace();
  const [regex, setRegex] = useState("");
  const [priority, setPriority] = useState<number>(100);
  const [permission, setPermission] = useState<PermissionLevel>("READ");
  const [traces, setTraces] = useState<TracesPermission>("INHERIT");
  const [errors, setErrors] = useState<{ regex?: string; priority?: string }>(
    {},
  );

  if (!isOpen) return null;

  const handleSave = async () => {
    const newErrors: { regex?: string; priority?: string } = {};
    let hasError = false;

    if (!regex.trim()) {
      newErrors.regex = "Regex is required.";
      hasError = true;
    } else {
      try {
        new RegExp(regex);
      } catch {
        newErrors.regex =
          "Invalid regular expression. Please enter a valid Python regex.";
        hasError = true;
      }
    }

    if (priority === undefined || isNaN(priority)) {
      newErrors.priority = "Priority is required.";
      hasError = true;
    } else if (!Number.isInteger(priority) || priority < 0) {
      newErrors.priority = "Priority must be a non-negative integer.";
      hasError = true;
    }

    setErrors(newErrors);

    if (hasError) return;

    await onSave(
      regex,
      permission,
      priority,
      traceLimitToSave(type, permission, traces),
    );
  };

  return (
    <Modal isOpen={isOpen} onClose={onClose} title="Add New Regex Rule">
      {workspacesEnabled && (
        <p
          role="status"
          className="mb-4 text-sm text-ui-text-muted dark:text-ui-text-muted-dark"
        >
          {selectedWorkspace ? (
            <>
              This pattern will apply only in workspace{" "}
              <span className="font-semibold">{selectedWorkspace}</span>.
            </>
          ) : (
            <>
              This pattern will apply in <strong>every</strong> workspace.
              Choose a workspace in the header to limit it to one.
            </>
          )}
        </p>
      )}
      <Input
        id="regex-input"
        label="Regex*"
        type="text"
        value={regex}
        onChange={(e) => {
          setRegex(e.target.value);
          if (errors.regex) setErrors({ ...errors, regex: undefined });
        }}
        required
        placeholder="Enter Python Regex e.g. (^test_.*)"
        error={errors.regex}
        containerClassName="mb-4"
        reserveErrorSpace
      />

      <Input
        id="priority-input"
        label="Priority*"
        type="number"
        value={isNaN(priority) ? "" : priority}
        onChange={(e) => {
          setPriority(parseInt(e.target.value, 10));
          if (errors.priority) setErrors({ ...errors, priority: undefined });
        }}
        required
        step="1"
        min="0"
        error={errors.priority}
        containerClassName="mb-4"
        reserveErrorSpace
      />

      <PermissionLevelSelect
        id="permission-level"
        label="Permissions*"
        value={permission}
        onChange={(val) => setPermission(val)}
        type={type}
        required
        containerClassName="mb-4"
      />
      {type === "experiments" && (
        <TracesSelect
          permission={permission}
          value={traces}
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
          disabled={isLoading}
        >
          {isLoading ? "Saving..." : "Save"}
        </Button>
      </div>
    </Modal>
  );
};
