import React, { useState } from "react";
import { Button } from "../../../shared/components/button";
import { Input } from "../../../shared/components/input";
import { Modal } from "../../../shared/components/modal";
import { Select } from "../../../shared/components/select";
import { useToast } from "../../../shared/components/toast/use-toast";
import { useRuntimeConfig } from "../../../shared/context/use-runtime-config";
import { useApi } from "../../../core/hooks/use-api";
import { extractErrorMessage } from "../../../core/services/http";
import { createRole, updateRole } from "../../../core/services/role-service";
import { fetchAllWorkspaces } from "../../../core/services/workspace-service";
import type { Role } from "../../../shared/types/entity";

const EVERY_WORKSPACE = "*";

interface RoleFormModalProps {
  /** The role to change, or null to create one. */
  role: Role | null;
  onClose: () => void;
  onSaved: (role: Role) => void;
}

/** Name, description and, for a new role, scope. Mount it to open it, so it always starts fresh. */
export const RoleFormModal = ({
  role,
  onClose,
  onSaved,
}: RoleFormModalProps) => {
  const { workspaces_enabled } = useRuntimeConfig();
  const { showToast } = useToast();
  const [name, setName] = useState(role?.name ?? "");
  const [description, setDescription] = useState(role?.description ?? "");
  const [workspace, setWorkspace] = useState("");
  const [isSaving, setIsSaving] = useState(false);
  const asksScope = !role && workspaces_enabled;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsSaving(true);
    const data = {
      name: name.trim(),
      description: description.trim() || null,
    };
    try {
      const saved = role
        ? await updateRole(role.id, data)
        : await createRole({ ...data, ...(asksScope ? { workspace } : {}) });
      showToast(
        `Role "${saved.name}" ${role ? "updated" : "created"}`,
        "success",
      );
      onSaved(saved);
    } catch (err) {
      showToast(extractErrorMessage(err, "Failed to save the role"), "error");
      setIsSaving(false);
    }
  };

  return (
    <Modal
      isOpen
      onClose={isSaving ? () => undefined : onClose}
      title={role ? "Edit role" : "Create role"}
    >
      <form onSubmit={(e) => void handleSubmit(e)}>
        <Input
          id="role-name"
          label="Name"
          required
          maxLength={255}
          value={name}
          onChange={(e) => setName(e.target.value)}
          containerClassName="mb-4"
        />
        <Input
          id="role-description"
          label="Description"
          maxLength={1000}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          containerClassName="mb-4"
        />
        {asksScope && <ScopeSelect value={workspace} onChange={setWorkspace} />}
        <div className="flex justify-end space-x-3">
          <Button variant="ghost" onClick={onClose} disabled={isSaving}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            disabled={isSaving || !name.trim() || (asksScope && !workspace)}
          >
            {isSaving ? "Saving..." : role ? "Save" : "Create"}
          </Button>
        </div>
      </form>
    </Modal>
  );
};

function ScopeSelect({
  value,
  onChange,
}: {
  value: string;
  onChange: (value: string) => void;
}) {
  const { data, isLoading, error, refetch } = useApi(fetchAllWorkspaces);
  return (
    <div className="mb-4">
      <Select
        id="role-scope"
        label="Scope"
        required
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-describedby="role-scope-help"
        options={[
          { label: isLoading ? "Loading..." : "Select a scope", value: "" },
          { label: "Every workspace", value: EVERY_WORKSPACE },
          ...(data?.workspaces ?? []).map((w) => ({
            label: `Workspace ${w.name}`,
            value: w.name,
          })),
        ]}
      />
      <p
        id="role-scope-help"
        className="mt-1 text-sm text-ui-text-muted dark:text-ui-text-muted-dark"
      >
        Where the role&apos;s grants apply. It cannot be changed later.
      </p>
      {error && (
        <p
          role="alert"
          className="mt-1 text-sm text-status-danger dark:text-status-danger-dark"
        >
          The workspaces could not be loaded.{" "}
          <button type="button" className="underline" onClick={refetch}>
            Try again
          </button>
        </p>
      )}
    </div>
  );
}
