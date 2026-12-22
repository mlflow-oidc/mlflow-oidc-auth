import { describe, expect, it } from "vitest";
import { explainSource } from "./explain-source";
import { isResourceType, resolveResource } from "./resource-types";

describe("resolveResource", () => {
  const experiments = [
    { id: "1", label: "churn (ID 1)" },
    { id: "2", label: "shared (ID 2)" },
    { id: "3", label: "shared (ID 3)" },
  ];

  it.each([
    ["a suggestion", "shared (ID 3)", "3"],
    ["an ID", " 2 ", "2"],
    ["the only experiment of a name", "churn", "1"],
    ["a name two experiments share", "shared", null],
    ["an ID that is not listed", "42", "42"],
    ["a name that is not listed", "secret", null],
    ["nothing", "  ", null],
  ])("resolves %s of an experiment", (_, text, id) => {
    expect(resolveResource("experiment", text, experiments)).toBe(id);
    expect(resolveResource("scorer", text, experiments)).toBe(id);
  });

  it("takes any name of a type the API names by name", () => {
    expect(resolveResource("prompt", " not listed ", [])).toBe("not listed");
  });
});

describe("isResourceType", () => {
  it.each(["toString", "__proto__", "", null])("refuses %s", (value) => {
    expect(isResourceType(value)).toBe(false);
  });
});

describe("explainSource", () => {
  it.each([
    ["admin", {}, /Administrators/],
    ["user", {}, /given to the user directly/],
    ["group", { groups: ["a", "b"] }, /held through a, b\./],
    ["regex", { pattern: "team-.*" }, /pattern team-\.\* on the user/],
    ["group-regex", { groups: ["a"], pattern: "x.*" }, /x\.\* on the group a/],
    ["group-regex", { groups: ["a"], pattern: null }, /^A pattern on .* a\.$/],
    ["group", { groups: [] }, /^A group permission\.$/],
    [
      "group-regex",
      { groups: [] },
      /^A pattern on one of the user's groups\.$/,
    ],
    [
      "regex",
      { groups: [], role: "analyst", pattern: null },
      /^The role analyst, given to the user\.$/,
    ],
    [
      "group-regex",
      { groups: ["a"], role: "analyst", pattern: "x.*" },
      /^The role analyst, given to the group a, with the pattern x\.\*\.$/,
    ],
    ["workspace", {}, /on the workspace team-a,/],
    ["default", {}, /default permission/],
    ["deactivated", {}, /deactivated/],
  ] as const)("explains %s", (source, rest, text) => {
    expect(
      explainSource(
        { source, ...rest } as Parameters<typeof explainSource>[0],
        "team-a",
      ),
    ).toMatch(text);
  });

  it("has nothing to say without a source", () => {
    expect(explainSource({ source: null })).toBeNull();
  });
});
