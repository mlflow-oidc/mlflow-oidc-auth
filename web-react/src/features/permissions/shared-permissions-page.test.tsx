import { render, screen, fireEvent } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { SharedPermissionsPage } from "./shared-permissions-page";

const mockUseUser =
  vi.fn<
    () => { currentUser: { is_admin: boolean; username: string } | null }
  >();
const mockUseRuntimeConfig = vi.fn<() => { gen_ai_gateway_enabled: boolean }>();

// Mock localStorage
const localStorageMock = (() => {
  let store: Record<string, string> = {};
  return {
    getItem: (key: string): string | null => store[key] || null,
    setItem: (key: string, value: string): void => {
      store[key] = value.toString();
    },
    clear: () => {
      store = {};
    },
    removeItem: (key: string) => {
      delete store[key];
    },
  };
})();

Object.defineProperty(window, "localStorage", { value: localStorageMock });

const mockUseParams = vi.fn<() => { username?: string; groupName?: string }>();
vi.mock("react-router", () => ({
  useParams: () => mockUseParams(),
  Link: ({
    children,
    to,
    className,
  }: {
    children: React.ReactNode;
    to: string;
    className?: string;
  }) => (
    <a href={to} className={className}>
      {children}
    </a>
  ),
}));

vi.mock("../../core/hooks/use-user", () => ({
  useUser: () => mockUseUser(),
}));

vi.mock("../../shared/context/use-runtime-config", () => ({
  useRuntimeConfig: () => mockUseRuntimeConfig(),
}));

vi.mock("../../shared/components/page/page-container", () => ({
  default: ({
    children,
    title,
  }: {
    children: React.ReactNode;
    title: string;
  }) => (
    <div data-testid="page-container" title={title}>
      {children}
    </div>
  ),
}));

vi.mock("./components/normal-permissions-view", () => ({
  NormalPermissionsView: () => <div data-testid="normal-view">Normal View</div>,
}));

vi.mock("./components/regex-permissions-view", () => ({
  RegexPermissionsView: () => <div data-testid="regex-view">Regex View</div>,
}));

vi.mock("../../shared/components/switch", () => ({
  Switch: ({
    checked,
    onChange,
    label,
    labelClassName,
  }: {
    checked: boolean;
    onChange: (checked: boolean) => void;
    label: string;
    labelClassName?: string;
  }) => (
    <div
      onClick={() => onChange(!checked)}
      data-testid="regex-switch"
      className={labelClassName}
    >
      {label}
    </div>
  ),
}));

vi.mock("../tokens/components/user-tokens-panel", () => ({
  UserTokensPanel: ({ username }: { username?: string }) => (
    <div data-testid="tokens-panel">{username}</div>
  ),
}));

vi.mock("../roles/components/held-roles", () => ({
  HeldRoles: ({ entityName }: { entityName: string }) => (
    <div data-testid="held-roles">{entityName}</div>
  ),
}));

