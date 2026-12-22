import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SearchableSelect } from "./searchable-select";
import {
  mergeOptions,
  nameOptions,
  userOptions,
} from "../utils/picker-options";

const options = userOptions([
  { username: "f8085", display_name: "Jane Smith" },
  { username: "bob", display_name: null },
]);

function Picker() {
  const [value, setValue] = useState<string | null>(null);
  return (
    <>
      <SearchableSelect
        id="user"
        label="User"
        options={options}
        value={value}
        onChange={setValue}
      />
      <button onClick={() => setValue(null)}>reset</button>
      <button onClick={() => setValue("f8085")}>choose Jane</button>
      <output>{value ?? "none"}</output>
    </>
  );
}

describe("SearchableSelect", () => {
  it("shows the value its parent sets, and clears when the parent resets it", () => {
    render(<Picker />);
    const input = screen.getByRole("combobox");
    fireEvent.click(screen.getByText("choose Jane"));
    expect(input).toHaveValue("Jane Smith (f8085)");
    fireEvent.click(screen.getByText("reset"));
    expect(input).toHaveValue("");
  });

  it("keeps the text while typing takes a picked value away", () => {
    render(<Picker />);
    const input = screen.getByRole("combobox");
    fireEvent.change(input, { target: { value: "f8085" } });
    expect(screen.getByRole("status")).toHaveTextContent("f8085");
    fireEvent.change(input, { target: { value: "f80" } });
    expect(input).toHaveValue("f80");
    expect(screen.getByRole("status")).toHaveTextContent("none");
  });
});

describe("mergeOptions", () => {
  it("sorts across the lists it joins", () => {
    const merged = mergeOptions(options, nameOptions(["alpha-svc"]));
    expect(merged.map((o) => o.value)).toEqual(["alpha-svc", "bob", "f8085"]);
  });
});
