import { limitBehind, TRACES_LABELS } from "../../../shared/utils/trace-limit";
import { useCallback } from "react";
import { AppLink } from "../../../shared/components/app-link";
import PageStatus from "../../../shared/components/page/page-status";
import { useApi } from "../../../core/hooks/use-api";
import { useSelectedWorkspace } from "../../../shared/context/use-workspace";
import { buildEntityRoute } from "../../../shared/utils/string-utils";
import {
  fetchEffectivePermission,
  type AccessQuestion,
} from "../services/effective-permission-service";
import { explainSource } from "../utils/explain-source";
import { RESOURCE_KINDS, type Suggestion } from "../utils/resource-types";

interface AccessAnswerProps {
  question: AccessQuestion;
  /** The signed-in user, who is addressed as "you". */
  self: string;
  isAdmin: boolean;
  /** What the resources of this type are called, where that is not their ID. */
  names: Suggestion[];
}

/** Rendered inside the page's live region, so it is announced as it changes. */
export function AccessAnswer({
  question,
  self,
  isAdmin,
  names,
}: AccessAnswerProps) {
  const { username, type, resource, scorer } = question;
  const fetcher = useCallback(
    (signal?: AbortSignal) =>
      fetchEffectivePermission({ username, type, resource, scorer }, signal),
    [username, type, resource, scorer],
  );
  const { data, isLoading, error, refetch, isStale } = useApi(fetcher);
  const workspace = useSelectedWorkspace();

  if (isLoading || error || !data || isStale) {
    return (
      <PageStatus
        isLoading={isLoading || (!error && (!data || isStale))}
        loadingText="Checking access..."
        error={error}
        onRetry={refetch}
      />
    );
  }

  const kind = RESOURCE_KINDS[data.resource_type];
  const isSelf = data.username === self;
  const name =
    names.find(({ id }) => id === data.resource_id)?.label ?? data.resource_id;
  const target = data.scorer_name
    ? `${data.scorer_name} in experiment ${name}`
    : name;
  const denied = data.permission === "NO_PERMISSIONS";
  // A workspace that decided without a permission of its own refused: the user has none on it, or
  // the resource belongs to another workspace.
  const refusedByWorkspace =
    denied && data.source === "workspace" && !data.workspace_source;
  const reason = refusedByWorkspace
    ? `${data.workspace ? `The workspace ${data.workspace}` : "The workspace"} gives no access to this resource.`
    : explainSource(data, data.workspace);
  const workspaceReason =
    data.source === "workspace"
      ? explainSource({ ...data, role: null, source: data.workspace_source })
      : null;
  // A scorer's permissions are on its experiment's page, which its own MANAGE does not open.
  const canManage =
    isAdmin ||
    (isSelf &&
      data.permission === "MANAGE" &&
      (!data.scorer_name || data.inherited_from_experiment === true));

  const facts: [string, string][] = [
    [
      reason ? "Decided by" : "Why",
      reason ??
        (!denied
          ? "The server could not tell which permission decided this."
          : isAdmin
            ? "No permission that covers this resource was found."
            : "You may not have permission to see this, or it does not exist."),
    ],
  ];
  // Said only where a limit makes the traces differ from the experiment.
  if (data.traces_permission && data.traces_permission !== data.permission) {
    facts.unshift([
      "Traces",
      TRACES_LABELS[limitBehind(data.permission, data.traces_permission)],
    ]);
  }
  if (workspaceReason) facts.push(["In that workspace", workspaceReason]);
  if (data.inherited_from_experiment) {
    facts.push([
      "Scorer",
      "It has no permission of its own and follows its experiment.",
    ]);
  }
  if (workspace && data.resource_type !== "workspace")
    facts.push(["Checked in", `Workspace ${workspace}`]);

  return (
    <section
      aria-label="Answer"
      className="mt-6 max-w-2xl rounded border p-4 text-sm border-btn-secondary-border dark:border-btn-secondary-border-dark text-text-primary dark:text-text-primary-dark"
    >
      <p className="text-base break-words">
        {isSelf ? "You have " : `${data.username} has `}
        <strong
          className={
            denied ? "text-status-danger dark:text-status-danger-dark" : ""
          }
        >
          {denied ? "no access" : data.permission}
        </strong>
        {denied ? " to " : " on "}
        {kind.label.replace(/^[A-Z](?=[a-z])/, (c) => c.toLowerCase())}{" "}
        <strong className="break-all">{target}</strong>
      </p>
      <dl className="mt-3 grid grid-cols-1 gap-x-4 gap-y-2 sm:grid-cols-[9rem_1fr]">
        {facts.map(([term, text]) => (
          <div key={term} className="contents">
            <dt className="font-semibold">{term}</dt>
            <dd className="break-words text-ui-text dark:text-ui-text-dark">
              {text}
            </dd>
          </div>
        ))}
      </dl>
      {canManage && (
        <p className="mt-4">
          <AppLink
            href={buildEntityRoute(kind.route, data.resource_id)}
            isInternalLink
            className="font-medium underline text-btn-primary dark:text-btn-primary-dark"
          >
            Open the permissions of this{" "}
            {data.scorer_name ? "experiment" : "resource"}
          </AppLink>
        </p>
      )}
    </section>
  );
}
