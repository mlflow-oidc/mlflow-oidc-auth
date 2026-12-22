import { render, screen, fireEvent } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import Sidebar from "./sidebar";
import { MemoryRouter } from "react-router";
import { faHome } from "@fortawesome/free-solid-svg-icons";

// Mock dependencies
vi.mock("./workspace-picker", () => ({
  WorkspacePicker: ({
    placement,
    collapsed,
  }: {
    placement?: string;
    collapsed?: boolean;
  }) => (
    <div
      data-testid="workspace-picker"
      data-placement={placement}
      data-collapsed={String(!!collapsed)}
    />
  ),
}));
vi.mock("./sidebar-data", () => ({
  getSidebarData: (
    isAdmin: boolean,
    genAiGatewayEnabled: boolean,
    workspacesEnabled: boolean,
  ) => [
    { label: "Home", href: "/home", icon: faHome, isInternalLink: true },
    ...(genAiGatewayEnabled
      ? [
          {
            label: "AI Endpoints",
            href: "/ai-gateway/endpoints",
            icon: faHome,
            isInternalLink: true,
          },
        ]
      : []),
    ...(workspacesEnabled
      ? [
          {
            label: "Workspaces",
            href: "/workspaces",
            icon: faHome,
            isInternalLink: true,
          },
        ]
      : []),
    ...(isAdmin
      ? [
          {
            label: "Admin",
            href: "/admin",
            icon: faHome,
            isInternalLink: true,
          },
        ]
      : []),
  ],
}));

const mockRuntimeConfig = {
  gen_ai_gateway_enabled: false,
  workspaces_enabled: false,
  basePath: "/api",
  uiPath: "/ui",
  provider: "oidc",
  authenticated: true,
};

vi.mock("../context/use-runtime-config", () => ({
  useRuntimeConfig: () => mockRuntimeConfig,
}));

describe("Sidebar", () => {
  it("renders sidebar items for regular user", () => {
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={{
            username: "user",
            is_admin: false,
            display_name: "User",
            groups: [],
            id: 1,
            is_service_account: false,
            can_create_workspaces: false,
          }}
          isOpen={true}
          toggleSidebar={() => {}}
          widthClass="w-64"
        />
      </MemoryRouter>,
    );

    expect(screen.getByText("Home")).toBeInTheDocument();
    expect(screen.queryByText("Admin")).not.toBeInTheDocument();
  });

  it("renders admin items for admin user", () => {
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={{
            username: "admin",
            is_admin: true,
            display_name: "Admin",
            groups: [],
            id: 2,
            is_service_account: false,
            can_create_workspaces: false,
          }}
          isOpen={true}
          toggleSidebar={() => {}}
          widthClass="w-64"
        />
      </MemoryRouter>,
    );

    expect(screen.getByText("Home")).toBeInTheDocument();
    expect(screen.getByText("Admin")).toBeInTheDocument();
  });

  it("toggles sidebar on button click", () => {
    const handleToggle = vi.fn();
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={null}
          isOpen={true}
          toggleSidebar={handleToggle}
          widthClass="w-64"
        />
      </MemoryRouter>,
    );

    const toggleBtn = screen.getByLabelText("Collapse Sidebar");
    fireEvent.click(toggleBtn);
    expect(handleToggle).toHaveBeenCalled();
  });

  it("renders sponsor link", () => {
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={null}
          isOpen={true}
          toggleSidebar={() => {}}
          widthClass="w-64"
        />
      </MemoryRouter>,
    );

    const sponsorLink = screen.getByText("Support the project");
    expect(sponsorLink).toBeInTheDocument();
    expect(sponsorLink.closest("a")).toHaveAttribute(
      "href",
      "https://github.com/sponsors/mlflow-oidc?o=esb",
    );
  });

  it("renders AI Gateway links when enabled", () => {
    mockRuntimeConfig.gen_ai_gateway_enabled = true;
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={null}
          isOpen={true}
          toggleSidebar={() => {}}
          widthClass="w-64"
        />
      </MemoryRouter>,
    );

    expect(screen.getByText("AI Endpoints")).toBeInTheDocument();
  });

  it("hides AI Gateway links when disabled", () => {
    mockRuntimeConfig.gen_ai_gateway_enabled = false;
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={null}
          isOpen={true}
          toggleSidebar={() => {}}
          widthClass="w-64"
        />
      </MemoryRouter>,
    );

    expect(screen.queryByText("AI Endpoints")).not.toBeInTheDocument();
  });

  it("renders Workspaces link when enabled", () => {
    mockRuntimeConfig.workspaces_enabled = true;
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={null}
          isOpen={true}
          toggleSidebar={() => {}}
          widthClass="w-64"
        />
      </MemoryRouter>,
    );

    expect(screen.getByText("Workspaces")).toBeInTheDocument();
  });

  it("hides Workspaces link when disabled", () => {
    mockRuntimeConfig.workspaces_enabled = false;
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={null}
          isOpen={true}
          toggleSidebar={() => {}}
          widthClass="w-64"
        />
      </MemoryRouter>,
    );

    expect(screen.queryByText("Workspaces")).not.toBeInTheDocument();
  });

  it("renders the workspace picker at the top when workspaces are enabled", () => {
    mockRuntimeConfig.workspaces_enabled = true;
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={null}
          isOpen={true}
          toggleSidebar={() => {}}
          widthClass="w-64"
        />
      </MemoryRouter>,
    );
    const picker = screen.getByTestId("workspace-picker");
    expect(picker).toHaveAttribute("data-placement", "sidebar");
    expect(picker).toHaveAttribute("data-collapsed", "false");
  });

  it("renders a collapsed picker when the sidebar is collapsed", () => {
    mockRuntimeConfig.workspaces_enabled = true;
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={null}
          isOpen={false}
          toggleSidebar={() => {}}
          widthClass="w-12"
        />
      </MemoryRouter>,
    );
    expect(screen.getByTestId("workspace-picker")).toHaveAttribute(
      "data-collapsed",
      "true",
    );
  });

  it("renders no picker when workspaces are disabled", () => {
    mockRuntimeConfig.workspaces_enabled = false;
    render(
      <MemoryRouter>
        <Sidebar
          currentUser={null}
          isOpen={true}
          toggleSidebar={() => {}}
          widthClass="w-64"
        />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId("workspace-picker")).not.toBeInTheDocument();
  });
});