describe("SharedPermissionsPage", () => {
  beforeEach(() => {
    localStorage.clear();
    mockUseParams.mockReturnValue({ username: "testuser" });
    mockUseUser.mockReturnValue({
      currentUser: { is_admin: false, username: "testuser" },
    });
    mockUseRuntimeConfig.mockReturnValue({
      gen_ai_gateway_enabled: false,
    });
  });

  it("renders correctly for read permissions", () => {
    render(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/users"
        entityKind="user"
      />,
    );

    expect(screen.getByTestId("page-container")).toHaveAttribute(
      "title",
      "Permissions for testuser",
    );
    expect(screen.getByTestId("normal-view")).toBeInTheDocument();
  });

  it("toggles regex mode for admin", () => {
    mockUseUser.mockReturnValue({
      currentUser: {
        is_admin: true,
        username: "",
      },
    });

    render(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/users"
        entityKind="user"
      />,
    );

    expect(screen.getByTestId("normal-view")).toBeInTheDocument();

    const switchEl = screen.getByTestId("regex-switch");
    fireEvent.click(switchEl);

    expect(screen.getByTestId("regex-view")).toBeInTheDocument();
    expect(screen.queryByTestId("normal-view")).not.toBeInTheDocument();
  });

  it("loads regex mode from localStorage", () => {
    localStorage.setItem("_mlflow_is_regex_mode", "true");
    render(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/users"
        entityKind="user"
      />,
    );
    expect(screen.getByTestId("regex-view")).toBeInTheDocument();
  });

  it("saves regex mode to localStorage", () => {
    mockUseUser.mockReturnValue({
      currentUser: {
        is_admin: true,
        username: "",
      },
    });
    localStorage.setItem("_mlflow_is_regex_mode", "false");
    render(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/users"
        entityKind="user"
      />,
    );

    const switchEl = screen.getByTestId("regex-switch");
    fireEvent.click(switchEl);

    expect(localStorage.getItem("_mlflow_is_regex_mode")).toBe("true");
  });

  it("shows AI Gateway tabs when gen_ai_gateway_enabled is true", () => {
    mockUseRuntimeConfig.mockReturnValue({
      gen_ai_gateway_enabled: true,
    });
    render(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/users"
        entityKind="user"
      />,
    );

    expect(screen.getByText("AI Endpoints")).toBeInTheDocument();
    expect(screen.getByText("AI Secrets")).toBeInTheDocument();
    expect(screen.getByText("AI Models")).toBeInTheDocument();
  });

  it("hides Endpoints tab when gen_ai_gateway_enabled is false", () => {
    mockUseRuntimeConfig.mockReturnValue({
      gen_ai_gateway_enabled: false,
    });
    render(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/users"
        entityKind="user"
      />,
    );

    expect(screen.queryByText("AI Endpoints")).not.toBeInTheDocument();
  });

  it("always shows an MCP Servers tab, independent of the AI gateway flag", () => {
    render(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/users"
        entityKind="user"
      />,
    );

    expect(screen.getByText("MCP Servers")).toBeInTheDocument();
  });

  it("always shows a Skills tab and offers no regex mode on it", () => {
    mockUseUser.mockReturnValue({
      currentUser: { is_admin: true, username: "" },
    });
    localStorage.setItem("_mlflow_is_regex_mode", "true");
    render(
      <SharedPermissionsPage
        type="skills"
        baseRoute="/users"
        entityKind="user"
      />,
    );

    expect(screen.getByText("Skills")).toBeInTheDocument();
    expect(screen.queryByTestId("regex-switch")).not.toBeInTheDocument();
  });

  it("offers no regex mode on the MCP servers tab: there is no pattern API", () => {
    mockUseUser.mockReturnValue({
      currentUser: { is_admin: true, username: "" },
    });
    localStorage.setItem("_mlflow_is_regex_mode", "true");
    render(
      <SharedPermissionsPage
        type="mcp-servers"
        baseRoute="/users"
        entityKind="user"
      />,
    );

    expect(screen.queryByTestId("regex-switch")).not.toBeInTheDocument();
    expect(screen.queryByTestId("regex-view")).not.toBeInTheDocument();
    expect(screen.getByTestId("normal-view")).toBeInTheDocument();
    expect(screen.getByTestId("page-container")).toHaveAttribute(
      "title",
      "Permissions for testuser",
    );
  });

  it("encodes entityName in tab links", () => {
    mockUseParams.mockReturnValue({
      username: "alice@example.com",
    });

    render(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/users"
        entityKind="user"
      />,
    );

    const experimentLink = screen.getByRole("link", { name: "Experiments" });
    expect(experimentLink.getAttribute("href")).toContain(
      "/users/alice@example.com/experiments",
    );

    const modelsLink = screen.getByRole("link", { name: "Models" });
    expect(modelsLink.getAttribute("href")).toContain(
      "/users/alice@example.com/models",
    );
  });

  it("shows a Tokens tab only to admins, with an encoded link", () => {
    mockUseParams.mockReturnValue({ username: "svc/bot" });
    const { rerender } = render(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/service-accounts"
        entityKind="user"
      />,
    );
    expect(
      screen.queryByRole("link", { name: "Tokens" }),
    ).not.toBeInTheDocument();

    mockUseUser.mockReturnValue({
      currentUser: { is_admin: true, username: "admin" },
    });
    rerender(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/service-accounts"
        entityKind="user"
      />,
    );
    expect(
      screen.getByRole("link", { name: "Tokens" }).getAttribute("href"),
    ).toBe("/service-accounts/svc%2Fbot/tokens");
  });

  it("renders the admin tokens panel on the tokens tab", () => {
    mockUseUser.mockReturnValue({
      currentUser: { is_admin: true, username: "admin" },
    });
    render(
      <SharedPermissionsPage
        type="tokens"
        baseRoute="/users"
        entityKind="user"
      />,
    );
    expect(screen.getByTestId("page-container")).toHaveAttribute(
      "title",
      "Tokens for testuser",
    );
    expect(screen.getByTestId("tokens-panel")).toHaveTextContent("testuser");
    expect(screen.queryByTestId("normal-view")).not.toBeInTheDocument();
    expect(screen.queryByTestId("regex-switch")).not.toBeInTheDocument();
  });

  it("does not render the tokens panel for a non-admin", () => {
    render(
      <SharedPermissionsPage
        type="tokens"
        baseRoute="/users"
        entityKind="user"
      />,
    );
    expect(screen.queryByTestId("tokens-panel")).not.toBeInTheDocument();
  });

  it.each([true, false])(
    "shows the Roles tab and its content to admins only (admin %s)",
    (isAdmin) => {
      mockUseUser.mockReturnValue({
        currentUser: { is_admin: isAdmin, username: "someone" },
      });
      mockUseParams.mockReturnValue({ groupName: "team/a" });
      render(
        <SharedPermissionsPage
          type="roles"
          baseRoute="/groups"
          entityKind="group"
        />,
      );
      expect(screen.queryAllByRole("link", { name: "Roles" })).toHaveLength(
        isAdmin ? 1 : 0,
      );
      expect(screen.queryAllByTestId("held-roles")).toHaveLength(
        isAdmin ? 1 : 0,
      );
      expect(screen.queryByTestId("regex-switch")).not.toBeInTheDocument();
      expect(screen.queryByTestId("normal-view")).not.toBeInTheDocument();
    },
  );

  it("offers no Tokens tab for groups", () => {
    mockUseParams.mockReturnValue({ groupName: "team" });
    mockUseUser.mockReturnValue({
      currentUser: { is_admin: true, username: "admin" },
    });
    render(
      <SharedPermissionsPage
        type="experiments"
        baseRoute="/groups"
        entityKind="group"
      />,
    );
    expect(
      screen.queryByRole("link", { name: "Tokens" }),
    ).not.toBeInTheDocument();
  });
});
