import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import { EditPermissionModal } from "./edit-permission-modal";
import type { AnyPermissionItem } from "../../../shared/types/entity";

describe("EditPermissionModal", () => {
  it("renders correctly for regular permission", () => {
    const item = {
      name: "test",
      permission: "READ" as const,
      kind: "user" as const,
    };
    render(
      <EditPermissionModal
        isOpen={true}
        onClose={() => {}}
        onSave={vi.fn()}
        item={item}
        username="testuser"
        type="experiments"
      />,
    );

    expect(
      screen.getByText(/Edit Experiment.* test permissions/),
    ).toBeInTheDocument();
  });

  it("calls onSave with new permission", async () => {
    const onSave = vi.fn();
    const item = {
      name: "test",
      permission: "READ" as const,
      kind: "user" as const,
    };
    render(
      <EditPermissionModal
        isOpen={true}
        onClose={() => {}}
        onSave={onSave}
        item={item}
        username="testuser"
        type="experiments"
      />,
    );

    const select = screen.getByLabelText("Permission Level*");
    fireEvent.change(select, { target: { value: "EDIT" } });

    fireEvent.click(screen.getByText("Ok"));

    await waitFor(() => {
      expect(onSave).toHaveBeenCalledWith("EDIT");
    });
  });

  it("handles regex rule display", () => {
    const item = {
      regex: ".*",
      priority: 1,
      permission: "READ" as const,
      kind: "regex" as const,
      id: 1,
    };
    render(
      <EditPermissionModal
        isOpen={true}
        onClose={() => {}}
        onSave={vi.fn()}
        item={item}
        username="testuser"
        type="experiments"
      />,
    );
    expect(screen.getByText("Manage Regex Rule .*")).toBeInTheDocument();
    expect(screen.getByDisplayValue(".*")).toBeInTheDocument();
  });

  it("does not default an unrecognized permission to READ, and blocks saving until a level is picked", () => {
    const onSave = vi.fn();
    const item = {
      name: "test",
      permission: "OWNER",
      kind: "user",
    } as unknown as AnyPermissionItem;
    render(
      <EditPermissionModal
        isOpen={true}
        onClose={() => {}}
        onSave={onSave}
        item={item}
        username="testuser"
        type="experiments"
      />,
    );

    const select = screen.getByLabelText("Permission Level*");
    expect(select).toHaveValue("");
    expect(screen.getByRole("button", { name: "Ok" })).toBeDisabled();

    fireEvent.change(select, { target: { value: "EDIT" } });
    expect(screen.getByRole("button", { name: "Ok" })).toBeEnabled();
    fireEvent.click(screen.getByText("Ok"));
    expect(onSave).toHaveBeenCalledWith("EDIT");
  });
});
