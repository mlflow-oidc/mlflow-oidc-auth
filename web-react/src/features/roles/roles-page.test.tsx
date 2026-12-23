import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Role } from "../../shared/types/entity";
import RolePage from "./role-page";
import RolesPage from "./roles-page";
import { HeldRoles } from "./components/held-roles";
import { RolePatterns } from "./components/role-patterns";

const api = vi.hoisted(() => ({
  fetchRoles: vi.fn(),
  fetchRole: vi.fn(),
  createRole: vi.fn(),
  updateRole: vi.fn(),
  deleteRole: vi.fn(),
  createRoleGrant: vi.fn(),
  updateRoleGrant: vi.fn(),
  deleteRoleGrant: vi.fn(),
  giveRole: vi.fn(),
  takeRole: vi.fn(),
}));
vi.mock("../../core/services/role-service", () => api);

const runtime = vi.hoisted(() => ({ workspaces_enabled: true }));
vi.mock("../../shared/context/use-runtime-config", () => ({
  useRuntimeConfig: () => runtime,
}));
vi.mock("../../core/hooks/use-auth", () => ({
  useAuth: () => ({ isAuthenticated: true }),
}));
vi.mock("../../shared/context/use-workspace", () => ({
  useSelectedWorkspace: () => null,
}));
const showToast = vi.hoisted(() => vi.fn());
vi.mock("../../shared/components/toast/use-toast", () => ({
  useToast: () => ({ showToast }),
}));
vi.mock("../../core/services/workspace-service", () => ({
  fetchAllWorkspaces: () =>
    Promise.resolve({ workspaces: [{ name: "team-a" }] }),
}));
vi.mock("../../core/services/user-service", () => ({
  fetchAllUsers: () =>
    Promise.resolve([
      { username: "alice", display_name: "Alice" },
      { username: "bob", display_name: "Bob" },
    ]),
  fetchAllServiceAccounts: () => Promise.resolve(["robot"]),
}));
vi.mock("../../core/services/entity-service", () => ({
  fetchAllGroups: () => Promise.resolve(["ml", "ops"]),
}));

const role = (fields: Partial<Role> = {}): Role => ({
  id: 7,
  name: "ml-engineer",
  description: null,
  workspace: "*",
  created_by: "admin",
  created_at: "2026-12-22T00:00:00Z",
  updated_at: "2026-12-22T00:00:00Z",
  grants: [
    {
      id: 1,
      resource_type: "experiment",
      regex: "^shared-.*",
      priority: 10,
      permission: "READ",
      traces_permission: "INHERIT",
    },
  ],
  users: ["alice"],
  groups: ["ml", "ops"],
  ...fields,
});

function open(path = "/roles") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/roles" element={<RolesPage />} />
        <Route path="/roles/:roleId/:tab?" element={<RolePage />} />
      </Routes>
    </MemoryRouter>,
  );
}

const click = (name: string | RegExp) =>
  fireEvent.click(screen.getByRole("button", { name }));
