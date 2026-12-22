import { describe, it, expect, vi } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { useExperimentUserPermissions } from "./use-experiment-user-permissions";

const { request } = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock("../services/api-utils", () => ({
  request,
  requestWithStatus: vi.fn(),
  requestWithHeaders: vi.fn(),
}));

vi.mock("./use-auth", () => ({ useAuth: () => ({ isAuthenticated: true }) }));
vi.mock("../../shared/context/use-workspace", () => ({
  useSelectedWorkspace: () => ({ selectedWorkspace: null }),
}));

describe("a grant list the server answers with something else", () => {
  it("surfaces an error instead of an empty list", async () => {
    request.mockResolvedValue({ detail: "unexpected" });
    const { result } = renderHook(() =>
      useExperimentUserPermissions({ experimentId: "1" }),
    );
    await waitFor(() => expect(result.current.error).not.toBeNull());
    expect(result.current.error?.message).toContain("did not return a list");
    expect(result.current.experimentUserPermissions).toEqual([]);
  });
});
