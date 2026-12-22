import { beforeEach, describe, expect, it, vi } from "vitest";
import { _resetUnknownValueWarningsForTests, lookupKnown } from "./known-value";

describe("lookupKnown", () => {
  const table = { a: "A!" };

  beforeEach(() => {
    _resetUnknownValueWarningsForTests();
  });

  it("returns the entry of a known value without warning", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(lookupKnown(table, "a", "thing", (v) => v)).toBe("A!");
    expect(warn).not.toHaveBeenCalled();
    warn.mockRestore();
  });

  it("falls back for an unknown value, and warns once per value", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(lookupKnown(table, "b", "thing", (v) => `raw:${v}`)).toBe("raw:b");
    expect(lookupKnown(table, "b", "thing", (v) => v)).toBe("b");
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0][0]).toContain('thing "b"');
    warn.mockRestore();
  });

  it("does not treat inherited keys as known", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    expect(lookupKnown(table, "toString", "thing", (v) => v)).toBe("toString");
    warn.mockRestore();
  });
});
