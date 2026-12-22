import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { DeleteGroupModal } from "./delete-group-modal";
import * as entityService from "../../../core/services/entity-service";
import * as useToastModule from "../../../shared/components/toast/use-toast";

vi.mock("../../../core/services/entity-service");
vi.mock("../../../shared/components/toast/use-toast");

describe("DeleteGroupModal", () => {
  const showToast = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    vi.spyOn(useToastModule, "useToast").mockReturnValue({
      showToast,
      removeToast: vi.fn(),
    } as unknown as ReturnType<typeof useToastModule.useToast>);
  });

  const renderModal = (onDeleted = vi.fn(), directoryManaged = false) =>
    render(
      <DeleteGroupModal
        isOpen={true}
        onClose={vi.fn()}
        onDeleted={onDeleted}
        groupName="data-team"
        directoryManaged={directoryManaged}
      />,
    );

  it("shows that a directory manages the group", () => {
    renderModal(vi.fn(), true);
    expect(screen.getByText(/directory-managed/)).toBeInTheDocument();
  });

  it("does not claim directory management for a manual group", () => {
    renderModal();
    expect(screen.queryByText(/directory-managed/)).not.toBeInTheDocument();
  });

  it("deletes without the override by default", async () => {
    vi.spyOn(entityService, "deleteGroup").mockResolvedValue({ message: "ok" });
    const onDeleted = vi.fn();
    renderModal(onDeleted);

    fireEvent.click(screen.getByRole("button", { name: "Delete group" }));

    await waitFor(() => {
      expect(entityService.deleteGroup).toHaveBeenCalledWith(
        "data-team",
        false,
      );
    });
    expect(onDeleted).toHaveBeenCalled();
    expect(showToast).toHaveBeenCalledWith(
      'Group "data-team" deleted',
      "success",
    );
  });

  it("passes admin_override when the switch is on", async () => {
    vi.spyOn(entityService, "deleteGroup").mockResolvedValue({ message: "ok" });
    renderModal();

    fireEvent.click(screen.getByText("Override ownership guard"));
    fireEvent.click(screen.getByRole("button", { name: "Delete group" }));

    await waitFor(() => {
      expect(entityService.deleteGroup).toHaveBeenCalledWith("data-team", true);
    });
  });

  it("shows an error toast and keeps the modal on failure", async () => {
    vi.spyOn(entityService, "deleteGroup").mockRejectedValue(new Error("boom"));
    const onDeleted = vi.fn();
    renderModal(onDeleted);

    fireEvent.click(screen.getByRole("button", { name: "Delete group" }));

    await waitFor(() => {
      expect(showToast).toHaveBeenCalledWith(expect.any(String), "error");
    });
    expect(onDeleted).not.toHaveBeenCalled();
  });
});
