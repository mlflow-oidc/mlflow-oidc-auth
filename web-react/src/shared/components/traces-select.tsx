import { useId } from "react";
import { Select } from "./select";
import type { PermissionLevel, TracesPermission } from "../types/entity";
import { TRACES_LABELS } from "../utils/trace-limit";

interface TracesSelectProps {
  /** The permission on the experiment chosen in the same form. */
  permission: PermissionLevel | "";
  value: TracesPermission;
  /** The limit the grant had when the form opened. */
  initial?: TracesPermission;
  onChange: (value: TracesPermission) => void;
}

const HELP: Record<TracesPermission, string> = {
  INHERIT: "The permission level above applies to traces too.",
  READ: "They can open traces here, but not log or change them.",
  NO_PERMISSIONS: "They cannot open or log traces here.",
};

/** Limits what an experiment grant allows on the experiment's traces. Hidden where nothing is granted. */
export function TracesSelect({
  permission,
  value,
  initial,
  onChange,
}: TracesSelectProps) {
  const helpId = useId();
  if (permission === "NO_PERMISSIONS") return null;

  const isManager = permission === "MANAGE";
  // With READ on the experiment, "Read only" changes nothing. It stays listed if the grant has it.
  const values = (Object.keys(TRACES_LABELS) as TracesPermission[]).filter(
    (v) =>
      v !== "READ" ||
      permission !== "READ" ||
      [value, initial].includes("READ"),
  );
  const shown = isManager ? "INHERIT" : value;

  return (
    <div className="mb-4">
      <Select
        id="traces-permission"
        label="Traces"
        value={shown}
        onChange={(e) => onChange(e.target.value as TracesPermission)}
        options={values.map((v) => ({ label: TRACES_LABELS[v], value: v }))}
        disabled={isManager}
        aria-describedby={helpId}
      />
      <p
        id={helpId}
        className="mt-1 text-sm text-ui-text-muted dark:text-ui-text-muted-dark"
      >
        {isManager
          ? "Managers can change permissions, so their access to traces cannot be limited."
          : HELP[shown]}
        {isManager &&
          initial !== undefined &&
          initial !== "INHERIT" &&
          ` The limit stored now, "${TRACES_LABELS[initial]}", applies again if the level is lowered.`}
        {shown !== "INHERIT" &&
          " Files, datasets and issues that contain copied trace text stay visible."}
      </p>
    </div>
  );
}
