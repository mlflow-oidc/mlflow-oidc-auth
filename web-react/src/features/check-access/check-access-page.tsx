import { useLocation, useSearchParams } from "react-router";
import PageContainer from "../../shared/components/page/page-container";
import PageStatus from "../../shared/components/page/page-status";
import { useApi } from "../../core/hooks/use-api";
import { useUser } from "../../core/hooks/use-user";
import { useRuntimeConfig } from "../../shared/context/use-runtime-config";
import { AccessAnswer } from "./components/access-answer";
import { CheckAccessForm } from "./components/check-access-form";
import type {
  AccessQuestion,
  ResourceType,
} from "./services/effective-permission-service";
import {
  RESOURCE_KINDS,
  isResourceType,
  takesExperimentId,
  type Suggestion,
} from "./utils/resource-types";

const QUESTION_KEYS = ["user", "type", "resource", "scorer"];

const nothingToName = (): Promise<Suggestion[]> => Promise.resolve([]);

/** The question the address holds, or null when it is not one this user can ask here. */
function readQuestion(
  params: URLSearchParams,
  types: ResourceType[],
  self: string,
  isAdmin: boolean,
): AccessQuestion | null {
  const type = params.get("type");
  const resource = params.get("resource");
  const scorer = params.get("scorer");
  if (!isResourceType(type) || !types.includes(type) || !resource) return null;
  if (type === "scorer" && !scorer) return null;
  const user = params.get("user");
  const username = user?.toLowerCase() === self.toLowerCase() ? null : user;
  if (username && !isAdmin) return null;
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
  const question = currentUser
    ? readQuestion(params, types, currentUser.username, isAdmin)
    : null;
  // New for each navigation, so asking the same question again asks the server again: a permission
  // may have changed meanwhile.
  const { key: attempt } = useLocation();
  const holdsQuestion = QUESTION_KEYS.some((name) => params.has(name));
  const { data: names, isStale } = useApi(
    question && takesExperimentId(question.type)
      ? RESOURCE_KINDS.experiment.suggest
      : nothingToName,
  );

  const ask = ({ username, type, resource, scorer }: AccessQuestion) => {
    setParams({
      ...(username ? { user: username } : {}),
      type,
      resource,
      ...(scorer ? { scorer } : {}),
    });
  };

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
            question={question}
            types={types}
            self={currentUser.username}
            isAdmin={isAdmin}
            onAsk={ask}
          />
          {/* Always there, so that what appears in it is announced; only what changed is read. */}
          <div role="status" aria-atomic={false}>
            {question ? (
              <AccessAnswer
                key={attempt}
                question={question}
                self={currentUser.username}
                isAdmin={isAdmin}
                names={isStale ? [] : (names ?? [])}
              />
            ) : (
              holdsQuestion && (
                <p className="mt-6 max-w-2xl text-sm text-text-primary dark:text-text-primary-dark">
                  This link holds a question that cannot be answered here: it is
                  incomplete, asks about a resource type this server does not
                  have, or asks about another user, which only administrators
                  can do.
                </p>
              )
            )}
          </div>
        </>
      )}
    </PageContainer>
  );
}
