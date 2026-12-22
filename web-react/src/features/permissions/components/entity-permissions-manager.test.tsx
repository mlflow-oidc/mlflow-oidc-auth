import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { EntityPermissionsManager } from "./entity-permissions-manager";
import * as usePermissionsManagementModule from "../hooks/use-permissions-management";
import * as useAllUsersModule from "../../../core/hooks/use-all-users";
import * as useAllAccountsModule from "../../../core/hooks/use-all-accounts";
import * as useAllGroupsModule from "../../../core/hooks/use-all-groups";
import * as useSearchModule from "../../../core/hooks/use-search";
import type { EntityPermission } from "../../../shared/types/entity";
import type { PermissionType } from "../../../shared/types/entity";
import { CHOOSE_WORKSPACE_TITLE } from "../hooks/use-grant-workspace-scope";
import { workspaceScopeWrapper } from "../../../tests/workspace-scope-wrapper";
import { RuntimeConfigContext } from "../../../shared/context/use-runtime-config";

vi.mock("../hooks/use-permissions-management");
vi.mock("../../../core/hooks/use-all-users");
vi.mock("../../../core/hooks/use-all-accounts");
vi.mock("../../../core/hooks/use-all-groups");
vi.mock("../../../core/hooks/use-search");

describe("EntityPermissionsManager", () => {
  const mockRefresh = vi.fn();
  const mockHandleEditClick = vi.fn();
  const mockHandleSavePermission = vi.fn();
  const mockHandleRemovePermission = vi.fn();
  const mockHandleModalClose = vi.fn();
  const mockHandleGrantPermission = vi.fn().mockResolvedValue(true);

  const mockPermissions: EntityPermission[] = [
    { name: "user1", permission: "READ", kind: "user" },
    { name: "group1", permission: "EDIT", kind: "group" },
  ];

  const defaultManagement = {
    isModalOpen: false,
    editingItem: null,
    isSaving: false,
    handleEditClick: mockHandleEditClick,
    handleSavePermission: mockHandleSavePermission,
    handleRemovePermission: mockHandleRemovePermission,
    handleModalClose: mockHandleModalClose,
    handleGrantPermission: mockHandleGrantPermission,
  };

  const defaultSearch = {
    searchTerm: "",
    submittedTerm: "",
    handleInputChange: vi.fn(),
    handleSearchSubmit: vi.fn(),
    handleClearSearch: vi.fn(),
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.spyOn(
      usePermissionsManagementModule,
      "usePermissionsManagement",
    ).mockReturnValue(defaultManagement);
    vi.spyOn(useAllUsersModule, "useAllUsers").mockReturnValue({
      allUsers: [
        { username: "user1", display_name: null },
        { username: "user2", display_name: null },
      ],
      isLoading: false,
      error: null,
      refresh: vi.fn(),
    });
    vi.spyOn(useAllAccountsModule, "useAllServiceAccounts").mockReturnValue({
      allServiceAccounts: ["sa1"],
      isLoading: false,
      error: null,
      refresh: vi.fn(),
    });
    vi.spyOn(useAllGroupsModule, "useAllGroups").mockReturnValue({
      allGroups: ["group1", "group2"],
      isLoading: false,
      error: null,
      refresh: vi.fn(),
    });
    vi.spyOn(useSearchModule, "useSearch").mockReturnValue(defaultSearch);
  });

  const renderManager = (props = {}) => {
    return render(
      <EntityPermissionsManager
        resourceId="res-1"
        resourceName="Resource 1"
        resourceType="experiments"
        permissions={mockPermissions}
        isLoading={false}
        error={null}
        refresh={mockRefresh}
        {...props}
      />,
    );
  };

  it("renders permission table items", () => {
    renderManager();
    expect(screen.getByText("user1")).toBeDefined();
    expect(screen.getByText("group1")).toBeDefined();
    expect(screen.getByText("READ")).toBeDefined();
    expect(screen.getByText("EDIT")).toBeDefined();
  });

  it("shows each grant's trace limit, on experiments only", () => {
    const permissions = [
      {
        name: "a",
        permission: "EDIT",
        kind: "user",
        traces_permission: "READ",
      },
      {
        name: "b",
        permission: "READ",
        kind: "group",
        traces_permission: "NO_PERMISSIONS",
      },
      {
        name: "c",
        permission: "EDIT",
        kind: "user",
        traces_permission: "INHERIT",
      },
      {
        name: "d",
        permission: "MANAGE",
        kind: "user",
        traces_permission: "READ",
      },
      {
        name: "e",
        permission: "NO_PERMISSIONS",
        kind: "user",
        traces_permission: "INHERIT",
      },
    ];
    const { unmount } = renderManager({ permissions });
    const traces = screen
      .getAllByRole("row")
      .slice(1)
      .map((row) => row.children[2].textContent);
    expect(traces).toEqual([
      "Read only",
      "No access",
      "Follows experiment",
      "Follows experiment",
      "No access",
    ]);
    unmount();

    renderManager({ permissions, resourceType: "models" });
    expect(screen.queryByText("Traces")).not.toBeInTheDocument();
  });

  it("renders loading and error states", () => {
    renderManager({ isLoading: true });
    expect(screen.getByText(/Loading permissions/i)).toBeDefined();

    renderManager({ isLoading: false, error: new Error("Failed") });
    expect(screen.getByText(/Failed/i)).toBeDefined();
  });

  it("handles search", () => {
    renderManager();
    const searchInput = screen.getByPlaceholderText(/Search permissions/i);
    fireEvent.change(searchInput, { target: { value: "test" } });
    fireEvent.submit(searchInput.closest("form")!);
    expect(defaultSearch.handleSearchSubmit).toHaveBeenCalled();
  });

  it("opens edit modal", () => {
    vi.spyOn(
      usePermissionsManagementModule,
      "usePermissionsManagement",
    ).mockReturnValue({
      ...defaultManagement,
      isModalOpen: true,
      editingItem: mockPermissions[0],
    });

    renderManager();
    // The title matches "Edit Experiment res-1 permissions for user1"
    expect(screen.getByText(/Edit Experiment/i)).toBeDefined();
    expect(screen.getByText(/permissions for user1/i)).toBeDefined();
  });

  it("opens grant user modal", async () => {
    renderManager();
    const addButton = screen.getByRole("button", { name: /^\+ Add$/ }); // First "+ Add" button is for users
    fireEvent.click(addButton);

    expect(screen.getByText(/Grant user permissions/i)).toBeDefined();

    const select = screen.getByLabelText(/User/i);
    fireEvent.change(select, { target: { value: "user2" } });

    const saveButton = screen.getByRole("button", { name: "Save" });
    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(mockHandleGrantPermission).toHaveBeenCalledWith(
        "user2",
        "READ",
        "user",
        "INHERIT",
      );
    });
  });

  it("opens grant service account modal", async () => {
    renderManager();
    const addButton = screen.getByRole("button", {
      name: /\+ Add Service Account/i,
    });
    fireEvent.click(addButton);

    expect(
      screen.getByText(/Grant service account permissions/i),
    ).toBeDefined();

    const select = screen.getByLabelText(/Service account/i);
    fireEvent.change(select, { target: { value: "sa1" } });

    const saveButton = screen.getByRole("button", { name: "Save" });
    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(mockHandleGrantPermission).toHaveBeenCalledWith(
        "sa1",
        "READ",
        "user",
        "INHERIT",
      );
    });
  });

  it("opens grant group modal", async () => {
    renderManager();
    const addButton = screen.getByRole("button", { name: /\+ Add Group/i });
    fireEvent.click(addButton);

    expect(screen.getByText(/Grant group permissions/i)).toBeDefined();

    const select = screen.getByLabelText(/Group/i);
    fireEvent.change(select, { target: { value: "group2" } });

    const saveButton = screen.getByRole("button", { name: "Save" });
    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(mockHandleGrantPermission).toHaveBeenCalledWith(
        "group2",
        "READ",
        "group",
        "INHERIT",
      );
    });
  });

  it("handles remove permission", async () => {
    renderManager();
    const removeButtons = screen.getAllByTitle("Remove permission");
    fireEvent.click(removeButtons[0]);

    await waitFor(() => {
      expect(mockHandleRemovePermission).toHaveBeenCalledWith(
        mockPermissions[0],
      );
    });
  });

  it("with the lists unrestricted, disables an add button whose list is empty", () => {
    vi.spyOn(useAllAccountsModule, "useAllServiceAccounts").mockReturnValue({
      allServiceAccounts: [],
      isLoading: false,
      error: null,
      refresh: vi.fn(),
    });
    renderManager();

    expect(
      screen.getByRole("button", { name: "+ Add Service Account" }),
    ).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /^\+ Add$/ }));
    // Without a pick from the list there is nothing to save: a typed name is not accepted here.
    fireEvent.change(screen.getByRole("combobox", { name: /User/i }), {
      target: { value: "stranger" },
    });
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });

  it("lets a manager grant by typed name when the user and group lists are restricted", async () => {
    vi.spyOn(useAllUsersModule, "useAllUsers").mockReturnValue({
      allUsers: [{ username: "user1", display_name: null }],
      isLoading: false,
      error: null,
      refresh: vi.fn(),
    });
    vi.spyOn(useAllAccountsModule, "useAllServiceAccounts").mockReturnValue({
      allServiceAccounts: [],
      isLoading: false,
      error: null,
      refresh: vi.fn(),
    });
    vi.spyOn(useAllGroupsModule, "useAllGroups").mockReturnValue({
      allGroups: ["group1"],
      isLoading: false,
      error: null,
      refresh: vi.fn(),
    });
    render(
      <EntityPermissionsManager
        resourceId="res-1"
        resourceName="Resource 1"
        resourceType="experiments"
        permissions={mockPermissions}
        isLoading={false}
        error={null}
        refresh={mockRefresh}
      />,
      {
        wrapper: ({ children }) => (
          <RuntimeConfigContext
            value={{
              basePath: "",
              uiPath: "/oidc/ui",
              provider: "oidc",
              authenticated: true,
              gen_ai_gateway_enabled: true,
              workspaces_enabled: false,
              restrict_user_and_group_listing: true,
            }}
          >
            {children}
          </RuntimeConfigContext>
        ),
      },
    );

    for (const name of ["+ Add", "+ Add Service Account", "+ Add Group"]) {
      expect(screen.getByRole("button", { name })).toBeEnabled();
    }

    fireEvent.click(screen.getByRole("button", { name: "+ Add Group" }));
    fireEvent.change(screen.getByRole("combobox", { name: /Group/i }), {
      target: { value: "other-team" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(mockHandleGrantPermission).toHaveBeenCalledWith(
        "other-team",
        "READ",
        "group",
        "INHERIT",
      );
    });
  });

  describe("workspace scope", () => {
    const renderScoped = (
      type: PermissionType,
      selected: string | null,
      enabled = true,
    ) =>
      render(
        <EntityPermissionsManager
          resourceId="churn"
          resourceName="churn"
          resourceType={type}
          permissions={mockPermissions}
          isLoading={false}
          error={null}
          refresh={mockRefresh}
        />,
        { wrapper: workspaceScopeWrapper(enabled, selected) },
      );

    it("names the workspace the grants belong to and allows changes", () => {
      renderScoped("models", "team-a");

      expect(screen.getByRole("status")).toHaveTextContent(
        "Grants shown here belong to workspace team-a",
      );
      expect(screen.getByRole("button", { name: "+ Add" })).toBeEnabled();
      expect(screen.getAllByTitle("Edit permission")[0]).toBeEnabled();
    });

    it("with All Workspaces, says these are default's grants and blocks every change", () => {
      renderScoped("ai-endpoints", null);

      expect(screen.getByRole("status")).toHaveTextContent(
        "These are the default workspace's grants",
      );
      for (const name of ["+ Add", "+ Add Service Account", "+ Add Group"]) {
        expect(screen.getByRole("button", { name })).toBeDisabled();
      }
      const blocked = screen.getAllByTitle(CHOOSE_WORKSPACE_TITLE);
      expect(blocked.length).toBeGreaterThan(3);
      for (const control of blocked) {
        expect(control).toBeDisabled();
      }
    });

    it("leaves experiment grants and workspace-disabled deployments unchanged", () => {
      const { unmount } = renderScoped("experiments", null);
      expect(screen.queryByRole("status")).toBeNull();
      expect(screen.getByRole("button", { name: "+ Add" })).toBeEnabled();
      unmount();

      renderScoped("models", null, false);
      expect(screen.queryByRole("status")).toBeNull();
      expect(screen.getByRole("button", { name: "+ Add" })).toBeEnabled();
    });
  });
});
