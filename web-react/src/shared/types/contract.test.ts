import { describe, it, expect } from "vitest";
import { narrowTo, type Narrow } from "./contract";

type Row = { id: number; mode: string };
type Typed = Narrow<Row, { mode: "a" | "b" }>;

describe("narrowTo", () => {
  it("returns the value unchanged", () => {
    const row: Row = { id: 1, mode: "a" };
    expect(narrowTo<Typed>()(row)).toBe(row);
  });

  it("fails to compile when the narrowed type diverges from the response", () => {
    // Compile-time only: the calls are never made.
    const neverCalled = () => {
      // @ts-expect-error `Renamed` has no `mode`, so it is not a narrowing of it
      narrowTo<Typed>()({ id: 1, renamed: "a" });
      // @ts-expect-error `id` is a string in this response, a number in the narrowed type
      narrowTo<Typed>()({ id: "1", mode: "a" });
    };
    expect(neverCalled).toBeTypeOf("function");
  });
});
