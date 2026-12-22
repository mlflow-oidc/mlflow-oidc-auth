import { render, screen } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import { RulePreview } from "./rule-preview";
import type { WorkspaceRuleChange } from "../../../shared/types/entity";
import { _resetUnknownValueWarningsForTests } from "../../../shared/utils/known-value";

describe("RulePreview", () => {
  it("says so when nothing matches", () => {
    render(<RulePreview changes={[]} />);
    expect(screen.getByTestId("rule-preview-empty")).toBeInTheDocument();
  });

  it("shows an update as previous → new", () => {
    render(
      <RulePreview
        changes={[
          {
            action: "update",
            group: "team-acme",
            workspace: "acme",
            permission: "EDIT",
            reason: null,
            previous: "READ",
            applied: false,
            rule_id: 1,
          },
        ]}
      />,
    );
    expect(screen.getByText("READ → EDIT")).toBeInTheDocument();
    expect(screen.getByText("Update")).toBeInTheDocument();
  });

  it("renders directory-supplied names as text, never as HTML", () => {
    const hostile = '<img src=x onerror="alert(1)">';
    const { container } = render(
      <RulePreview
        changes={[
          {
            action: "grant",
            group: hostile,
            workspace: "acme",
            permission: "READ",
            reason: hostile,
            previous: null,
            applied: false,
            rule_id: 1,
          },
        ]}
      />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getAllByText(hostile)).toHaveLength(2);
  });

  it("shows an unknown action as its raw text and warns once", () => {
    _resetUnknownValueWarningsForTests();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const change = {
      action: "quarantine",
      group: "team-acme",
      workspace: "acme",
      permission: null,
      reason: null,
      previous: null,
      applied: false,
      rule_id: 1,
    } as unknown as WorkspaceRuleChange;
    render(<RulePreview changes={[change, { ...change, group: "other" }]} />);
    expect(screen.getAllByText("quarantine")).toHaveLength(2);
    expect(warn).toHaveBeenCalledTimes(1);
    warn.mockRestore();
  });
});
