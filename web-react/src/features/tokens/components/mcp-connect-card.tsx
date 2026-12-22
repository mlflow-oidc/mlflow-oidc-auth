import { useEffect, useRef, useState } from "react";
import { faCopy } from "@fortawesome/free-solid-svg-icons";
import { Button } from "../../../shared/components/button";
import { useRuntimeConfig } from "../../../shared/context/use-runtime-config";
import { mcpClientConfig, mcpEndpointUrl } from "../utils/mcp-client-config";

type CopyState = "idle" | "copied" | "failed";

/** How to connect an AI assistant to MLflow. Renders nothing where the server has no MCP endpoint. */
export function McpConnectCard() {
  const { mcp_path: mcpPath, workspaces_enabled: workspacesEnabled } =
    useRuntimeConfig();
  const [copyState, setCopyState] = useState<CopyState>("idle");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  if (!mcpPath) return null;
  const url = mcpEndpointUrl(mcpPath);

  const handleCopy = () => {
    if (timer.current) clearTimeout(timer.current);
    if (!navigator.clipboard?.writeText) {
      setCopyState("failed");
      return;
    }
    navigator.clipboard.writeText(url).then(
      () => {
        setCopyState("copied");
        timer.current = setTimeout(() => setCopyState("idle"), 2000);
      },
      () => setCopyState("failed"),
    );
  };

  return (
    <section
      aria-labelledby="mcp-connect-title"
      className="mt-2 mb-4 max-w-3xl rounded border p-4 text-sm border-btn-secondary-border dark:border-btn-secondary-border-dark text-text-primary dark:text-text-primary-dark"
    >
      <h2 id="mcp-connect-title" className="text-base font-semibold">
        Use MLflow from an AI assistant
      </h2>
      <p className="mt-1">
        An assistant that supports MCP can search experiments, runs and traces
        for you and, unless this server is read-only for assistants, change
        them. It can never do more than you can.
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <span className="font-medium">Address</span>
        <code className="font-mono break-all text-ui-text dark:text-ui-text-dark">
          {url}
        </code>
        <Button
          onClick={handleCopy}
          title="Copy address"
          aria-label="Copy address"
          variant="ghost"
          icon={faCopy}
        />
        <span role="status" aria-live="polite">
          {copyState === "copied" && "Copied."}
          {copyState === "failed" && "Could not copy. Select the address."}
        </span>
      </div>
      <p className="mt-2">
        Create a token below, then choose{" "}
        <span className="font-medium">Copy assistant configuration</span> in the
        same dialog. Use a separate token for each assistant, so that you can
        delete one without affecting the others.
      </p>
      <details className="mt-2">
        <summary className="cursor-pointer font-medium">
          Configuration format
        </summary>
        <pre className="mt-2 overflow-x-auto rounded p-3 font-mono text-xs bg-ui-secondary-bg dark:bg-ui-secondary-bg-dark text-ui-text dark:text-ui-text-dark">
          {mcpClientConfig(mcpPath)}
        </pre>
        <p className="mt-2">
          Claude Code and Cursor read this as it is. In VS Code, rename{" "}
          <code className="font-mono">mcpServers</code> to{" "}
          <code className="font-mono">servers</code>.
        </p>
        {workspacesEnabled && (
          <p className="mt-2">
            To work in one workspace, add the header{" "}
            <code className="font-mono">X-MLFLOW-WORKSPACE</code> with its name.
          </p>
        )}
      </details>
    </section>
  );
}
