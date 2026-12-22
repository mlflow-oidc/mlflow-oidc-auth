import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import CheckAccessPage from "./check-access-page";
import {
  fetchEffectivePermission,
  type EffectivePermission,
} from "./services/effective-permission-service";

const state = vi.hoisted(() => ({
  user: { username: "admin", is_admin: true },
  config: { gen_ai_gateway_enabled: true, workspaces_enabled: true },
  workspace: null as string | null,
}));

vi.mock("./services/effective-permission-service");
vi.mock("../../core/hooks/use-user", () => ({
  useUser: () => ({
    currentUser: state.user,
    isLoading: false,
    error: null,
    refresh: vi.fn(),
  }),
}));
vi.mock("../../core/hooks/use-auth", () => ({
  useAuth: () => ({ isAuthenticated: true }),
}));
vi.mock("../../shared/context/use-runtime-config", () => ({
  useRuntimeConfig: () => state.config,
}));
vi.mock("../../shared/context/use-workspace", () => ({
  useSelectedWorkspace: () => state.workspace,
}));
vi.mock("../../core/services/user-service", () => ({
  fetchAllUsers: () =>
    Promise.resolve([{ username: "alice", display_name: "Alice" }]),
  fetchAllServiceAccounts: () => Promise.resolve(["robot"]),
}));
vi.mock("../../core/services/entity-service", () => ({
  fetchAllExperiments: () => Promise.resolve([{ id: "7", name: "churn" }]),
  fetchAllModels: () => Promise.reject(new Error("no list")),
  fetchAllPrompts: () => Promise.resolve([]),
}));

const ask = vi.mocked(fetchEffectivePermission);

const answer = (over: Partial<EffectivePermission>): EffectivePermission => ({
  username: "alice",
  resource_type: "experiment",
  resource_id: "7",
  permission: "READ",
  source: "group",
  groups: ["data-readers"],
  ...over,
});

const Address = () => {
  const navigate = useNavigate();
  return (
    <>
      <p data-testid="address">{useLocation().search}</p>
      <button onClick={() => void navigate(-1)}>Back</button>
    </>
  );
};

const open = (address = "") =>
  render(
    <MemoryRouter initialEntries={[`/check-access${address}`]}>
      <CheckAccessPage />
      <Address />
    </MemoryRouter>,
  );

const type = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const submit = () =>
  fireEvent.click(screen.getByRole("button", { name: "Check access" }));

