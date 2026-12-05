import { describe, it, expect, vi, beforeEach } from "vitest";
import * as entity from "./entity-service";
import * as gateway from "./gateway-service";
import * as mcp_server from "./mcp-server-service";
import * as skill from "./skill-service";
import * as trash from "./trash-service";
import * as webhook from "./webhook-service";
import * as user from "./user-service";
import * as workspaceRule from "./workspace-rule-service";
import * as issueSchedule from "./issue-detection-schedule-service";
import * as serviceAccountSource from "../../features/service-accounts/services/service-account-source-service";
import * as scimToken from "../../features/scim/services/scim-token-service";
import * as scimActivity from "../../features/scim/services/scim-activity-service";
import * as userToken from "../../features/tokens/services/user-token-service";
import * as userSession from "../../features/users/services/user-session-service";
import * as userIdentity from "../../features/users/services/user-identity-service";
import { _resetReauthForTests } from "./http";

// Every call a service makes, as the browser would send it: the URL (path parameters encoded,
// query included), the method and the body. This is what pins each service to its contract path;
// the types alone cannot say a path parameter ends up in the right place.

vi.mock("../../shared/context/active-workspace", () => ({
  getActiveWorkspace: vi.fn(() => null),
}));
vi.mock("../../shared/services/runtime-config", () => ({
  getRuntimeConfig: vi.fn(() =>
    Promise.resolve({
      basePath: "",
      uiPath: "/oidc/ui",
      provider: "",
      authenticated: true,
      gen_ai_gateway_enabled: false,
      workspaces_enabled: false,
    }),
  ),
}));

globalThis.fetch = vi.fn<typeof fetch>();

const emptyList = () =>
  ({
    ok: true,
    status: 200,
    statusText: "",
    headers: new Headers({ "content-type": "application/json" }),
    json: () => Promise.resolve([]),
    text: () => Promise.resolve("[]"),
  }) as Response;

/** Run `call` and return the one request it made. */
async function sent(call: () => Promise<unknown>) {
  vi.mocked(fetch).mockClear();
  await call();
  expect(fetch).toHaveBeenCalledTimes(1);
  const [url, init] = vi.mocked(fetch).mock.calls[0];
  return {
    url: url as string,
    method: init?.method,
    body: init?.body as string | undefined,
  };
}

type Case = [name: string, call: () => Promise<unknown>, url: string];
type MutatingCase = [
  name: string,
  call: () => Promise<unknown>,
  method: string,
  url: string,
  body?: unknown,
];

