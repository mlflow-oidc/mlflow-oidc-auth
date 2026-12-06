import { describe, it, expect, vi, beforeEach } from "vitest";
import { fetchScimActivity, fetchScimStatus } from "./scim-activity-service";
import * as apiUtils from "../../../core/services/api-utils";

vi.mock("../../../core/services/api-utils", () => ({
  request: vi.fn(),
}));

describe("scim-activity-service", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("fetchScimStatus GETs the status endpoint", async () => {
    await fetchScimStatus();
    expect(apiUtils.request).toHaveBeenCalledWith(
      "/api/2.0/mlflow/scim/status",
      expect.objectContaining({ method: "GET" }),
    );
  });

  it("fetchScimActivity passes paging and filters as query params", async () => {
    await fetchScimActivity({ limit: 50, before: 10, outcome: "client_error" });
    expect(apiUtils.request).toHaveBeenCalledWith(
      "/api/2.0/mlflow/scim/activity",
      expect.objectContaining({
        method: "GET",
        queryParams: {
          limit: 50,
          before: 10,
          outcome: "client_error",
          token_id: undefined,
        },
      }),
    );
  });

  it("fetchScimActivity works without a query", async () => {
    await fetchScimActivity();
    expect(apiUtils.request).toHaveBeenCalledWith(
      "/api/2.0/mlflow/scim/activity",
      expect.objectContaining({ method: "GET" }),
    );
  });
});
