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
      expect(onSave).toHaveBeenCalledWith(
        "EDIT",
        undefined,
        undefined,
        undefined,
      );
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
    expect(onSave).toHaveBeenCalledWith(
      "EDIT",
      undefined,
      undefined,
      undefined,
    );
  });

  describe("the traces of an experiment", () => {
    const open = (
      permission: "READ" | "EDIT" | "MANAGE",
      traces_permission: string,
      props = {},
    ) => {
      const onSave = vi.fn();
      render(
        <EditPermissionModal
          isOpen={true}
          onClose={() => {}}
          onSave={onSave}
          item={{ name: "a", permission, kind: "user", traces_permission }}
          username="a"
          type="experiments"
          {...props}
        />,
      );
      return onSave;
    };
    const traces = () => screen.getByLabelText<HTMLSelectElement>("Traces");
    const offered = () => [...traces().options].map((o) => o.text);
    const level = (value: string) =>
      fireEvent.change(screen.getByLabelText("Permission Level*"), {
        target: { value },
      });
    const saved = async (onSave: ReturnType<typeof vi.fn>) => {
      fireEvent.click(screen.getByText("Ok"));
      await waitFor(() => expect(onSave).toHaveBeenCalled());
      return onSave.mock.calls[0] as unknown[];
    };

    it("saves the limit picked, and says what it does not cover", async () => {
      const onSave = open("EDIT", "INHERIT");
      expect(offered()).toEqual([
        "Follows experiment",
        "Read only",
        "No access",
      ]);
      fireEvent.change(traces(), { target: { value: "NO_PERMISSIONS" } });
      expect(traces()).toHaveAccessibleDescription(
        /cannot open or log traces.*copied trace text stay visible/,
      );
      expect(await saved(onSave)).toEqual([
        "EDIT",
        undefined,
        undefined,
        "NO_PERMISSIONS",
      ]);
    });

    it("keeps the limit when only the level changes", async () => {
      const onSave = open("READ", "NO_PERMISSIONS");
      level("EDIT");
      expect((await saved(onSave))[3]).toBe("NO_PERMISSIONS");
    });

    it("cannot be limited for a manager, and says why", async () => {
      const onSave = open("EDIT", "READ");
      level("MANAGE");
      expect(traces()).toBeDisabled();
      expect(traces()).toHaveValue("INHERIT");
      expect(traces()).toHaveAccessibleDescription(/cannot be limited/);
      expect((await saved(onSave))[3]).toBe("INHERIT");
    });

    it("is hidden without access to the experiment, and then left unchanged", async () => {
      const onSave = open("EDIT", "READ");
      level("NO_PERMISSIONS");
      expect(screen.queryByLabelText("Traces")).not.toBeInTheDocument();
      expect((await saved(onSave))[3]).toBeUndefined();
    });

    it("offers Read only with READ just when it is what is set", () => {
      open("READ", "READ");
      expect(offered()).toContain("Read only");
      fireEvent.change(traces(), { target: { value: "INHERIT" } });
      expect(offered()).not.toContain("Read only");
    });

    it("reads what a user ends up with as the limit behind it", () => {
      open("EDIT", "EDIT", { isEffective: true });
      expect(traces()).toHaveValue("INHERIT");
    });

    it("shows a value it does not know as no access, as the server treats it", () => {
      open("EDIT", "SOMETHING");
      expect(traces()).toHaveValue("NO_PERMISSIONS");
    });

    it("is not offered for a model", () => {
      open("EDIT", "INHERIT", { type: "models" });
      expect(screen.queryByLabelText("Traces")).not.toBeInTheDocument();
    });
  });
});
