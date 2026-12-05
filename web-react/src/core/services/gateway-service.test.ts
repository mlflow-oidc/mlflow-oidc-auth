import { describe, it, expect, vi } from "vitest";
import * as gatewayService from "./gateway-service";
import * as apiUtils from "./api-utils";

vi.mock("./api-utils", () => ({
  request: vi.fn(),
  requestWithHeaders: vi.fn(),
}));

describe("gateway-service", () => {
  describe("static list fetchers", () => {
    it("fetchAllGatewayEndpoints is defined", () => {
      expect(gatewayService.fetchAllGatewayEndpoints).toBeDefined();
      expect(typeof gatewayService.fetchAllGatewayEndpoints).toBe("function");
    });

    it("fetchAllGatewaySecrets is defined", () => {
      expect(gatewayService.fetchAllGatewaySecrets).toBeDefined();
      expect(typeof gatewayService.fetchAllGatewaySecrets).toBe("function");
    });

    it("fetchAllGatewayModels is defined", () => {
      expect(gatewayService.fetchAllGatewayModels).toBeDefined();
      expect(typeof gatewayService.fetchAllGatewayModels).toBe("function");
    });
  });

  describe("user permission fetchers", () => {
    it("fetchUserGatewayEndpointPermissions is defined", () => {
      expect(gatewayService.fetchUserGatewayEndpointPermissions).toBeDefined();
    });

    it("fetchUserGatewaySecretPermissions is defined", () => {
      expect(gatewayService.fetchUserGatewaySecretPermissions).toBeDefined();
    });

    it("fetchUserGatewayModelPermissions is defined", () => {
      expect(gatewayService.fetchUserGatewayModelPermissions).toBeDefined();
    });
  });

  describe("user pattern permission fetchers", () => {
    it("fetchUserGatewayEndpointPatternPermissions is defined", () => {
      expect(
        gatewayService.fetchUserGatewayEndpointPatternPermissions,
      ).toBeDefined();
    });

    it("fetchUserGatewaySecretPatternPermissions is defined", () => {
      expect(
        gatewayService.fetchUserGatewaySecretPatternPermissions,
      ).toBeDefined();
    });

    it("fetchUserGatewayModelPatternPermissions is defined", () => {
      expect(
        gatewayService.fetchUserGatewayModelPatternPermissions,
      ).toBeDefined();
    });
  });

  describe("group permission fetchers", () => {
    it("fetchGroupGatewayEndpointPermissions is defined", () => {
      expect(gatewayService.fetchGroupGatewayEndpointPermissions).toBeDefined();
    });

    it("fetchGroupGatewaySecretPermissions is defined", () => {
      expect(gatewayService.fetchGroupGatewaySecretPermissions).toBeDefined();
    });

    it("fetchGroupGatewayModelPermissions is defined", () => {
      expect(gatewayService.fetchGroupGatewayModelPermissions).toBeDefined();
    });
  });

  describe("group pattern permission fetchers", () => {
    it("fetchGroupGatewayEndpointPatternPermissions is defined", () => {
      expect(
        gatewayService.fetchGroupGatewayEndpointPatternPermissions,
      ).toBeDefined();
    });

    it("fetchGroupGatewaySecretPatternPermissions is defined", () => {
      expect(
        gatewayService.fetchGroupGatewaySecretPatternPermissions,
      ).toBeDefined();
    });

    it("fetchGroupGatewayModelPatternPermissions is defined", () => {
      expect(
        gatewayService.fetchGroupGatewayModelPatternPermissions,
      ).toBeDefined();
    });
  });

  describe("resource user permission fetchers", () => {
    it("fetchGatewayEndpointUserPermissions is defined", () => {
      expect(gatewayService.fetchGatewayEndpointUserPermissions).toBeDefined();
    });

    it("fetchGatewaySecretUserPermissions is defined", () => {
      expect(gatewayService.fetchGatewaySecretUserPermissions).toBeDefined();
    });

    it("fetchGatewayModelUserPermissions is defined", () => {
      expect(gatewayService.fetchGatewayModelUserPermissions).toBeDefined();
    });
  });

  describe("resource group permission fetchers", () => {
    it("fetchGatewayEndpointGroupPermissions is defined", () => {
      expect(gatewayService.fetchGatewayEndpointGroupPermissions).toBeDefined();
    });

    it("fetchGatewaySecretGroupPermissions is defined", () => {
      expect(gatewayService.fetchGatewaySecretGroupPermissions).toBeDefined();
    });

    it("fetchGatewayModelGroupPermissions is defined", () => {
      expect(gatewayService.fetchGatewayModelGroupPermissions).toBeDefined();
    });
  });

  describe("contract paths", () => {
    it("lists the gateway endpoints", async () => {
      await gatewayService.fetchAllGatewayEndpoints();
      expect(apiUtils.request).toHaveBeenCalledWith(
        "/api/2.0/mlflow/permissions/gateways/endpoints",
        expect.objectContaining({ method: "GET" }),
      );
    });

    it("encodes a resource name in the grant URLs", async () => {
      await gatewayService.fetchGatewayModelGroupPermissions("a/b");
      expect(apiUtils.request).toHaveBeenCalledWith(
        "/api/2.0/mlflow/permissions/gateways/model-definitions/a%2Fb/groups",
        expect.objectContaining({ method: "GET" }),
      );
    });

    it("reads a user's pattern permissions", async () => {
      await gatewayService.fetchUserGatewaySecretPatternPermissions("a b");
      expect(apiUtils.request).toHaveBeenCalledWith(
        "/api/2.0/mlflow/permissions/users/a%20b/gateways/secrets-patterns",
        expect.objectContaining({ method: "GET" }),
      );
    });
  });
});