describe("service URLs", () => {
  beforeEach(() => {
    vi.mocked(fetch).mockReset();
    vi.mocked(fetch).mockImplementation(() => Promise.resolve(emptyList()));
    _resetReauthForTests();
  });

  describe("permission and list fetchers (GET)", () => {
    const getCases: Case[] = [
      [
        "fetchExperimentUserPermissions",
        () => entity.fetchExperimentUserPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/experiments/a%20b%2Fc/users",
      ],
      [
        "fetchUserExperimentPermissions",
        () => entity.fetchUserExperimentPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/experiments",
      ],
      [
        "fetchUserRegisteredModelPermissions",
        () => entity.fetchUserRegisteredModelPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/registered-models",
      ],
      [
        "fetchUserPromptPermissions",
        () => entity.fetchUserPromptPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/prompts",
      ],
      [
        "fetchUserExperimentPatternPermissions",
        () => entity.fetchUserExperimentPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/experiment-patterns",
      ],
      [
        "fetchUserModelPatternPermissions",
        () => entity.fetchUserModelPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/registered-models-patterns",
      ],
      [
        "fetchUserPromptPatternPermissions",
        () => entity.fetchUserPromptPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/prompts-patterns",
      ],
      [
        "fetchModelUserPermissions",
        () => entity.fetchModelUserPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/registered-models/a%20b%2Fc/users",
      ],
      [
        "fetchPromptUserPermissions",
        () => entity.fetchPromptUserPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/prompts/a%20b%2Fc/users",
      ],
      [
        "fetchGroupExperimentPermissions",
        () => entity.fetchGroupExperimentPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/experiments",
      ],
      [
        "fetchGroupRegisteredModelPermissions",
        () => entity.fetchGroupRegisteredModelPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/registered-models",
      ],
      [
        "fetchGroupPromptPermissions",
        () => entity.fetchGroupPromptPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/prompts",
      ],
      [
        "fetchExperimentGroupPermissions",
        () => entity.fetchExperimentGroupPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/experiments/a%20b%2Fc/groups",
      ],
      [
        "fetchModelGroupPermissions",
        () => entity.fetchModelGroupPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/registered-models/a%20b%2Fc/groups",
      ],
      [
        "fetchPromptGroupPermissions",
        () => entity.fetchPromptGroupPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/prompts/a%20b%2Fc/groups",
      ],
      [
        "fetchGroupExperimentPatternPermissions",
        () => entity.fetchGroupExperimentPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/experiment-patterns",
      ],
      [
        "fetchGroupModelPatternPermissions",
        () => entity.fetchGroupModelPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/registered-models-patterns",
      ],
      [
        "fetchGroupPromptPatternPermissions",
        () => entity.fetchGroupPromptPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/prompts-patterns",
      ],
      [
        "fetchAllGroups",
        () => entity.fetchAllGroups(),
        "/api/2.0/mlflow/permissions/groups",
      ],
      [
        "fetchAllGroupDetails",
        () => entity.fetchAllGroupDetails(),
        "/api/2.0/mlflow/permissions/groups/details",
      ],
      [
        "fetchAllExperiments",
        () => entity.fetchAllExperiments(),
        "/api/2.0/mlflow/permissions/experiments",
      ],
      [
        "fetchAllModels",
        () => entity.fetchAllModels(),
        "/api/2.0/mlflow/permissions/registered-models",
      ],
      [
        "fetchAllPrompts",
        () => entity.fetchAllPrompts(),
        "/api/2.0/mlflow/permissions/prompts",
      ],
      [
        "fetchUserGatewayEndpointPermissions",
        () => gateway.fetchUserGatewayEndpointPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/gateways/endpoints",
      ],
      [
        "fetchUserGatewaySecretPermissions",
        () => gateway.fetchUserGatewaySecretPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/gateways/secrets",
      ],
      [
        "fetchUserGatewayModelPermissions",
        () => gateway.fetchUserGatewayModelPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/gateways/model-definitions",
      ],
      [
        "fetchUserGatewayEndpointPatternPermissions",
        () => gateway.fetchUserGatewayEndpointPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/gateways/endpoints-patterns",
      ],
      [
        "fetchUserGatewaySecretPatternPermissions",
        () => gateway.fetchUserGatewaySecretPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/gateways/secrets-patterns",
      ],
      [
        "fetchUserGatewayModelPatternPermissions",
        () => gateway.fetchUserGatewayModelPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/gateways/model-definitions-patterns",
      ],
      [
        "fetchGroupGatewayEndpointPermissions",
        () => gateway.fetchGroupGatewayEndpointPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/gateways/endpoints",
      ],
      [
        "fetchGroupGatewaySecretPermissions",
        () => gateway.fetchGroupGatewaySecretPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/gateways/secrets",
      ],
      [
        "fetchGroupGatewayModelPermissions",
        () => gateway.fetchGroupGatewayModelPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/gateways/model-definitions",
      ],
      [
        "fetchGroupGatewayEndpointPatternPermissions",
        () => gateway.fetchGroupGatewayEndpointPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/gateways/endpoints-patterns",
      ],
      [
        "fetchGroupGatewaySecretPatternPermissions",
        () => gateway.fetchGroupGatewaySecretPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/gateways/secrets-patterns",
      ],
      [
        "fetchGroupGatewayModelPatternPermissions",
        () => gateway.fetchGroupGatewayModelPatternPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/gateways/model-definitions-patterns",
      ],
      [
        "fetchGatewayEndpointUserPermissions",
        () => gateway.fetchGatewayEndpointUserPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/gateways/endpoints/a%20b%2Fc/users",
      ],
      [
        "fetchGatewaySecretUserPermissions",
        () => gateway.fetchGatewaySecretUserPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/gateways/secrets/a%20b%2Fc/users",
      ],
      [
        "fetchGatewayModelUserPermissions",
        () => gateway.fetchGatewayModelUserPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/gateways/model-definitions/a%20b%2Fc/users",
      ],
      [
        "fetchGatewayEndpointGroupPermissions",
        () => gateway.fetchGatewayEndpointGroupPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/gateways/endpoints/a%20b%2Fc/groups",
      ],
      [
        "fetchGatewaySecretGroupPermissions",
        () => gateway.fetchGatewaySecretGroupPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/gateways/secrets/a%20b%2Fc/groups",
      ],
      [
        "fetchGatewayModelGroupPermissions",
        () => gateway.fetchGatewayModelGroupPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/gateways/model-definitions/a%20b%2Fc/groups",
      ],
      [
        "fetchAllGatewayEndpoints",
        () => gateway.fetchAllGatewayEndpoints(),
        "/api/2.0/mlflow/permissions/gateways/endpoints",
      ],
      [
        "fetchAllGatewaySecrets",
        () => gateway.fetchAllGatewaySecrets(),
        "/api/2.0/mlflow/permissions/gateways/secrets",
      ],
      [
        "fetchAllGatewayModels",
        () => gateway.fetchAllGatewayModels(),
        "/api/2.0/mlflow/permissions/gateways/model-definitions",
      ],
      [
        "fetchMcpServerUserPermissions",
        () => mcp_server.fetchMcpServerUserPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/mcp-servers/a%20b%2Fc/users",
      ],
      [
        "fetchMcpServerGroupPermissions",
        () => mcp_server.fetchMcpServerGroupPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/mcp-servers/a%20b%2Fc/groups",
      ],
      [
        "fetchUserMcpServerPermissions",
        () => mcp_server.fetchUserMcpServerPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/mcp-servers",
      ],
      [
        "fetchGroupMcpServerPermissions",
        () => mcp_server.fetchGroupMcpServerPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/mcp-servers",
      ],
      [
        "fetchAllMcpServers",
        () => mcp_server.fetchAllMcpServers(),
        "/api/2.0/mlflow/permissions/mcp-servers",
      ],
      [
        "fetchSkillUserPermissions",
        () => skill.fetchSkillUserPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/skills/a%20b%2Fc/users",
      ],
      [
        "fetchSkillGroupPermissions",
        () => skill.fetchSkillGroupPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/skills/a%20b%2Fc/groups",
      ],
      [
        "fetchUserSkillPermissions",
        () => skill.fetchUserSkillPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/users/a%20b%2Fc/skills",
      ],
      [
        "fetchGroupSkillPermissions",
        () => skill.fetchGroupSkillPermissions("a b/c"),
        "/api/2.0/mlflow/permissions/groups/a%20b%2Fc/skills",
      ],
      [
        "fetchAllSkills",
        () => skill.fetchAllSkills(),
        "/api/2.0/mlflow/permissions/skills",
      ],
    ];

    it.each(getCases)("%s", async (_name, call, url) => {
      expect(await sent(call)).toMatchObject({ method: "GET", url });
    });
  });

  describe("paged list fetchers", () => {
    const pageCases: [
      string,
      (query: {
        limit?: number;
        offset?: number;
        search?: string;
      }) => Promise<unknown>,
      string,
    ][] = [
      [
        "fetchGroupsPage",
        entity.fetchGroupsPage,
        "/api/2.0/mlflow/permissions/groups",
      ],
      [
        "fetchGroupDetailsPage",
        entity.fetchGroupDetailsPage,
        "/api/2.0/mlflow/permissions/groups/details",
      ],
      [
        "fetchExperimentsPage",
        entity.fetchExperimentsPage,
        "/api/2.0/mlflow/permissions/experiments",
      ],
      [
        "fetchModelsPage",
        entity.fetchModelsPage,
        "/api/2.0/mlflow/permissions/registered-models",
      ],
      [
        "fetchPromptsPage",
        entity.fetchPromptsPage,
        "/api/2.0/mlflow/permissions/prompts",
      ],
      [
        "fetchGatewayEndpointsPage",
        gateway.fetchGatewayEndpointsPage,
        "/api/2.0/mlflow/permissions/gateways/endpoints",
      ],
      [
        "fetchGatewaySecretsPage",
        gateway.fetchGatewaySecretsPage,
        "/api/2.0/mlflow/permissions/gateways/secrets",
      ],
      [
        "fetchGatewayModelsPage",
        gateway.fetchGatewayModelsPage,
        "/api/2.0/mlflow/permissions/gateways/model-definitions",
      ],
      [
        "fetchMcpServersPage",
        mcp_server.fetchMcpServersPage,
        "/api/2.0/mlflow/permissions/mcp-servers",
      ],
      [
        "fetchSkillsPage",
        skill.fetchSkillsPage,
        "/api/2.0/mlflow/permissions/skills",
      ],
      [
        "fetchDeletedExperimentsPage",
        trash.fetchDeletedExperimentsPage,
        "/oidc/trash/experiments",
      ],
      ["fetchDeletedRunsPage", trash.fetchDeletedRunsPage, "/oidc/trash/runs"],
      ["fetchWebhooksPage", webhook.fetchWebhooksPage, "/oidc/webhook"],
      [
        "fetchScimTokensPage",
        scimToken.fetchScimTokensPage,
        "/api/2.0/mlflow/scim/tokens",
      ],
      ["fetchUsersPage", user.fetchUsersPage, "/api/2.0/mlflow/users"],
    ];

    it.each(pageCases)("%s", async (_name, fetchPage, url) => {
      const request = await sent(() =>
        fetchPage({ limit: 2, offset: 4, search: "x y" }),
      );
      expect(request).toMatchObject({
        method: "GET",
        url: `${url}?limit=2&offset=4&search=x+y`,
      });
    });
  });

  describe("other calls", () => {
    const cases: MutatingCase[] = [
      [
        "createGroup",
        () => entity.createGroup("data team"),
        "POST",
        "/api/2.0/mlflow/permissions/groups",
        { group_name: "data team" },
      ],
      [
        "fetchIssueDetectionSchedules",
        () => issueSchedule.fetchIssueDetectionSchedules(),
        "GET",
        "/api/3.0/mlflow/issue-detection-schedules",
      ],
      [
        "checkIssueDetectionSchedules",
        () => issueSchedule.checkIssueDetectionSchedules(),
        "POST",
        "/api/3.0/mlflow/issue-detection-schedules/check",
      ],
      [
        "fetchWorkspaceRules",
        () => workspaceRule.fetchWorkspaceRules(),
        "GET",
        "/api/3.0/mlflow/workspace-rules",
      ],
      [
        "createWorkspaceRule",
        () =>
          workspaceRule.createWorkspaceRule({
            name: "r",
            pattern: "^a",
            permission: "READ",
            mode: "report",
            enabled: true,
          }),
        "POST",
        "/api/3.0/mlflow/workspace-rules",
        {
          name: "r",
          pattern: "^a",
          permission: "READ",
          mode: "report",
          enabled: true,
        },
      ],
      [
        "updateWorkspaceRule",
        () => workspaceRule.updateWorkspaceRule(7, { enabled: false }),
        "PATCH",
        "/api/3.0/mlflow/workspace-rules/7",
        { enabled: false },
      ],
      [
        "deleteWorkspaceRule",
        () => workspaceRule.deleteWorkspaceRule(7),
        "DELETE",
        "/api/3.0/mlflow/workspace-rules/7",
      ],
      [
        "previewWorkspaceRule",
        () => workspaceRule.previewWorkspaceRule(7),
        "GET",
        "/api/3.0/mlflow/workspace-rules/7/preview",
      ],
      [
        "previewUnsavedWorkspaceRule",
        () =>
          workspaceRule.previewUnsavedWorkspaceRule({
            pattern: "^a",
            permission: "READ",
            rule_id: 7,
          }),
        "POST",
        "/api/3.0/mlflow/workspace-rules/preview",
        { pattern: "^a", permission: "READ", rule_id: 7 },
      ],
      [
        "createWebhook",
        () =>
          webhook.createWebhook({ name: "w", url: "https://x", events: [] }),
        "POST",
        "/oidc/webhook",
        { name: "w", url: "https://x", events: [] },
      ],
      [
        "getWebhook",
        () => webhook.getWebhook("a/b"),
        "GET",
        "/oidc/webhook/a%2Fb",
      ],
      [
        "updateWebhook",
        () => webhook.updateWebhook("a/b", { status: "DISABLED" }),
        "PUT",
        "/oidc/webhook/a%2Fb",
        { status: "DISABLED" },
      ],
      [
        "deleteWebhook",
        () => webhook.deleteWebhook("a/b"),
        "DELETE",
        "/oidc/webhook/a%2Fb",
      ],
      [
        "testWebhook",
        () => webhook.testWebhook("a/b", { event_type: "ping" }),
        "POST",
        "/oidc/webhook/a%2Fb/test",
        { event_type: "ping" },
      ],
      [
        "cleanupTrash",
        () => trash.cleanupTrash({ older_than: "7d", run_ids: "r1,r2" }),
        "POST",
        "/oidc/trash/cleanup?older_than=7d&run_ids=r1%2Cr2",
      ],
      [
        "restoreExperiment",
        () => trash.restoreExperiment("e/1"),
        "POST",
        "/oidc/trash/experiments/e%2F1/restore",
      ],
      [
        "restoreRun",
        () => trash.restoreRun("r/1"),
        "POST",
        "/oidc/trash/runs/r%2F1/restore",
      ],
      [
        "fetchServiceAccountSources",
        () => serviceAccountSource.fetchServiceAccountSources(),
        "GET",
        "/api/2.0/mlflow/users/service-account-sources",
      ],
      [
        "setServiceAccountSource",
        () =>
          serviceAccountSource.setServiceAccountSource(
            "ci bot",
            "github",
            "repo:o/a",
          ),
        "PUT",
        "/api/2.0/mlflow/users/ci%20bot/service-account-source",
        { source: "github", subject: "repo:o/a" },
      ],
      [
        "setServiceAccountSource without a subject",
        () =>
          serviceAccountSource.setServiceAccountSource("ci bot", "internal"),
        "PUT",
        "/api/2.0/mlflow/users/ci%20bot/service-account-source",
        { source: "internal" },
      ],
      [
        "createScimToken",
        () => scimToken.createScimToken({ name: "Entra" }),
        "POST",
        "/api/2.0/mlflow/scim/tokens",
        { name: "Entra" },
      ],
      [
        "rotateScimToken",
        () => scimToken.rotateScimToken(5),
        "POST",
        "/api/2.0/mlflow/scim/tokens/5/rotate",
      ],
      [
        "revokeScimToken",
        () => scimToken.revokeScimToken(5),
        "DELETE",
        "/api/2.0/mlflow/scim/tokens/5",
      ],
      [
        "fetchScimStatus",
        () => scimActivity.fetchScimStatus(),
        "GET",
        "/api/2.0/mlflow/scim/status",
      ],
      [
        "fetchScimActivity",
        () =>
          scimActivity.fetchScimActivity({
            limit: 50,
            before: 10,
            outcome: "client_error",
            token_id: 3,
          }),
        "GET",
        "/api/2.0/mlflow/scim/activity?limit=50&before=10&outcome=client_error&token_id=3",
      ],
      [
        "fetchScimActivity without a query",
        () => scimActivity.fetchScimActivity(),
        "GET",
        "/api/2.0/mlflow/scim/activity",
      ],
      [
        "createUserToken (self)",
        () =>
          userToken.createUserToken(undefined, {
            name: "ci",
            expiration: "2027-01-01T00:00:00Z",
          }),
        "POST",
        "/api/2.0/mlflow/users/current/tokens",
        { name: "ci", expiration: "2027-01-01T00:00:00Z" },
      ],
      [
        "createUserToken (admin)",
        () =>
          userToken.createUserToken("bob smith", {
            name: "ci",
            expiration: "2027-01-01T00:00:00Z",
          }),
        "POST",
        "/api/2.0/mlflow/users/bob%20smith/tokens",
        { name: "ci", expiration: "2027-01-01T00:00:00Z" },
      ],
      [
        "deleteUserToken (self)",
        () => userToken.deleteUserToken(undefined, 7),
        "DELETE",
        "/api/2.0/mlflow/users/current/tokens/7",
      ],
      [
        "deleteUserToken (admin)",
        () => userToken.deleteUserToken("bob smith", 7),
        "DELETE",
        "/api/2.0/mlflow/users/bob%20smith/tokens/7",
      ],
      [
        "revokeAllUserTokens",
        () => userToken.revokeAllUserTokens("bob smith"),
        "DELETE",
        "/api/2.0/mlflow/users/bob%20smith/tokens",
      ],
      [
        "listUserTokensPage (self)",
        () =>
          userToken.listUserTokensPage(undefined, {
            limit: 5,
            offset: 0,
            search: "ci",
          }),
        "GET",
        "/api/2.0/mlflow/users/current/tokens?limit=5&offset=0&search=ci",
      ],
      [
        "listUserTokensPage (admin)",
        () =>
          userToken.listUserTokensPage("bob smith", { limit: 5, offset: 0 }),
        "GET",
        "/api/2.0/mlflow/users/bob%20smith/tokens?limit=5&offset=0",
      ],
      [
        "listUserSessions",
        () => userSession.listUserSessions("bob@x.com"),
        "GET",
        "/api/2.0/mlflow/users/bob%40x.com/sessions",
      ],
      [
        "revokeUserSession",
        () => userSession.revokeUserSession("bob@x.com", 7),
        "DELETE",
        "/api/2.0/mlflow/users/bob%40x.com/sessions/7",
      ],
      [
        "revokeAllUserSessions",
        () => userSession.revokeAllUserSessions("bob@x.com"),
        "DELETE",
        "/api/2.0/mlflow/users/bob%40x.com/sessions",
      ],
      [
        "listUserIdentities",
        () => userIdentity.listUserIdentities("ci bot"),
        "GET",
        "/api/2.0/mlflow/users/ci%20bot/identities",
      ],
      [
        "unbindUserIdentity",
        () =>
          userIdentity.unbindUserIdentity("ci bot", {
            provider_id: "gh",
            subject: "repo:o/a",
          }),
        "DELETE",
        "/api/2.0/mlflow/users/ci%20bot/identities?provider_id=gh&subject=repo%3Ao%2Fa",
      ],
    ];

    it.each(cases)("%s", async (_name, call, method, url, body) => {
      const request = await sent(call);
      expect(request).toMatchObject({ method, url });
      if (body === undefined) expect(request.body).toBeUndefined();
      else expect(JSON.parse(request.body ?? "null")).toEqual(body);
    });
  });
});
