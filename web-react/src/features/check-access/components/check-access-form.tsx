import { useId, useRef, useState } from "react";
import { Button } from "../../../shared/components/button";
import { Input } from "../../../shared/components/input";
import { Select } from "../../../shared/components/select";
import { useApi } from "../../../core/hooks/use-api";
import {
  fetchAllServiceAccounts,
  fetchAllUsers,
} from "../../../core/services/user-service";
import type {
  AccessQuestion,
  ResourceType,
} from "../services/effective-permission-service";
import {
  RESOURCE_KINDS,
  isResourceType,
  resolveResource,
  takesExperimentId,
} from "../utils/resource-types";

interface CheckAccessFormProps {
  /** The question in the address, or null on a plain visit. */
  question: AccessQuestion | null;
  types: ResourceType[];
  self: string;
  isAdmin: boolean;
  onAsk: (question: AccessQuestion) => void;
}

/** Suggestions for the "User" field; typing any other name works too. */
function AccountSuggestions({ id }: { id: string }) {
  const { data: users } = useApi(fetchAllUsers);
  const { data: serviceAccounts } = useApi(fetchAllServiceAccounts);
  return (
    <datalist id={id}>
      {(users ?? []).map(({ username, display_name: name }) => (
        <option key={username} value={username}>
          {name && name !== username ? name : undefined}
        </option>
      ))}
      {(serviceAccounts ?? []).map((name) => (
        <option key={name} value={name} />
      ))}
    </datalist>
  );
}

export function CheckAccessForm({
  question,
  types,
  self,
  isAdmin,
  onAsk,
}: CheckAccessFormProps) {
  const listId = useId();
  const [username, setUsername] = useState(question?.username ?? self);
  const [type, setType] = useState<ResourceType>(question?.type ?? types[0]);
  // Null until edited: the ID from the address then shows as its suggestion does, once that is loaded.
  const [typed, setTyped] = useState<string | null>(null);
  const [scorer, setScorer] = useState(question?.scorer ?? "");
  const [resourceError, setResourceError] = useState<string>();
  const { data, isStale } = useApi(RESOURCE_KINDS[type].suggest);
  const suggestions = isStale ? null : data;
  const resourceRef = useRef<HTMLInputElement>(null);

  // The form follows the address (Back, Forward, a followed link), but not when the address only
  // follows the form: then the fields already say it, and keep the focus.
  const address = JSON.stringify(question);
  const [shown, setShown] = useState(address);
  const [submitted, setSubmitted] = useState<string | null>(null);
  if (address !== shown) {
    setShown(address);
    setSubmitted(null);
    if (address !== submitted) {
      setUsername(question?.username ?? self);
      setType(question?.type ?? types[0]);
      setScorer(question?.scorer ?? "");
      setTyped(null);
      setResourceError(undefined);
    }
  }

  const current = question?.resource ?? "";
  const resource =
    typed ?? suggestions?.find(({ id }) => id === current)?.label ?? current;
  const byExperiment = takesExperimentId(type);
  const isComplete =
    resource.trim() !== "" &&
    (type !== "scorer" || scorer.trim() !== "") &&
    (!isAdmin || username.trim() !== "");

  const handleSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!isComplete) return;
    const id = resolveResource(type, resource, suggestions ?? []);
    if (id === null) {
      setResourceError("Pick an experiment from the list, or type its ID.");
      resourceRef.current?.focus();
      return;
    }
    const account = username.trim();
    const asked: AccessQuestion = {
      type,
      resource: id,
      ...(type === "scorer" ? { scorer: scorer.trim() } : {}),
      ...(isAdmin && account.toLowerCase() !== self.toLowerCase()
        ? { username: account }
        : {}),
    };
    setSubmitted(JSON.stringify(asked));
    onAsk(asked);
  };

  return (
    <form onSubmit={handleSubmit} className="max-w-2xl space-y-4">
      {isAdmin && (
        <>
          <Input
            id="check-access-user"
            label="User"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            list={`${listId}-users`}
            autoComplete="off"
            required
          />
          <AccountSuggestions id={`${listId}-users`} />
        </>
      )}
      <Select
        id="check-access-type"
        label="Type"
        value={type}
        onChange={(e) => {
          if (!isResourceType(e.target.value)) return;
          setType(e.target.value);
          setTyped("");
          setResourceError(undefined);
        }}
        options={types.map((value) => ({
          value,
          label: RESOURCE_KINDS[value].label,
        }))}
      />
      <Input
        ref={resourceRef}
        id="check-access-resource"
        label={byExperiment ? "Experiment" : "Name"}
        value={resource}
        onChange={(e) => {
          setTyped(e.target.value);
          setResourceError(undefined);
        }}
        placeholder={
          byExperiment ? "Pick one, or type its ID" : "Pick one, or type a name"
        }
        list={`${listId}-resources`}
        autoComplete="off"
        error={resourceError}
        required
      />
      <datalist id={`${listId}-resources`}>
        {(suggestions ?? []).map(({ id, label }) => (
          <option key={id} value={label} />
        ))}
      </datalist>
      {type === "scorer" && (
        <Input
          id="check-access-scorer"
          label="Scorer"
          value={scorer}
          onChange={(e) => setScorer(e.target.value)}
          autoComplete="off"
          required
        />
      )}
      <Button type="submit" variant="primary" disabled={!isComplete}>
        Check access
      </Button>
    </form>
  );
}
