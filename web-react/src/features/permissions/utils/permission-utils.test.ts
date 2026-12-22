import { beforeEach, describe, it, expect, vi } from "vitest";
import { patternWorkspaceLabel, requestPermission } from "./permission-utils";
import type { PermissionType } from "../../../shared/types/entity";

const { request } = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock("../../../core/services/api-utils", () => ({
  request,
  requestWithStatus: vi.fn(),
  requestWithHeaders: vi.fn(),
}));

const lastCall = () => {
  const [url, init] = request.mock.calls.at(-1) as [
    string,
    { method: string; body?: string },
  ];
  return { url, method: init.method, body: init.body };
};

const GRANT_SEGMENTS: Record<PermissionType, string> = {
  experiments: "experiments",
  models: "registered-models",
  prompts: "prompts",
  "ai-endpoints": "gateways/endpoints",
  "ai-secrets": "gateways/secrets",
  "ai-models": "gateways/model-definitions",
  "mcp-servers": "mcp-servers",
  skills: "skills",
};

const PATTERN_SEGMENTS: Partial<Record<PermissionType, string>> = {
  experiments: "experiment-patterns",
  models: "registered-models-patterns",
  prompts: "prompts-patterns",
  "ai-endpoints": "gateways/endpoints-patterns",
  "ai-secrets": "gateways/secrets-patterns",
  "ai-models": "gateways/model-definitions-patterns",
};

const BASE = "/api/2.0/mlflow/permissions";
const types = Object.keys(GRANT_SEGMENTS) as PermissionType[];
const kinds = [
  ["user", "users"],
  ["group", "groups"],
] as const;

