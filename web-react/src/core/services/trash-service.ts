import { apiRequest, type ApiCallOptions } from "./typed-http";
import { createListFetcher } from "./paged-list";

/** Paginated deleted experiments; searched on the experiment name. */
export const fetchDeletedExperimentsPage = createListFetcher(
  "/oidc/trash/experiments",
  {
    extract: (body) => body?.deleted_experiments ?? [],
    displayKey: (experiment) => experiment.name,
  },
);

/** Paginated deleted runs; searched on the run name. */
export const fetchDeletedRunsPage = createListFetcher("/oidc/trash/runs", {
  extract: (body) => body?.deleted_runs ?? [],
  displayKey: (run) => run.run_name || "",
});

export const cleanupTrash = async (
  params: NonNullable<ApiCallOptions<"/oidc/trash/cleanup", "post">["query"]>,
) => apiRequest("post", "/oidc/trash/cleanup", { query: params });

export const restoreExperiment = async (experimentId: string) =>
  apiRequest("post", "/oidc/trash/experiments/{experiment_id}/restore", {
    path: { experiment_id: experimentId },
  });

export const restoreRun = async (runId: string) =>
  apiRequest("post", "/oidc/trash/runs/{run_id}/restore", {
    path: { run_id: runId },
  });
