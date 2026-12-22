import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { McpConnectCard } from "./mcp-connect-card";

const config = vi.hoisted(
  (): {
    mcp_path: string | null | undefined;
    workspaces_enabled: boolean;
  } => ({ mcp_path: "/ml/mcp", workspaces_enabled: false }),
);
vi.mock("../../../shared/context/use-runtime-config", () => ({
  useRuntimeConfig: () => config,
}));

const setClipboard = (value: unknown) =>
  Object.defineProperty(navigator, "clipboard", { value, configurable: true });

describe("McpConnectCard", () => {
  beforeEach(() => {
    config.mcp_path = "/ml/mcp";
    config.workspaces_enabled = false;
  });

  it.each([null, undefined])(
    "shows nothing when the endpoint is not served (%s)",
    (path) => {
      config.mcp_path = path;
      const { container } = render(<McpConnectCard />);
      expect(container).toBeEmptyDOMElement();
    },
  );

  it("copies the address, static prefix included", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setClipboard({ writeText });
    render(<McpConnectCard />);
    fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
    expect(await screen.findByText("Copied.")).toBeInTheDocument();
    expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/ml/mcp`);
  });

  it("says so when it cannot copy", async () => {
    setClipboard(undefined);
    render(<McpConnectCard />);
    fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
    expect(await screen.findByText(/Could not copy/)).toBeInTheDocument();
  });

  it("mentions the workspace header only with workspaces on", () => {
    const { rerender } = render(<McpConnectCard />);
    expect(screen.queryByText("X-MLFLOW-WORKSPACE")).toBeNull();
    config.workspaces_enabled = true;
    rerender(<McpConnectCard />);
    expect(screen.getByText("X-MLFLOW-WORKSPACE")).toBeInTheDocument();
  });
});