const type = (label: RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeEach(() => {
  vi.resetAllMocks();
  runtime.workspaces_enabled = true;
  api.fetchRoles.mockResolvedValue([role()]);
  api.fetchRole.mockResolvedValue(role());
});

describe("RolesPage", () => {
  it("lists scope, grants and holders, and links to the role", async () => {
    api.fetchRoles.mockResolvedValue([
      role(),
      role({
        id: 8,
        name: "auditor",
        workspace: "team-a",
        users: [],
        groups: [],
      }),
    ]);
    open();
    expect(
      await screen.findByRole("link", { name: "ml-engineer" }),
    ).toHaveAttribute("href", "/roles/7");
    for (const text of [
      "Every workspace",
      "2 groups, 1 user",
      "team-a",
      "Nobody",
    ])
      expect(screen.getByText(text)).toBeInTheDocument();
  });

  it("explains roles when there are none", async () => {
    api.fetchRoles.mockResolvedValue([]);
    open();
    expect(await screen.findByText(/No roles yet\./)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Create role" }),
    ).toBeInTheDocument();
  });

  it("offers to load again after a failure", async () => {
    api.fetchRoles.mockRejectedValueOnce(new Error("down"));
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Try Again" }));
    expect(await screen.findByText("ml-engineer")).toBeInTheDocument();
  });

  it("creates a role only once a scope is chosen, then opens it", async () => {
    api.createRole.mockResolvedValue(role({ name: "new" }));
    open();
    await screen.findByText("ml-engineer");
    click("Create role");
    type(/^Name/, " new ");
    const create = screen.getByRole("button", { name: "Create" });
    expect(create).toBeDisabled();
    await screen.findByRole("option", { name: "Workspace team-a" });
    type(/^Scope/, "team-a");
    fireEvent.click(create);
    await waitFor(() =>
      expect(api.createRole).toHaveBeenCalledWith({
        name: "new",
        description: null,
        workspace: "team-a",
      }),
    );
    expect(
      await screen.findByRole("heading", { name: /^Role / }),
    ).toBeInTheDocument();
  });

  it("asks for no scope without workspaces, and keeps the dialog when saving fails", async () => {
    runtime.workspaces_enabled = false;
    api.createRole.mockRejectedValue(
      new Error('HTTP 409: {"message": "Role exists"}'),
    );
    open();
    await screen.findByText("ml-engineer");
    click("Create role");
    expect(screen.queryByLabelText(/^Scope/)).not.toBeInTheDocument();
    type(/^Name/, "new");
    click("Create");
    await waitFor(() =>
      expect(showToast).toHaveBeenCalledWith("Role exists", "error"),
    );
    expect(api.createRole).toHaveBeenCalledWith({
      name: "new",
      description: null,
    });
    expect(screen.getByLabelText(/^Name/)).toHaveValue("new");
  });

  it("confirms a delete with who it affects, and moves the focus to the heading", async () => {
    api.deleteRole.mockResolvedValue(role());
    open();
    await screen.findByText("ml-engineer");
    click("Delete role ml-engineer");
    expect(
      screen.getByText(/2 groups and 1 user lose the access it gives/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/also blocks access/)).not.toBeInTheDocument();
    expect(api.deleteRole).not.toHaveBeenCalled();
    click("Delete role");
    await waitFor(() => expect(api.deleteRole).toHaveBeenCalledWith(7));
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Roles" })).toHaveFocus(),
    );
  });

  it.each([
    ["a denying pattern", { permission: "NO_PERMISSIONS" }],
    ["a trace limit", { traces_permission: "READ" }],
  ])("warns that a role with %s also blocks access", async (_, fields) => {
    api.fetchRoles.mockResolvedValue([
      role({
        users: ["alice"],
        groups: [],
        grants: [{ ...role().grants[0], ...fields }],
      }),
    ]);
    open();
    await screen.findByText("ml-engineer");
    click("Delete role ml-engineer");
    expect(screen.getByText(/1 user loses the access/)).toBeInTheDocument();
    expect(screen.getByText(/also blocks access/)).toBeInTheDocument();
  });
});

