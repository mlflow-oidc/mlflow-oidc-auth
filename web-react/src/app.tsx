import React from "react";
import { Routes, Route } from "react-router";
import ProtectedRoute from "./features/auth/components/protected-route";
import RedirectIfAuth from "./features/auth/components/redirect-if-auth";
import { LoadingSpinner } from "./shared/components/loading-spinner";
import MainLayout from "./core/components/main-layout";
import ForbiddenPage from "./features/forbidden/forbidden-page";
import { useDocumentTitle } from "./core/hooks/use-document-title";

const AuthPage = React.lazy(() => import("./features/auth/auth-page"));
const AiEndpointsPage = React.lazy(
  () => import("./features/ai-gateway/ai-endpoints-page"),
);
const AiEndpointsPermissionPage = React.lazy(
  () => import("./features/ai-gateway/ai-endpoints-permission-page"),
);
const AiSecretsPage = React.lazy(
  () => import("./features/ai-gateway/ai-secrets-page"),
);
const AiSecretsPermissionPage = React.lazy(
  () => import("./features/ai-gateway/ai-secrets-permissions-page"),
);
const AiModelsPage = React.lazy(
  () => import("./features/ai-gateway/ai-models-page"),
);
const AiModelsPermissionPage = React.lazy(
  () => import("./features/ai-gateway/ai-models-permissions-page"),
);
const McpServersPage = React.lazy(
  () => import("./features/mcp-servers/mcp-servers-page"),
);
const McpServersPermissionPage = React.lazy(
  () => import("./features/mcp-servers/mcp-servers-permission-page"),
);
const SkillsPage = React.lazy(() => import("./features/skills/skills-page"));
const SkillsPermissionPage = React.lazy(
  () => import("./features/skills/skills-permission-page"),
);
const CheckAccessPage = React.lazy(
  () => import("./features/check-access/check-access-page"),
);
const ExperimentsPage = React.lazy(
  () => import("./features/experiments/experiments-page"),
);
const ExperimentPermissionsPage = React.lazy(
  () => import("./features/experiments/experiment-permissions-page"),
);
const GroupsPage = React.lazy(() => import("./features/groups/groups-page"));
const GroupPermissionsPage = React.lazy(
  () => import("./features/groups/group-permissions-page"),
);
const ModelsPage = React.lazy(() => import("./features/models/models-page"));
const ModelPermissionsPage = React.lazy(
  () => import("./features/models/model-permissions-page"),
);
const PromptsPage = React.lazy(() => import("./features/prompts/prompts-page"));
const PromptPermissionsPage = React.lazy(
  () => import("./features/prompts/prompt-permissions-page"),
);
const ServiceAccountsPage = React.lazy(
  () => import("./features/service-accounts/service-accounts-page"),
);
const ServiceAccountPermissionPage = React.lazy(
  () => import("./features/service-accounts/service-account-permission-page"),
);

const WorkspacesPage = React.lazy(
  () => import("./features/workspaces/workspaces-page"),
);
const WorkspaceDetailPage = React.lazy(
  () => import("./features/workspaces/workspace-detail-page"),
);
const WorkspaceRulesPage = React.lazy(
  () => import("./features/workspace-rules/workspace-rules-page"),
);
const IssueDetectionSchedulesPage = React.lazy(
  () =>
    import("./features/issue-detection-schedules/issue-detection-schedules-page"),
);

const TrashPage = React.lazy(() => import("./features/trash/trash-page"));
const UserPage = React.lazy(() => import("./features/user/user-page"));
const UsersPage = React.lazy(() => import("./features/users/users-page"));
const UserPermissionsPage = React.lazy(
  () => import("./features/users/user-permissions-page"),
);
const RolesPage = React.lazy(() => import("./features/roles/roles-page"));
const RolePage = React.lazy(() => import("./features/roles/role-page"));
const WebhooksPage = React.lazy(
  () => import("./features/webhooks/webhooks-page"),
);
const ScimPage = React.lazy(() => import("./features/scim/scim-page"));
const NotFoundPage = React.lazy(
  () => import("./features/not-found/not-found-page"),
);

const ProtectedLayoutRoute = ({
  children,
  isAdminRequired = false,
}: {
  children: React.ReactNode;
  isAdminRequired?: boolean;
}) => (
  <ProtectedRoute isAdminRequired={isAdminRequired}>
    <MainLayout>{children}</MainLayout>
  </ProtectedRoute>
);