describe("CheckAccessPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    state.user = { username: "admin", is_admin: true };
    state.config = { gen_ai_gateway_enabled: true, workspaces_enabled: true };
    state.workspace = null;
    ask.mockResolvedValue(answer({}));
  });

  it("asks nothing until there is a question", () => {
    open();
    expect(ask).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Check access" })).toBeDisabled();
  });

  it("answers an administrator about someone else, and keeps the question in the address", async () => {
    const { container } = open();
    await waitFor(() =>
      expect(
        container.querySelector('option[value="churn (ID 7)"]'),
      ).not.toBeNull(),
    );
    type(/^User/, "alice");
    type(/^Experiment/, "churn (ID 7)");
    submit();
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(
        "alice has READ on experiment churn (ID 7)",
      ),
    );
    expect(
      screen.getByText("A group permission, held through data-readers."),
    ).toBeInTheDocument();
    expect(ask.mock.calls[0][0]).toMatchObject({
      username: "alice",
      type: "experiment",
      resource: "7",
    });
    expect(screen.getByTestId("address")).toHaveTextContent(
      "?user=alice&type=experiment&resource=7",
    );
    expect(
      screen.getByRole("link", { name: /Open the permissions/ }),
    ).toHaveAttribute("href", "/experiments/7");
  });

  it("opens with the question the address holds", async () => {
    open("?user=alice&type=experiment&resource=7");
    expect(await screen.findByRole("status")).toBeInTheDocument();
    expect(screen.getByLabelText(/^User/)).toHaveValue("alice");
    await waitFor(() =>
      expect(screen.getByLabelText(/^Experiment/)).toHaveValue("churn (ID 7)"),
    );
  });

  it.each([
    "?type=nonsense&resource=7",
    "?type=experiment",
    "?type=scorer&resource=7",
  ])("ignores an address without a whole question: %s", (address) => {
    open(address);
    expect(ask).not.toHaveBeenCalled();
  });

  it("does not turn an unknown experiment name into a wrong answer", () => {
    open();
    type(/^Experiment/, "typo");
    submit();
    expect(
      screen.getByText(/Pick an experiment from the list, or type its ID/),
    ).toBeInTheDocument();
    expect(ask).not.toHaveBeenCalled();
  });

  it("takes the name of a resource that is not listed", async () => {
    ask.mockResolvedValue(
      answer({ resource_type: "registered_model", resource_id: "hidden" }),
    );
    open();
    type("Type", "registered_model");
    type(/^Name/, "hidden");
    submit();
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent("on model hidden"),
    );
  });

  it("explains a permission that comes from the workspace", async () => {
    state.workspace = "team-a";
    ask.mockResolvedValue(
      answer({
        source: "workspace",
        workspace: "team-a",
        workspace_source: "group",
      }),
    );
    open("?user=alice&type=experiment&resource=7");
    expect(
      await screen.findByText(/^The permission on the workspace team-a,/),
    ).toBeInTheDocument();
    expect(screen.getByText(/held through data-readers/)).toBeInTheDocument();
    expect(screen.getByText("Workspace team-a")).toBeInTheDocument();
  });

  it("asks for a scorer and says when it follows its experiment", async () => {
    ask.mockResolvedValue(
      answer({
        resource_type: "scorer",
        scorer_name: "tone",
        inherited_from_experiment: true,
      }),
    );
    open();
    type("Type", "scorer");
    type(/^Experiment/, "7");
    expect(screen.getByRole("button", { name: "Check access" })).toBeDisabled();
    type(/^Scorer/, "tone");
    submit();
    expect(
      await screen.findByText(/follows its experiment/),
    ).toBeInTheDocument();
    expect(ask.mock.calls[0][0]).toMatchObject({ scorer: "tone" });
  });

  it("shows an error with a way to retry", async () => {
    ask.mockRejectedValue(new Error("HTTP 404: User not found"));
    open("?user=nobody&type=experiment&resource=7");
    expect(await screen.findByText(/User not found/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try Again" })).toBeVisible();
  });

  it("offers only the types this deployment has", () => {
    state.config = { gen_ai_gateway_enabled: false, workspaces_enabled: false };
    open("?type=workspace&resource=team-a");
    const offered = [
      ...screen.getByLabelText<HTMLSelectElement>("Type").options,
    ];
    expect(offered.map((o) => o.value)).not.toContain("workspace");
    expect(offered.map((o) => o.value)).not.toContain("gateway_secret");
    expect(ask).not.toHaveBeenCalled();
  });

  it("asks again when the same question is submitted, without losing the focus", async () => {
    open("?user=alice&type=experiment&resource=7");
    await waitFor(() => expect(ask).toHaveBeenCalledTimes(1));
    await screen.findByText("READ");
    ask.mockResolvedValue(answer({ permission: "EDIT" }));
    const button = screen.getByRole("button", { name: "Check access" });
    button.focus();
    submit();
    expect(await screen.findByText("EDIT")).toBeInTheDocument();
    expect(button).toHaveFocus();
  });

  it("asks only the new question, and leaves the fields as they were typed", async () => {
    open("?user=alice&type=experiment&resource=8");
    await screen.findByText("READ");
    ask.mockClear();
    type(/^Experiment/, "churn");
    submit();
    await waitFor(() =>
      expect(screen.getByTestId("address")).toHaveTextContent("resource=7"),
    );
    await screen.findByText("READ");
    expect(ask.mock.calls.map(([question]) => question.resource)).toEqual([
      "7",
    ]);
    expect(screen.getByLabelText(/^Experiment/)).toHaveValue("churn");
  });

  it("names the traces only when a limit makes them differ", async () => {
    ask.mockResolvedValue(
      answer({ permission: "EDIT", traces_permission: "NO_PERMISSIONS" }),
    );
    open("?user=alice&type=experiment&resource=7");
    expect(await screen.findByText("Traces")).toBeInTheDocument();
    expect(screen.getByText("No access")).toBeInTheDocument();
    ask.mockResolvedValue(
      answer({ permission: "EDIT", traces_permission: "EDIT" }),
    );
    submit();
    await waitFor(() =>
      expect(screen.queryByText("Traces")).not.toBeInTheDocument(),
    );
    expect(await screen.findByText("EDIT")).toBeInTheDocument();
  });

  it("does not name a reason the server left out", async () => {
    ask.mockResolvedValue(
      answer({ permission: "READ", source: null, groups: [] }),
    );
    open("?user=alice&type=experiment&resource=7");
    expect(await screen.findByText(/could not tell/)).toBeInTheDocument();
  });

  it("does not call a granted permission refused by the workspace", async () => {
    ask.mockResolvedValue(
      answer({
        permission: "READ",
        source: "workspace",
        workspace: "team-a",
        workspace_source: null,
        groups: [],
      }),
    );
    open("?user=alice&type=experiment&resource=7");
    await screen.findByText("READ");
    expect(screen.queryByText(/gives no access/)).not.toBeInTheDocument();
  });

  it("ignores parameters that are not part of a question", () => {
    open("?utm=x");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("follows Back to the previous question", async () => {
    open("?user=alice&type=experiment&resource=7");
    await screen.findByText("READ");
    type("Type", "prompt");
    type(/^Name/, "greeting");
    submit();
    await waitFor(() =>
      expect(screen.getByTestId("address")).toHaveTextContent("greeting"),
    );
    expect(screen.getByLabelText(/^Name/)).toHaveValue("greeting");
    fireEvent.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() =>
      expect(screen.getByLabelText(/^Experiment/)).toHaveValue("churn (ID 7)"),
    );
    expect(ask.mock.lastCall?.[0]).toMatchObject({ resource: "7" });
  });

  it("says that a workspace refused, not that it gave a permission", async () => {
    ask.mockResolvedValue(
      answer({
        permission: "NO_PERMISSIONS",
        source: "workspace",
        workspace: "team-a",
        workspace_source: null,
        groups: [],
      }),
    );
    open("?user=alice&type=experiment&resource=7");
    expect(
      await screen.findByText(
        "The workspace team-a gives no access to this resource.",
      ),
    ).toBeInTheDocument();
  });

  it("ties the error to the field and moves there", () => {
    open();
    type(/^Experiment/, "typo");
    submit();
    const field = screen.getByLabelText(/^Experiment/);
    expect(field).toHaveFocus();
    expect(field).toHaveAccessibleDescription(/Pick an experiment/);
    expect(field).toBeInvalid();
  });

  describe("for a user who is not an administrator", () => {
    beforeEach(() => {
      state.user = { username: "alice", is_admin: false };
    });

    it("asks about themselves only", async () => {
      open();
      expect(
        screen.getByRole("heading", { name: "Check my access" }),
      ).toBeInTheDocument();
      expect(screen.queryByLabelText(/^User/)).toBeNull();
      type(/^Experiment/, "7");
      submit();
      await waitFor(() =>
        expect(screen.getByRole("status")).toHaveTextContent(
          "You have READ on",
        ),
      );
      expect(ask.mock.calls[0][0].username).toBeUndefined();
      expect(screen.queryByRole("link")).toBeNull();
    });

    it("does not say whether a resource they cannot see exists", async () => {
      ask.mockResolvedValue(
        answer({ permission: "NO_PERMISSIONS", source: null, groups: [] }),
      );
      open("?type=experiment&resource=99");
      await waitFor(() =>
        expect(screen.getByRole("status")).toHaveTextContent(
          "You have no access to",
        ),
      );
      expect(screen.getByText(/or it does not exist/)).toBeInTheDocument();
    });

    it("cannot follow a link about someone else", () => {
      open("?user=bob&type=experiment&resource=7");
      expect(ask).not.toHaveBeenCalled();
      expect(screen.getByRole("status")).toHaveTextContent(
        /cannot be answered here/,
      );
    });

    it.each([
      [false, 0],
      [true, 1],
    ])(
      "links to a scorer's experiment only when its MANAGE is the experiment's (%s)",
      async (inherited, links) => {
        ask.mockResolvedValue(
          answer({
            resource_type: "scorer",
            scorer_name: "tone",
            permission: "MANAGE",
            inherited_from_experiment: inherited,
          }),
        );
        open("?type=scorer&resource=7&scorer=tone");
        await screen.findByText("MANAGE");
        expect(screen.queryAllByRole("link")).toHaveLength(links);
      },
    );
  });
});
