import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, it, expect, vi } from "vitest";
import { GrantPermissionModal } from "./grant-permission-modal";

describe("GrantPermissionModal", () => {
  it("renders correctly", () => {
    render(
      <GrantPermissionModal
        isOpen={true}
        onClose={() => {}}
        onSave={vi.fn()}
        title="Grant Perms"
        label="User"
        options={["user1", "user2"]}
        type="experiments"
      />,
    );
    expect(screen.getByText("Grant Perms")).toBeInTheDocument();
    expect(screen.getByLabelText(/User/i)).toBeInTheDocument();
  });

  it("calls onSave with selected values", async () => {
    const handleSave = vi.fn();
    render(
      <GrantPermissionModal
        isOpen={true}
        onClose={() => {}}
        onSave={handleSave}
        title="Grant Perms"
        label="User"
        options={["user1"]}
        type="experiments"
      />,
    );

    const userSelect = screen.getByLabelText(/User/i);
    fireEvent.change(userSelect, { target: { value: "user1" } });

    const permSelect = screen.getByLabelText(/Permissions/i);
    fireEvent.change(permSelect, { target: { value: "EDIT" } });

    const saveBtn = screen.getByText("Save");
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(handleSave).toHaveBeenCalledWith("user1", "EDIT", "INHERIT");
    });
  });

  it("accepts a typed name that is not among the options when allowCustomValue is set", async () => {
    const handleSave = vi.fn();
    render(
      <GrantPermissionModal
        isOpen={true}
        onClose={() => {}}
        onSave={handleSave}
        title="Grant Perms"
        label="User"
        options={[]}
        type="experiments"
        allowCustomValue
      />,
    );

    const userInput = screen.getByRole("combobox", { name: /User/i });
    expect(userInput.tagName).toBe("INPUT");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

    fireEvent.change(userInput, {
      target: { value: "  colleague@example.com " },
    });
    fireEvent.click(screen.getByText("Save"));

    await waitFor(() => {
      expect(handleSave).toHaveBeenCalledWith(
        "colleague@example.com",
        "READ",
        "INHERIT",
      );
    });
  });

  it("offers the options as suggestions when allowCustomValue is set", () => {
    render(
      <GrantPermissionModal
        isOpen={true}
        onClose={() => {}}
        onSave={vi.fn()}
        title="Grant Perms"
        label="User"
        options={["user1", "user2"]}
        type="experiments"
        allowCustomValue
      />,
    );

    const input = screen.getByRole("combobox", { name: /User/i });
    const datalist = document.getElementById(input.getAttribute("list") ?? "");
    const suggestions = Array.from(
      datalist?.querySelectorAll("option") ?? [],
    ).map((o) => o.value);
    expect(suggestions).toEqual(["user1", "user2"]);
  });

  it("does not save a whitespace-only name", () => {
    const handleSave = vi.fn();
    render(
      <GrantPermissionModal
        isOpen={true}
        onClose={() => {}}
        onSave={handleSave}
        title="Grant Perms"
        label="User"
        options={[]}
        type="experiments"
        allowCustomValue
      />,
    );

    fireEvent.change(screen.getByRole("combobox", { name: /User/i }), {
      target: { value: "   " },
    });
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    fireEvent.click(screen.getByText("Save"));
    expect(handleSave).not.toHaveBeenCalled();
  });

  describe("picking from the list", () => {
    const options = [
      { label: "Jane Smith (f8085)", value: "f8085" },
      { label: "John Doe (f1234)", value: "f1234" },
      { label: "svc", value: "svc" },
    ];
    const open = (onSave = vi.fn()) => {
      render(
        <GrantPermissionModal
          isOpen={true}
          onClose={() => {}}
          onSave={onSave}
          title="Grant Perms"
          label="User"
          options={options}
          type="experiments"
        />,
      );
      return screen.getByRole("combobox", { name: /User/i });
    };
    const shown = () =>
      screen
        .getAllByRole("option", { hidden: false })
        .flatMap((o) => (o.closest('[role="listbox"]') ? [o.textContent] : []));

    it.each([
      ["jane", ["Jane Smith (f8085)"]],
      ["SMITH", ["Jane Smith (f8085)"]],
      ["Jane Smith", ["Jane Smith (f8085)"]],
      ["F12", ["John Doe (f1234)"]],
      ["j", ["Jane Smith (f8085)", "John Doe (f1234)"]],
    ])("finds a person by typing %s", (typed, expected) => {
      fireEvent.change(open(), { target: { value: typed } });
      expect(shown()).toEqual(expected);
    });

    it("saves the username of the person picked", async () => {
      const onSave = vi.fn();
      const box = open(onSave);
      fireEvent.change(box, { target: { value: "jane" } });
      fireEvent.mouseDown(screen.getByText("Jane Smith (f8085)"));
      expect(box).toHaveValue("Jane Smith (f8085)");
      fireEvent.click(screen.getByText("Save"));
      await waitFor(() =>
        expect(onSave).toHaveBeenCalledWith("f8085", "READ", "INHERIT"),
      );
    });

    it("saves nothing until someone is picked, and not after the text changes", () => {
      const box = open();
      const save = screen.getByRole("button", { name: "Save" });
      fireEvent.change(box, { target: { value: "jan" } });
      expect(save).toBeDisabled();
      fireEvent.change(box, { target: { value: "f8085" } });
      expect(save).toBeEnabled();
      fireEvent.change(box, { target: { value: "f80855" } });
      expect(save).toBeDisabled();
    });
  });
});