export default function App() {
  useDocumentTitle();

  return (
    <Routes>
      <Route
        path="/ai-gateway/ai-endpoints"
        element={
          <ProtectedLayoutRoute>
            <AiEndpointsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/ai-gateway/ai-endpoints/:name"
        element={
          <ProtectedLayoutRoute>
            <AiEndpointsPermissionPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/mcp-servers"
        element={
          <ProtectedLayoutRoute>
            <McpServersPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/mcp-servers/:name"
        element={
          <ProtectedLayoutRoute>
            <McpServersPermissionPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/skills"
        element={
          <ProtectedLayoutRoute>
            <SkillsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/skills/:name"
        element={
          <ProtectedLayoutRoute>
            <SkillsPermissionPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/ai-gateway/secrets"
        element={
          <ProtectedLayoutRoute>
            <AiSecretsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/ai-gateway/secrets/:name"
        element={
          <ProtectedLayoutRoute>
            <AiSecretsPermissionPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/ai-gateway/models"
        element={
          <ProtectedLayoutRoute>
            <AiModelsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/ai-gateway/models/:name"
        element={
          <ProtectedLayoutRoute>
            <AiModelsPermissionPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/auth"
        element={
          <RedirectIfAuth fallback={<LoadingSpinner />}>
            <AuthPage />
          </RedirectIfAuth>
        }
      />
      <Route
        path="/check-access"
        element={
          <ProtectedLayoutRoute>
            <CheckAccessPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/experiments"
        element={
          <ProtectedLayoutRoute>
            <ExperimentsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/experiments/:experimentId"
        element={
          <ProtectedLayoutRoute>
            <ExperimentPermissionsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/groups"
        element={
          <ProtectedLayoutRoute>
            <GroupsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/groups/:groupName/roles"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <GroupPermissionsPage type="roles" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/groups/:groupName/experiments"
        element={
          <ProtectedLayoutRoute>
            <GroupPermissionsPage type="experiments" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/groups/:groupName/models"
        element={
          <ProtectedLayoutRoute>
            <GroupPermissionsPage type="models" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/groups/:groupName/prompts"
        element={
          <ProtectedLayoutRoute>
            <GroupPermissionsPage type="prompts" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/groups/:groupName/mcp-servers"
        element={
          <ProtectedLayoutRoute>
            <GroupPermissionsPage type="mcp-servers" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/groups/:groupName/skills"
        element={
          <ProtectedLayoutRoute>
            <GroupPermissionsPage type="skills" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/groups/:groupName/ai-endpoints"
        element={
          <ProtectedLayoutRoute>
            <GroupPermissionsPage type="ai-endpoints" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/groups/:groupName/ai-secrets"
        element={
          <ProtectedLayoutRoute>
            <GroupPermissionsPage type="ai-secrets" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/groups/:groupName/ai-models"
        element={
          <ProtectedLayoutRoute>
            <GroupPermissionsPage type="ai-models" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/models"
        element={
          <ProtectedLayoutRoute>
            <ModelsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/models/:modelName"
        element={
          <ProtectedLayoutRoute>
            <ModelPermissionsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/prompts"
        element={
          <ProtectedLayoutRoute>
            <PromptsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/prompts/:promptName"
        element={
          <ProtectedLayoutRoute>
            <PromptPermissionsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts"
        element={
          <ProtectedLayoutRoute>
            <ServiceAccountsPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts/:username/roles"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <ServiceAccountPermissionPage type="roles" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts/:username/experiments"
        element={
          <ProtectedLayoutRoute>
            <ServiceAccountPermissionPage type="experiments" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts/:username/models"
        element={
          <ProtectedLayoutRoute>
            <ServiceAccountPermissionPage type="models" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts/:username/prompts"
        element={
          <ProtectedLayoutRoute>
            <ServiceAccountPermissionPage type="prompts" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts/:username/mcp-servers"
        element={
          <ProtectedLayoutRoute>
            <ServiceAccountPermissionPage type="mcp-servers" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts/:username/skills"
        element={
          <ProtectedLayoutRoute>
            <ServiceAccountPermissionPage type="skills" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts/:username/ai-endpoints"
        element={
          <ProtectedLayoutRoute>
            <ServiceAccountPermissionPage type="ai-endpoints" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts/:username/ai-secrets"
        element={
          <ProtectedLayoutRoute>
            <ServiceAccountPermissionPage type="ai-secrets" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts/:username/ai-models"
        element={
          <ProtectedLayoutRoute>
            <ServiceAccountPermissionPage type="ai-models" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/service-accounts/:username/tokens"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <ServiceAccountPermissionPage type="tokens" />
          </ProtectedLayoutRoute>
        }
      />

      <Route
        path="/workspaces"
        element={
          <ProtectedLayoutRoute>
            <WorkspacesPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/workspaces/:workspaceName"
        element={
          <ProtectedLayoutRoute>
            <WorkspaceDetailPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/roles"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <RolesPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/roles/:roleId/:tab?"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <RolePage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/workspace-rules"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <WorkspaceRulesPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/issue-detection-schedules"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <IssueDetectionSchedulesPage />
          </ProtectedLayoutRoute>
        }
      />

      <Route
        path="/trash/:tab?"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <TrashPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/user/:tab?"
        element={
          <ProtectedLayoutRoute>
            <UserPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users"
        element={
          <ProtectedLayoutRoute>
            <UsersPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users/:username/roles"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <UserPermissionsPage type="roles" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users/:username/experiments"
        element={
          <ProtectedLayoutRoute>
            <UserPermissionsPage type="experiments" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users/:username/models"
        element={
          <ProtectedLayoutRoute>
            <UserPermissionsPage type="models" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users/:username/prompts"
        element={
          <ProtectedLayoutRoute>
            <UserPermissionsPage type="prompts" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users/:username/mcp-servers"
        element={
          <ProtectedLayoutRoute>
            <UserPermissionsPage type="mcp-servers" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users/:username/skills"
        element={
          <ProtectedLayoutRoute>
            <UserPermissionsPage type="skills" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users/:username/ai-endpoints"
        element={
          <ProtectedLayoutRoute>
            <UserPermissionsPage type="ai-endpoints" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users/:username/ai-secrets"
        element={
          <ProtectedLayoutRoute>
            <UserPermissionsPage type="ai-secrets" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users/:username/ai-models"
        element={
          <ProtectedLayoutRoute>
            <UserPermissionsPage type="ai-models" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/users/:username/tokens"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <UserPermissionsPage type="tokens" />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/webhooks"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <WebhooksPage />
          </ProtectedLayoutRoute>
        }
      />
      <Route
        path="/scim"
        element={
          <ProtectedLayoutRoute isAdminRequired={true}>
            <ScimPage />
          </ProtectedLayoutRoute>
        }
      />

      <Route path="/403" element={<ForbiddenPage />} />
      <Route
        path="*"
        element={
          <ProtectedLayoutRoute>
            <NotFoundPage />
          </ProtectedLayoutRoute>
        }
      />
    </Routes>
  );
}
