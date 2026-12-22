// Only MLflow's own API lives here: workspace CRUD is proxied unchanged, so it is not part of
// this plugin's contract. Every plugin route is a path of the generated contract and is called
// through `apiRequest` (see `core/services/typed-http.ts`).
export const STATIC_API_ENDPOINTS = {
  ALL_WORKSPACES: "/api/3.0/mlflow/workspaces",
} as const;

export const DYNAMIC_API_ENDPOINTS = {
  WORKSPACE_DETAIL: (workspace: string) =>
    `/api/3.0/mlflow/workspaces/${encodeURIComponent(workspace)}`,
} as const;