describe("RolePage", () => {
  it("returns to the list after a delete, with the focus on its heading", async () => {
    open("/roles/7");
    await screen.findByText("^shared-.*");
    click("Delete");
    click("Delete role");
    const heading = await screen.findByRole("heading", { name: "Roles" });
    expect(api.deleteRole).toHaveBeenCalledWith(7);
    await waitFor(() => expect(heading).toHaveFocus());
  });

  it("adds a grant", async () => {
    open("/roles/7");
    expect(await screen.findByText("^shared-.*")).toBeInTheDocument();
    click("Add grant");
    type(/^Type/, "prompt");
    expect(screen.queryByLabelText("Traces")).not.toBeInTheDocument();
    type(/^Pattern/, ".*");
    type(/^Priority/, "20");
    type(/^Level/, "EDIT");
    click("Save");
    await waitFor(() =>
      expect(api.createRoleGrant).toHaveBeenCalledWith(7, {
        resource_type: "prompt",
        regex: ".*",
        priority: 20,
        permission: "EDIT",
      }),
    );
    await waitFor(() => expect(api.fetchRole).toHaveBeenCalledTimes(2));
  });

  it("limits the traces of an experiment grant", async () => {
    open("/roles/7");
    await screen.findByText("^shared-.*");
    click("Edit grant ^shared-.* on Experiments");
    expect(screen.getByLabelText(/^Type/)).toBeDisabled();
    type(/^Traces/, "NO_PERMISSIONS");
    click("Save");
    await waitFor(() =>
      expect(api.updateRoleGrant).toHaveBeenCalledWith(7, 1, {
        regex: "^shared-.*",
        priority: 10,
        permission: "READ",
        traces_permission: "NO_PERMISSIONS",
      }),
    );
  });

  it("raises a grant with a trace limit to MANAGE without sending a limit", async () => {
    api.fetchRole.mockResolvedValue(
      role({
        grants: [{ ...role().grants[0], traces_permission: "READ" }],
      }),
    );
    open("/roles/7");
    await screen.findByText("^shared-.*");
    click("Edit grant ^shared-.* on Experiments");
    type(/^Level/, "MANAGE");
    expect(screen.getByLabelText("Traces")).toBeDisabled();
    click("Save");
    await waitFor(() =>
      expect(api.updateRoleGrant).toHaveBeenCalledWith(7, 1, {
        regex: "^shared-.*",
        priority: 10,
        permission: "MANAGE",
      }),
    );
  });

  it("tells service accounts from users, and removes one with a single request", async () => {
    api.fetchRole.mockResolvedValue(
      role({ users: ["alice", "robot"], groups: ["team/a"] }),
    );
    api.takeRole.mockReturnValue(new Promise(() => undefined));
    open("/roles/7/holders");
    await waitFor(() =>
      expect(screen.getByRole("link", { name: "robot" })).toHaveAttribute(
        "href",
        "/service-accounts/robot/roles",
      ),
    );
    expect(screen.getByRole("link", { name: "alice" })).toHaveAttribute(
      "href",
      "/users/alice/roles",
    );
    expect(screen.getByRole("link", { name: "team/a" })).toHaveAttribute(
      "href",
      "/groups/team%2Fa/roles",
    );
    click("Remove role from robot");
    click("Remove role from robot");
    expect(api.takeRole).toHaveBeenCalledTimes(1);
    expect(api.takeRole).toHaveBeenCalledWith(7, { username: "robot" });
  });

  it("shows an error for a role that is gone", async () => {
    api.fetchRole.mockRejectedValue(new Error("HTTP 404: gone"));
    open("/roles/7");
    expect(await screen.findByText(/404/)).toBeInTheDocument();
  });

  it("shows why the server refused a pattern next to the field", async () => {
    api.createRoleGrant.mockRejectedValue(
      new Error('HTTP 400: {"message": "Invalid regex"}'),
    );
    open("/roles/7");
    await screen.findByText("^shared-.*");
    click("Add grant");
    click("Save");
    expect(screen.getByText("A pattern is required.")).toBeInTheDocument();
    expect(api.createRoleGrant).not.toHaveBeenCalled();
    type(/^Pattern/, "(");
    click("Save");
    expect(await screen.findByText("Invalid regex")).toBeInTheDocument();
    expect(screen.getByLabelText(/^Pattern/)).toHaveAccessibleDescription(
      "Invalid regex",
    );
  });

  it("removes a grant and says when none are left", async () => {
    open("/roles/7");
    await screen.findByText("^shared-.*");
    api.fetchRole.mockResolvedValue(role({ grants: [] }));
    click("Remove grant ^shared-.* on Experiments");
    expect(
      await screen.findByText("This role grants nothing yet."),
    ).toBeInTheDocument();
    expect(api.deleteRoleGrant).toHaveBeenCalledWith(7, 1);
  });

  it("gives the role to a user who does not have it, and takes it from a group", async () => {
    open("/roles/7/holders");
    expect(await screen.findByRole("link", { name: "ml" })).toHaveAttribute(
      "href",
      "/groups/ml/roles",
    );
    click("Add user");
    const picker = await screen.findByLabelText(/^User/);
    await waitFor(() => expect(picker).toBeEnabled());
    fireEvent.focus(picker);
    expect(
      screen.queryByRole("option", { name: /alice/i }),
    ).not.toBeInTheDocument();
    fireEvent.change(picker, { target: { value: "bob" } });
    click("Give role");
    await waitFor(() =>
      expect(api.giveRole).toHaveBeenCalledWith(7, { username: "bob" }),
    );
    click("Remove role from ops");
    await waitFor(() =>
      expect(api.takeRole).toHaveBeenCalledWith(7, { group_name: "ops" }),
    );
  });

  it.each(["/roles/abc", "/roles/7/nothing"])(
    "goes to the list for %s",
    async (path) => {
      open(path);
      expect(
        await screen.findByRole("heading", { name: "Roles" }),
      ).toBeInTheDocument();
      expect(api.fetchRole).not.toHaveBeenCalled();
    },
  );
});

