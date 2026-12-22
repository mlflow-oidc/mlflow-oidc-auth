import { describe, expect, it } from "vitest";
import type { PermissionLevel } from "../types/entity";
import { traceLimitOf, traceLimitToSave, tracesText } from "./trace-limit";

const row = (
  permission: PermissionLevel,
  traces_permission?: string,
  traces_limit?: string | null,
) => ({ permission, traces_permission, traces_limit });

describe("a grant's row", () => {
  it.each([
    ["EDIT", "INHERIT", "Follows experiment", "INHERIT"],
    ["EDIT", "READ", "Read only", "READ"],
    ["EDIT", "NO_PERMISSIONS", "No access", "NO_PERMISSIONS"],
    ["EDIT", "SOMETHING", "No access", "NO_PERMISSIONS"],
    ["MANAGE", "READ", "Follows experiment", "READ"],
    ["NO_PERMISSIONS", "INHERIT", "No access", "INHERIT"],
  ] as const)("%s with limit %s reads %s", (permission, limit, text, start) => {
    expect(tracesText(row(permission, limit))).toBe(text);
    expect(traceLimitOf(row(permission, limit))).toBe(start);
  });

  it("has no trace limit for another resource", () => {
    expect(traceLimitOf(row("EDIT"))).toBeUndefined();
  });
});

describe("a row of a user's experiments", () => {
  it.each([
    ["EDIT", "EDIT", null, "Follows experiment", "INHERIT"],
    ["EDIT", "NO_PERMISSIONS", null, "No access", "NO_PERMISSIONS"],
    // Two groups: USE, and EDIT with traces READ.
    ["EDIT", "USE", null, "Read only", "READ"],
    ["READ", "READ", "READ", "Read only", "READ"],
    ["READ", "READ", "INHERIT", "Follows experiment", "INHERIT"],
    ["MANAGE", "MANAGE", "READ", "Follows experiment", "READ"],
  ] as const)(
    "%s with traces %s and limit %s reads %s",
    (permission, traces, limit, text, start) => {
      expect(tracesText(row(permission, traces, limit))).toBe(text);
      expect(traceLimitOf(row(permission, traces, limit))).toBe(start);
    },
  );
});

describe("the limit to send", () => {
  it.each([
    ["experiments", "EDIT", "READ", "INHERIT", "READ"],
    ["experiments", "EDIT", "INHERIT", "READ", "INHERIT"],
    ["experiments", "EDIT", "INHERIT", undefined, "INHERIT"],
    ["experiments", "EDIT", "READ", "READ", undefined],
    ["experiments", "MANAGE", "READ", "INHERIT", undefined],
    ["experiments", "NO_PERMISSIONS", "READ", "INHERIT", undefined],
    ["models", "EDIT", "READ", "INHERIT", undefined],
  ] as const)(
    "%s at %s: %s chosen from %s sends %s",
    (type, permission, limit, initial, sent) => {
      expect(traceLimitToSave(type, permission, limit, initial)).toBe(sent);
    },
  );
});
