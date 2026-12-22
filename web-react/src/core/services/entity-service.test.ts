import { describe, it, expect, vi, type Mock } from "vitest";
import * as entityService from "./entity-service";
import * as apiUtils from "./api-utils";

vi.mock("./api-utils", () => ({
  request: vi.fn(),
  requestWithStatus: vi.fn(),
}));

describe("entity-service", () => {
  it("exported functions are defined", () => {
    expect(entityService.fetchAllGroups).toBeDefined();
    expect(entityService.fetchAllExperiments).toBeDefined();
    expect(entityService.fetchAllModels).toBeDefined();
    expect(entityService.fetchAllPrompts).toBeDefined();
  });

  it("all permission fetchers are defined", () => {
    expect(entityService.fetchExperimentUserPermissions).toBeDefined();
    expect(entityService.fetchUserExperimentPermissions).toBeDefined();
    expect(entityService.fetchGroupExperimentPermissions).toBeDefined();
  });

  it("fetchAllGroupDetails is defined", () => {
    expect(entityService.fetchAllGroupDetails).toBeDefined();
  });

  it("fetchAllGroupDetails requests the groups/details endpoint", async () => {
    (apiUtils.request as Mock).mockResolvedValue([]);

    await entityService.fetchAllGroupDetails();

    expect(apiUtils.request).toHaveBeenCalledWith(
      "/api/2.0/mlflow/permissions/groups/details",
      expect.objectContaining({ method: "GET" }),
    );
  });

  it("createGroup posts the group name to the groups endpoint and surfaces the status", async () => {
    (apiUtils.requestWithStatus as Mock).mockResolvedValue({
      data: { message: "Group analysts successfully created" },
      status: 201,
    });

    const result = await entityService.createGroup("analysts");

    expect(apiUtils.requestWithStatus).toHaveBeenCalledWith(
      "/api/2.0/mlflow/permissions/groups",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ group_name: "analysts" }),
      }),
    );
    expect(result).toEqual({
      message: "Group analysts successfully created",
      status: 201,
    });
  });

  it("createGroup surfaces a 200 status when the group already existed", async () => {
    (apiUtils.requestWithStatus as Mock).mockResolvedValue({
      data: { message: "Group analysts already exists" },
      status: 200,
    });

    const result = await entityService.createGroup("analysts");

    expect(result).toEqual({
      message: "Group analysts already exists",
      status: 200,
    });
  });

  it("encodes the resource id of an experiment's user grants", async () => {
    (apiUtils.request as Mock).mockResolvedValue([]);

    await entityService.fetchExperimentUserPermissions("a/b");

    expect(apiUtils.request).toHaveBeenCalledWith(
      "/api/2.0/mlflow/permissions/experiments/a%2Fb/users",
      expect.objectContaining({ method: "GET" }),
    );
  });

  it("reads a group's regex pattern permissions for models", async () => {
    (apiUtils.request as Mock).mockResolvedValue([]);

    await entityService.fetchGroupModelPatternPermissions("data team");

    expect(apiUtils.request).toHaveBeenCalledWith(
      "/api/2.0/mlflow/permissions/groups/data%20team/registered-models-patterns",
      expect.objectContaining({ method: "GET" }),
    );
  });
});
