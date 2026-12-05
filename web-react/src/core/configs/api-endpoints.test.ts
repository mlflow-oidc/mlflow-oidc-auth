import { describe, it, expect } from "vitest";
import { DYNAMIC_API_ENDPOINTS, STATIC_API_ENDPOINTS } from "./api-endpoints";

describe("API Endpoints", () => {
  it("lists the workspaces endpoint", () => {
    expect(STATIC_API_ENDPOINTS.ALL_WORKSPACES).toBe(
      "/api/3.0/mlflow/workspaces",
    );
  });

  it("returns correct workspace detail URL", () => {
    expect(DYNAMIC_API_ENDPOINTS.WORKSPACE_DETAIL("my-workspace")).toBe(
      "/api/3.0/mlflow/workspaces/my-workspace",
    );
  });

  it("encodes workspace name in detail URL", () => {
    expect(DYNAMIC_API_ENDPOINTS.WORKSPACE_DETAIL("ws with spaces")).toBe(
      "/api/3.0/mlflow/workspaces/ws%20with%20spaces",
    );
  });
});
