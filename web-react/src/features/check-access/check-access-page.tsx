import { useSearchParams } from "react-router";
import PageContainer from "../../shared/components/page/page-container";
import PageStatus from "../../shared/components/page/page-status";
import { useUser } from "../../core/hooks/use-user";
import { useRuntimeConfig } from "../../shared/context/use-runtime-config";
import { AccessAnswer } from "./components/access-answer";
import { CheckAccessForm } from "./components/check-access-form";
import type {
  AccessQuestion,
  ResourceType,
} from "./services/effective-permission-service";
import { RESOURCE_KINDS, isResourceType } from "./utils/resource-types";

/** The question the address holds, or null when it is incomplete. */
function readQuestion(
  params: URLSearchParams,
  types: ResourceType[],
): AccessQuestion | null {
  const type = params.get("type");
  const resource = params.get("resource");
  const scorer = params.get("scorer");
  if (!isResourceType(type) || !types.includes(type) || !resource) return null;
  if (type === "scorer" && !scorer) return null;
  const username = params.get("user");
  return {
    type,
    resource,
    ...(type === "scorer" && scorer ? { scorer } : {}),
    ...(username ? { username } : {}),
  };
}

/** What a user may do on one resource, and why. The address holds the question, so it can be shared. */
export default function CheckAccessPage() {
  const [params, setParams] = useSearchParams();
  const { currentUser, isLoading, error, refresh } = useUser();
  const { gen_ai_gateway_enabled: gateway, workspaces_enabled: workspaces } =
    useRuntimeConfig();
  const enabled = { gateway, workspaces };
  const types = (Object.keys(RESOURCE_KINDS) as ResourceType[]).filter(
    (type) => {
      const { needs } = RESOURCE_KINDS[type];
      return !needs || enabled[needs];
    },
  );
  const isAdmin = currentUser?.is_admin ?? false;
  const question = readQuestion(params, types);

  const ask = ({ username, type, resource, scorer }: AccessQuestion) =>
    setParams({
      ...(username ? { user: username } : {}),
      type,
      resource,
      ...(scorer ? { scorer } : {}),
    });

  return (
    <PageContainer title={isAdmin ? "Check access" : "Check my access"}>
      {!currentUser ? (
        <PageStatus isLoading={isLoading} error={error} onRetry={refresh} />
      ) : (
        <>
          <p className="mb-4 max-w-2xl text-sm text-text-primary dark:text-text-primary-dark">
            {isAdmin
              ? "See what a user may do on a resource, and which permission decides it."
              : "See what you may do on a resource, and which permission decides it."}
          </p>
          <CheckAccessForm
            // The form starts from the address, also after Back or a followed link.
            key={params.toString()}
            question={question}
            types={types}
            self={currentUser.username}
            isAdmin={isAdmin}
            onAsk={ask}
          />
          {question && (
            <AccessAnswer
              question={question}
              self={currentUser.username}
              isAdmin={isAdmin}
            />
          )}
        </>
      )}
    </PageContainer>
  );
}
