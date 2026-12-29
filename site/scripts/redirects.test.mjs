// The old-link script on the landing page, run against the built page.
//   npm run build && npm test
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import { BASE_PREFIX } from "../site.config.mjs";

const dist = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "dist");
const html = fs.readFileSync(path.join(dist, "index.html"), "utf8");
const scripts = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g)].map((m) => m[1]);
const script = scripts.find((s) => s.includes("redirectData"));
assert.ok(script, "the old-link script is on the landing page");

function go(hash) {
  const calls = [];
  const sandbox = { location: { hash, replace: (u) => calls.push(u) }, decodeURIComponent, encodeURIComponent };
  vm.runInNewContext(script, sandbox);
  return calls[0];
}
const docs = `${BASE_PREFIX}/docs/`;
const repo = "https://github.com/mlflow-oidc/mlflow-oidc-auth/blob/main/docs/";

// Every entry of the old docsify sidebar (docs/_sidebar.md, as released).
const OLD_SIDEBAR = [
  "/",
  "/installation",
  "/configuration",
  "/programmatic-access",
  "/kubernetes-auth",
  "/saml-auth",
  "/configuration-providers",
  "/permissions",
  "/workspaces",
  "/scim",
  "/architecture",
  "/admin-ui",
  "/api-reference",
  "/development",
  "/troubleshooting",
  "/performance-baseline",
  "/agentic-development",
];

for (const old of OLD_SIDEBAR) {
  test(`#${old}`, () => {
    const got = go(`#${old}`);
    if (old === "/") return assert.equal(got, docs);
    assert.equal(got, `${docs}${old.slice(1)}/`);
  });
}

test("an id becomes an anchor", () => {
  assert.equal(go("#/configuration?id=sessions"), `${docs}configuration/#sessions`);
  assert.equal(go("#/permissions?id=resolution-order"), `${docs}permissions/#resolution-order`);
});

test("a section that moved goes to its new page, anchor kept", () => {
  assert.equal(go("#/permissions?id=roles"), `${docs}regex-and-roles/#roles`);
  assert.equal(go("#/permissions?id=regex-permissions"), `${docs}regex-and-roles/#regex-permissions`);
  assert.equal(go("#/permissions?id=mcp-server-registry"), `${docs}resource-permissions/#mcp-server-registry`);
  assert.equal(go("#/permissions?id=migrating-to-deny-by-default"), `${docs}upgrading/#migrating-to-deny-by-default`);
  assert.equal(go("#/configuration?id=upgrading-to-this-release"), `${docs}upgrading/#upgrading-to-this-release`);
  assert.equal(go("#/configuration?id=public-clients"), `${docs}oidc/#public-clients`);
});

test("a design record goes to GitHub", () => {
  assert.equal(go("#/design/roles-and-sub-resources"), `${repo}design/roles-and-sub-resources.md`);
});

test("a page that is gone lands on the docs, a plain hash is left alone", () => {
  assert.equal(go("#/no/such/page"), docs);
  assert.equal(go("#features"), undefined);
  assert.equal(go(""), undefined);
});
