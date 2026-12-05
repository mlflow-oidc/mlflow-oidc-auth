import { describe, it, expect, vi } from "vitest";
import * as skillService from "./skill-service";
import * as apiUtils from "./api-utils";

vi.mock("./api-utils", () => ({
  request: vi.fn(),
  requestWithHeaders: vi.fn(),
}));

describe("skill-service", () => {
  it.each([
    "fetchAllSkills",
    "fetchSkillsPage",
    "fetchSkillUserPermissions",
    "fetchSkillGroupPermissions",
    "fetchUserSkillPermissions",
    "fetchGroupSkillPermissions",
  ] as const)("%s is a function", (name) => {
    expect(typeof skillService[name]).toBe("function");
  });

  it("exposes no pattern fetchers: skills have no pattern API", () => {
    expect(
      Object.keys(skillService).filter((k) => k.includes("Pattern")),
    ).toEqual([]);
  });

  it("encodes the organization key of a skill in the grant URLs", async () => {
    await skillService.fetchSkillGroupPermissions("@acme/reviewer");
    expect(apiUtils.request).toHaveBeenCalledWith(
      "/api/2.0/mlflow/permissions/skills/%40acme%2Freviewer/groups",
      expect.objectContaining({ method: "GET" }),
    );
  });
});