describe("HeldRoles", () => {
  it("lists, adds and removes the roles of a group", async () => {
    api.fetchRoles.mockImplementation((holder?: object) =>
      Promise.resolve(holder ? [role()] : [role(), role({ id: 8, name: "b" })]),
    );
    render(
      <MemoryRouter>
        <HeldRoles entityKind="group" entityName="ml" />
      </MemoryRouter>,
    );
    await screen.findByRole("link", { name: "ml-engineer" });
    expect(api.fetchRoles.mock.calls[0][0]).toEqual({ group_name: "ml" });
    click("Add role");
    const picker = await screen.findByLabelText(/^Role/);
    await waitFor(() => expect(picker).toBeEnabled());
    fireEvent.change(picker, { target: { value: "b (Every workspace)" } });
    click("Give role");
    await waitFor(() =>
      expect(api.giveRole).toHaveBeenCalledWith(8, { group_name: "ml" }),
    );
    await screen.findByRole("link", { name: "ml-engineer" });
    click("Remove role ml-engineer");
    await waitFor(() =>
      expect(api.takeRole).toHaveBeenCalledWith(7, { group_name: "ml" }),
    );
  });
});

describe("RolePatterns", () => {
  const show = (type: "experiments" | "models") =>
    render(
      <MemoryRouter>
        <RolePatterns type={type} entityKind="user" entityName="alice" />
      </MemoryRouter>,
    );

  it("lists the patterns of a type read-only, with a link to the role", async () => {
    show("experiments");
    expect(await screen.findByText("^shared-.*")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "ml-engineer" })).toHaveAttribute(
      "href",
      "/roles/7",
    );
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(api.fetchRoles.mock.calls[0][0]).toEqual({ username: "alice" });
  });

  it("follows the page's search", async () => {
    const { rerender } = render(<span />);
    const search = (term: string) =>
      rerender(
        <MemoryRouter>
          <RolePatterns
            type="experiments"
            entityKind="group"
            entityName="ml"
            searchTerm={term}
          />
        </MemoryRouter>,
      );
    search("SHARED");
    expect(await screen.findByText("^shared-.*")).toBeInTheDocument();
    search("other");
    expect(screen.queryByText("^shared-.*")).not.toBeInTheDocument();
  });

  it("shows nothing for a type no role grants", async () => {
    const { container } = show("models");
    await waitFor(() => expect(api.fetchRoles).toHaveBeenCalled());
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });
});
