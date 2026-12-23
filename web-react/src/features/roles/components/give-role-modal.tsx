import React, { useState } from "react";
import { Button } from "../../../shared/components/button";
import { Modal } from "../../../shared/components/modal";
import { SearchableSelect } from "../../../shared/components/searchable-select";
import { useToast } from "../../../shared/components/toast/use-toast";
import { useApi } from "../../../core/hooks/use-api";
import { extractErrorMessage } from "../../../core/services/http";
import type { PickerOption } from "../../../shared/utils/picker-options";

interface GiveRoleModalProps {
  title: string;
  /** What is picked: "User", "Group", "Role"... */
  label: string;
  /** Must keep its identity between renders. */
  loadOptions: (signal?: AbortSignal) => Promise<PickerOption[]>;
  /** Values that already have it, and are not offered again. */
  taken: string[];
  onGive: (value: string) => Promise<unknown>;
  onClose: () => void;
  onSaved: () => void;
}

/** Picks one holder for a role, or one role for a holder. Mount it to open it. */
export const GiveRoleModal = ({
  title,
  label,
  loadOptions,
  taken,
  onGive,
  onClose,
  onSaved,
}: GiveRoleModalProps) => {
  const { showToast } = useToast();
  const { data, isLoading, error, refetch } = useApi(loadOptions);
  const [value, setValue] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (value === null) return;
    setIsSaving(true);
    try {
      await onGive(value);
      showToast("Role given", "success");
      onSaved();
    } catch (err) {
      showToast(extractErrorMessage(err, "Failed to give the role"), "error");
      setIsSaving(false);
    }
  };

  return (
    <Modal isOpen onClose={isSaving ? () => undefined : onClose} title={title}>
      <form onSubmit={(e) => void handleSubmit(e)}>
        {error ? (
          <p
            role="alert"
            className="mb-4 text-sm text-status-danger dark:text-status-danger-dark"
          >
            The list could not be loaded.{" "}
            <button type="button" className="underline" onClick={refetch}>
              Try again
            </button>
          </p>
        ) : (
          <SearchableSelect
            id="give-role"
            label={label}
            required
            options={(data ?? []).filter((o) => !taken.includes(o.value))}
            value={value}
            onChange={setValue}
            isLoading={isLoading || !data}
            placeholder="Type to search"
          />
        )}
        <div className="flex justify-end space-x-3">
          <Button variant="ghost" onClick={onClose} disabled={isSaving}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant="primary"
            disabled={isSaving || value === null}
          >
            {isSaving ? "Saving..." : "Give role"}
          </Button>
        </div>
      </form>
    </Modal>
  );
};
