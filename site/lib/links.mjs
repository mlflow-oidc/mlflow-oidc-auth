// Turning a link written for GitHub (a relative file path) into a link for the
// site. Authors write `../reference/cli.md#install`; GitHub follows it, and so
// does the site, under whatever base path the site is served from.
import fs from "node:fs";
import path from "node:path";
import { BASE_PREFIX, REPO_URL, REPO_BRANCH } from "../site.config.mjs";
import { DOCS_ROOT, REPO_ROOT, idOf, publishedPages } from "./published.mjs";

const SCHEME = /^([a-z][a-z0-9+.-]*:|\/\/)/i;
const IMAGE = /\.(png|jpe?g|gif|svg|webp|avif)$/i;

let pageSet;
function pages() {
  pageSet ??= new Set(publishedPages().map((p) => p.file));
  return pageSet;
}

/** The URL path (with base) of a published page id. */
export function pagePath(id) {
  return id === "docs" ? `${BASE_PREFIX}/docs/` : `${BASE_PREFIX}/${id}/`;
}

/** Where a repository file lives on GitHub. */
export function githubUrl(absFile) {
  const rel = path.relative(REPO_ROOT, absFile).split(path.sep).join("/");
  const kind = fs.existsSync(absFile) && fs.statSync(absFile).isDirectory() ? "tree" : "blob";
  return `${REPO_URL}/${kind}/${REPO_BRANCH}/${rel}`;
}

/**
 * The href to use in the built page for a link found in `fromFile`, or `null`
 * to leave the link alone (external, anchor-only, absolute path, an image
 * that Astro handles). Throws for a link to a file that does not exist.
 */
export function rewriteHref(fromFile, href, { image = false } = {}) {
  if (!href || href.startsWith("#") || href.startsWith("//") || SCHEME.test(href)) return null;
  const match = href.match(/^([^#?]*)(\?[^#]*)?(#.*)?$/);
  const rawPath = decodeURI(match[1]);
  const hash = match[3] ?? "";
  if (!rawPath) return null;

  // A leading slash is the old site's way of writing a path from docs/.
  const target = rawPath.startsWith("/")
    ? path.join(DOCS_ROOT, rawPath)
    : path.resolve(path.dirname(fromFile), rawPath);
  const rel = path.relative(REPO_ROOT, fromFile);
  if (!fs.existsSync(target)) {
    throw new Error(`${rel}: link to "${href}" does not resolve to a file`);
  }
  if (image) return null;
  if (pages().has(target)) {
    return pagePath(idOf(path.relative(DOCS_ROOT, target).split(path.sep).join("/"))) + hash;
  }
  // A directory under docs/ with no page of its own, a design record, a source
  // file, a screenshot linked as a link: GitHub shows it.
  if (IMAGE.test(target) && target.startsWith(DOCS_ROOT)) {
    return `${REPO_URL}/blob/${REPO_BRANCH}/${path.relative(REPO_ROOT, target).split(path.sep).join("/")}`;
  }
  return githubUrl(target) + hash;
}
