import { render, screen } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import { RuleModeBadge } from "./rule-mode-badge";
import type { WorkspaceRuleMode } from "../../../shared/types/entity";
import { _resetUnknownValueWarningsForTests } from "../../../shared/utils/known-value";

describe("RuleModeBadge", () => {
  it("labels a report rule and says it writes nothing", () => {
    render(<RuleModeBadge mode="report" />);
    const badge = screen.getByText("Report");
    expect(badge).toHaveAttribute(
      "title",
      expect.stringContaining("writes nothing"),
    );
    expect(badge.className).toContain("amber");
  });

  it("labels an enforced rule", () => {
    render(<RuleModeBadge mode="enforce" />);
    const badge = screen.getByText("Enforce");
    expect(badge.className).toContain("green");
  });

  it("shows an unknown mode as its raw text, neutral, and warns once", () => {
    _resetUnknownValueWarningsForTests();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const { rerender } = render(
      <RuleModeBadge mode={"audit" as unknown as WorkspaceRuleMode} />,
    );
    const badge = screen.getByText("audit");
    expect(badge.className).toContain("gray");
    rerender(<RuleModeBadge mode={"audit" as unknown as WorkspaceRuleMode} />);
    expect(warn).toHaveBeenCalledTimes(1);
    warn.mockRestore();
  });
});
