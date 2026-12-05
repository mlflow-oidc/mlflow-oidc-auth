import { describe, it, expect, vi } from "vitest";
import * as mcpServerService from "./mcp-server-service";
import * as apiUtils from "./api-utils";

vi.mock("./api-utils", () => ({
  request: vi.fn(),
  requestWithHeaders: vi.fn(),
}));

describe("mcp-server-service", () => {
  it.each([
    "fetchAllMcpServers",
    "fetchMcpServersPage",
    "fetchMcpServerUserPermissions",
    "fetchMcpServerGroupPermissions",
    "fetchUserMcpServerPermissions",
    "fetchGroupMcpServerPermissions",
  ] as const)("%s is a function", (name) => {
    expect(typeof mcpServerService[name]).toBe("function");
  });

  it("exposes no pattern fetchers: MCP servers have no pattern API", () => {
    expect(
      Object.keys(mcpServerService).filter((k) => k.includes("Pattern")),
    ).toEqual([]);
  });

  it("encodes the slash in a server name in the grant URLs", async () => {
    await mcpServerService.fetchMcpServerUserPermissions("com.example/weather");
    expect(apiUtils.request).toHaveBeenCalledWith(
      "/api/2.0/mlflow/permissions/mcp-servers/com.example%2Fweather/users",
      expect.objectContaining({ method: "GET" }),
    );
  });
});
