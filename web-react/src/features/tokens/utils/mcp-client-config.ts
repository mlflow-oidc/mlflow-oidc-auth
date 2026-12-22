/** Stands for the encoded credential until there is a token to encode. */
export const CREDENTIAL_PLACEHOLDER = "<base64 of username:token>";

/** The full address of the MCP endpoint, from its path on this host. */
export const mcpEndpointUrl = (mcpPath: string): string =>
  `${window.location.origin}${mcpPath}`;

/** `username:token` as HTTP basic authentication encodes it (UTF-8, then base64). */
export const basicCredential = (username: string, token: string): string =>
  btoa(
    String.fromCharCode(...new TextEncoder().encode(`${username}:${token}`)),
  );

/** The `mcpServers` entry most MCP clients read. */
export const mcpClientConfig = (
  mcpPath: string,
  credential: string = CREDENTIAL_PLACEHOLDER,
): string =>
  JSON.stringify(
    {
      mcpServers: {
        mlflow: {
          type: "http",
          url: mcpEndpointUrl(mcpPath),
          headers: { Authorization: `Basic ${credential}` },
        },
      },
    },
    null,
    2,
  );