describe("requestPermission", () => {
  beforeEach(() => {
    request.mockReset();
    request.mockResolvedValue({});
  });

  describe.each(types)("grants on %s", (type) => {
    it.each(kinds)("posts, patches and deletes for a %s", async (kind, seg) => {
      const target = {
        entityKind: kind,
        entityName: "ent",
        type,
        identifier: "res",
      };
      const url = `${BASE}/${seg}/ent/${GRANT_SEGMENTS[type]}/res`;

      await requestPermission(target, "post", { permission: "READ" });
      expect(lastCall()).toEqual({
        url,
        method: "POST",
        body: JSON.stringify({ permission: "READ" }),
      });

      await requestPermission(target, "patch", { permission: "EDIT" });
      expect(lastCall()).toEqual({
        url,
        method: "PATCH",
        body: JSON.stringify({ permission: "EDIT" }),
      });

      await requestPermission(target, "delete");
      expect(lastCall()).toEqual({ url, method: "DELETE", body: undefined });
    });
  });

  describe.each(Object.keys(PATTERN_SEGMENTS) as PermissionType[])(
    "regex rules on %s",
    (type) => {
      it.each(kinds)(
        "creates, changes and removes for a %s",
        async (kind, seg) => {
          const base = `${BASE}/${seg}/ent/${PATTERN_SEGMENTS[type]}`;
          const rule = {
            regex: "^a.*",
            priority: 3,
            permission: "MANAGE",
          } as const;
          const target = {
            entityKind: kind,
            entityName: "ent",
            type,
            isPattern: true,
          } as const;

          await requestPermission(target, "post", rule);
          expect(lastCall()).toEqual({
            url: base,
            method: "POST",
            body: JSON.stringify(rule),
          });

          await requestPermission(
            { ...target, identifier: "7" },
            "patch",
            rule,
          );
          expect(lastCall()).toEqual({
            url: `${base}/7`,
            method: "PATCH",
            body: JSON.stringify(rule),
          });

          await requestPermission({ ...target, identifier: "7" }, "delete");
          expect(lastCall()).toEqual({
            url: `${base}/7`,
            method: "DELETE",
            body: undefined,
          });
        },
      );
    },
  );

  it("rejects an empty identifier before sending anything", async () => {
    await expect(
      requestPermission(
        {
          entityKind: "user",
          entityName: "e",
          type: "experiments",
          identifier: "",
        },
        "delete",
      ),
    ).rejects.toThrow("identifier must not be empty");
    await expect(
      requestPermission(
        {
          entityKind: "user",
          entityName: "e",
          type: "experiments",
          isPattern: true,
          identifier: "",
        },
        "delete",
      ),
    ).rejects.toThrow("identifier must not be empty");
    expect(request).not.toHaveBeenCalled();
  });

  // The contract types a regex rule's `id` as a string on the user routes of these three types
  // and as an integer on every other route.
  describe.each(Object.keys(PATTERN_SEGMENTS) as PermissionType[])(
    "the id of a %s regex rule",
    (type) => {
      it.each(kinds)(
        "is checked as the contract types it for a %s",
        async (kind, seg) => {
          const stringId =
            kind === "user" &&
            ["experiments", "models", "prompts"].includes(type);
          const target = {
            entityKind: kind,
            entityName: "e",
            type,
            isPattern: true,
            identifier: "7",
          } as const;
          await requestPermission(target, "delete");
          expect(lastCall().url).toBe(
            `${BASE}/${seg}/e/${PATTERN_SEGMENTS[type]}/7`,
          );
          const odd = { ...target, identifier: "a b" };
          if (stringId) {
            await requestPermission(odd, "delete");
            expect(lastCall().url).toBe(
              `${BASE}/${seg}/e/${PATTERN_SEGMENTS[type]}/a%20b`,
            );
          } else {
            await expect(requestPermission(odd, "delete")).rejects.toThrow(
              "Invalid regex rule id",
            );
          }
        },
      );
    },
  );

  it("encodes slashes in the entity and the resource", async () => {
    await requestPermission(
      {
        entityKind: "user",
        entityName: "a/b",
        type: "mcp-servers",
        identifier: "com.example/weather",
      },
      "delete",
    );
    expect(lastCall().url).toBe(
      `${BASE}/users/a%2Fb/mcp-servers/com.example%2Fweather`,
    );
  });

  it.each(["mcp-servers", "skills"] as const)(
    "refuses regex rules on %s: there is no pattern API",
    async (type) => {
      await expect(
        requestPermission(
          { entityKind: "user", entityName: "ent", type, isPattern: true },
          "post",
          { regex: "x", priority: 1, permission: "READ" },
        ),
      ).rejects.toThrow("Pattern permissions are not supported");
      expect(request).not.toHaveBeenCalled();
    },
  );

  it("refuses an unknown permission type", async () => {
    await expect(
      requestPermission(
        {
          entityKind: "user",
          entityName: "ent",
          // @ts-expect-error - testing invalid type
          type: "unknown",
          identifier: "x",
        },
        "delete",
      ),
    ).rejects.toThrow("Unknown permission type");
  });

  it("requires a rule id to change or remove a regex rule", async () => {
    await expect(
      requestPermission(
        {
          entityKind: "user",
          entityName: "ent",
          type: "experiments",
          isPattern: true,
        },
        "delete",
      ),
    ).rejects.toThrow("rule id");
  });

  it("checks the body against the route's contract at compile time", () => {
    const grant = {
      entityKind: "user",
      entityName: "e",
      type: "experiments",
      identifier: "1",
    } as const;
    const rule = {
      entityKind: "user",
      entityName: "e",
      type: "experiments",
      isPattern: true,
    } as const;
    const never = () => {
      // @ts-expect-error - a grant takes { permission } only: a missing field is rejected
      void requestPermission(grant, "post", {});
      // @ts-expect-error - a regex rule needs its priority
      void requestPermission(rule, "post", { regex: "x", permission: "READ" });
      // @ts-expect-error - a renamed body field is rejected
      void requestPermission(rule, "post", {
        regex: "x",
        prio: 1,
        permission: "READ",
      });
      // @ts-expect-error - a rule body is not a grant body
      void requestPermission(grant, "patch", {
        regex: "x",
        priority: 1,
        permission: "READ",
      });
      // @ts-expect-error - a delete takes no body
      void requestPermission(grant, "delete", { permission: "READ" });
    };
    expect(never).toBeTypeOf("function");
  });
});

describe("patternWorkspaceLabel", () => {
  it("names the workspace a pattern applies in", () => {
    expect(patternWorkspaceLabel("team-a")).toBe("team-a");
  });

  it("reads every workspace, and an older server's missing value, as all workspaces", () => {
    expect(patternWorkspaceLabel("*")).toBe("All workspaces");
    expect(patternWorkspaceLabel(undefined)).toBe("All workspaces");
  });
});
