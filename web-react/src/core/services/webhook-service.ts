import { apiRequest } from "./typed-http";
import { createListFetcher } from "./paged-list";
import type {
  Webhook,
  WebhookCreateRequest,
  WebhookListResponse,
  WebhookUpdateRequest,
  WebhookTestRequest,
  WebhookTestResponse,
} from "../../shared/types/entity";

export type { WebhookListResponse };

// The contract types a webhook's `status` as a plain string; the server only ever sends the
// values `WebhookStatus` names.

/** Paginated webhooks; searched on the webhook name. */
export const fetchWebhooksPage = createListFetcher("/oidc/webhook", {
  extract: (body) => (body?.webhooks ?? []) as Webhook[],
  displayKey: (webhook) => webhook.name,
  // Without `limit` the endpoint returns MLflow's default page (100), not every webhook.
  fullListNeedsPaging: true,
});

export const createWebhook = async (
  data: WebhookCreateRequest,
): Promise<Webhook> =>
  (await apiRequest("post", "/oidc/webhook", { body: data })) as Webhook;

export const getWebhook = async (webhookId: string): Promise<Webhook> =>
  (await apiRequest("get", "/oidc/webhook/{webhook_id}", {
    path: { webhook_id: webhookId },
  })) as Webhook;

export const updateWebhook = async (
  webhookId: string,
  data: WebhookUpdateRequest,
): Promise<Webhook> =>
  (await apiRequest("put", "/oidc/webhook/{webhook_id}", {
    path: { webhook_id: webhookId },
    body: data,
  })) as Webhook;

export const deleteWebhook = async (webhookId: string) =>
  apiRequest("delete", "/oidc/webhook/{webhook_id}", {
    path: { webhook_id: webhookId },
  });

export const testWebhook = async (
  webhookId: string,
  data?: WebhookTestRequest,
): Promise<WebhookTestResponse> =>
  apiRequest("post", "/oidc/webhook/{webhook_id}/test", {
    path: { webhook_id: webhookId },
    body: data,
  });
