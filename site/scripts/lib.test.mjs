// The pieces that turn docs/ into pages. They do not need a build.
import { test } from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { titleFromBody } from "../lib/loader.mjs";
import { rewriteHref } from "../lib/links.mjs";
import { DOCS_ROOT, publishedPages } from "../lib/published.mjs";
import { BASE_PREFIX } from "../site.config.mjs";

const permissions = path.join(DOCS_ROOT, "permissions.md");

test("a title comes from the first heading, after any frontmatter", () => {
  assert.equal(titleFromBody("# The `doctor`\n\ntext"), "The doctor");
  assert.equal(titleFromBody("---\ntitle: x\n---\n# Heading\n"), "Heading");
  assert.equal(titleFromBody("no heading"), undefined);
});

test("a link to a page becomes the page's URL under the base", () => {
  assert.equal(rewriteHref(permissions, "configuration.md#sessions"), `${BASE_PREFIX}/docs/configuration/#sessions`);
  assert.equal(rewriteHref(permissions, "README.md"), `${BASE_PREFIX}/docs/`);
});

test("a link to an unpublished file goes to GitHub, an external link is left alone", () => {
  assert.match(
    rewriteHref(permissions, "design/roles-and-sub-resources.md"),
    /^https:\/\/github\.com\/mlflow-oidc\/mlflow-oidc-auth\/blob\/main\/docs\/design\/roles-and-sub-resources\.md$/,
  );
  assert.match(
    rewriteHref(permissions, "../AGENTS.md"),
    /^https:\/\/github\.com\/mlflow-oidc\/mlflow-oidc-auth\/blob\/main\/AGENTS\.md$/,
  );
  assert.equal(rewriteHref(permissions, "https://example.org/a.md"), null);
  assert.equal(rewriteHref(permissions, "#section"), null);
});

test("a link to a file that is not there fails", () => {
  assert.throws(() => rewriteHref(permissions, "nothing.md"), /does not resolve/);
});

test("design records are not published, the flat docs pages are", () => {
  const ids = publishedPages().map((p) => p.rel);
  assert.ok(ids.length > 15);
  assert.ok(!ids.some((rel) => rel.startsWith("design/")));
  assert.ok(ids.includes("permissions.md") && ids.includes("README.md"));
});
