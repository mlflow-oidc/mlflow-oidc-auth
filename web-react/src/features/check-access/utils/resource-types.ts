import {
  fetchAllExperiments,
  fetchAllModels,
  fetchAllPrompts,
} from "../../../core/services/entity-service";
import {
  fetchAllGatewayEndpoints,
  fetchAllGatewayModels,
  fetchAllGatewaySecrets,
} from "../../../core/services/gateway-service";
import { fetchAllMcpServers } from "../../../core/services/mcp-server-service";
import { fetchAllSkills } from "../../../core/services/skill-service";
import { fetchAllWorkspaces } from "../../../core/services/workspace-service";
import type { ResourceType } from "../services/effective-permission-service";

/** A resource the form suggests: `label` is what is shown and typed, `id` what the API takes. */
export interface Suggestion {
  id: string;
  label: string;
}

interface ResourceKind {
  label: string;
  /** Where its permissions are managed; a scorer's are on its experiment. */
  route: string;
  suggest: (signal?: AbortSignal) => Promise<Suggestion[]>;
  needs?: "gateway" | "workspaces";
}

const byName = (items: { name: string }[]): Suggestion[] =>
  items.map(({ name }) => ({ id: name, label: name }));

// Two experiments of different workspaces can share a name, so the ID is always shown.
const experiments = async (signal?: AbortSignal): Promise<Suggestion[]> =>
  (await fetchAllExperiments(signal)).map(({ id, name }) => ({
    id,
    label: `${name} (ID ${id})`,
  }));

export const RESOURCE_KINDS: Record<ResourceType, ResourceKind> = {
  experiment: {
    label: "Experiment",
    route: "/experiments",
    suggest: experiments,
  },
  registered_model: {
    label: "Model",
    route: "/models",
    suggest: async (signal) => byName(await fetchAllModels(signal)),
  },
  prompt: {
    label: "Prompt",
    route: "/prompts",
    suggest: async (signal) => byName(await fetchAllPrompts(signal)),
  },
  scorer: { label: "Scorer", route: "/experiments", suggest: experiments },
  mcp_server: {
    label: "MCP server",
    route: "/mcp-servers",
    suggest: async (signal) => byName(await fetchAllMcpServers(signal)),
  },
  skill: {
    label: "Skill",
    route: "/skills",
    suggest: async (signal) => byName(await fetchAllSkills(signal)),
  },
  gateway_endpoint: {
    label: "AI endpoint",
    route: "/ai-gateway/ai-endpoints",
    suggest: async (signal) => byName(await fetchAllGatewayEndpoints(signal)),
    needs: "gateway",
  },
  gateway_secret: {
    label: "AI secret",
    route: "/ai-gateway/secrets",
    suggest: async (signal) =>
      (await fetchAllGatewaySecrets(signal)).map(({ key }) => ({
        id: key,
        label: key,
      })),
    needs: "gateway",
  },
  gateway_model_definition: {
    label: "AI model",
    route: "/ai-gateway/models",
    suggest: async (signal) => byName(await fetchAllGatewayModels(signal)),
    needs: "gateway",
  },
  workspace: {
    label: "Workspace",
    route: "/workspaces",
    suggest: async (signal) =>
      byName((await fetchAllWorkspaces(signal)).workspaces),
    needs: "workspaces",
  },
};

export const isResourceType = (value: string | null): value is ResourceType =>
  value !== null && Object.hasOwn(RESOURCE_KINDS, value);

/** Whether the API names this type by experiment ID, where a typed name would silently match nothing. */
export const takesExperimentId = (type: ResourceType): boolean =>
  type === "experiment" || type === "scorer";

/**
 * The ID the typed text stands for: a suggestion's, an experiment's by its bare name when only one
 * has it, or the text itself. Null when it cannot be an ID of this type.
 */
export function resolveResource(
  type: ResourceType,
  text: string,
  suggestions: Suggestion[],
): string | null {
  const typed = text.trim();
  if (!typed) return null;
  const listed = suggestions.find((s) => s.label === typed || s.id === typed);
  if (listed) return listed.id;
  if (!takesExperimentId(type)) return typed;
  const named = suggestions.filter((s) => s.label === `${typed} (ID ${s.id})`);
  if (named.length === 1) return named[0].id;
  return /^\d+$/.test(typed) ? typed : null;
}
