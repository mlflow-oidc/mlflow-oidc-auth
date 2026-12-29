// Which files under docs/ are published, and where each one lives.
//
// docs/ stays where it is: the content collection reads it in place. What is
// published is decided here and nowhere else (the loader, the link plugin, the
// sidebar and the checker all import this).
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const SITE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const REPO_ROOT = path.resolve(SITE_ROOT, "..");
export const DOCS_ROOT = path.join(REPO_ROOT, "docs");

/** Repository files, not site pages: design records. */
export const UNPUBLISHED = ["design/**"];

/** Globs for the content loader (relative to docs/). */
export const PATTERN = [
  "**/*.{md,mdx}",
  "!**/_*",
  ...UNPUBLISHED.map((p) => `!${p}`),
];

function isUnpublished(rel) {
  return (
    rel.split("/").some((part) => part.startsWith("_")) ||
rel.startsWith("design/")
  );
}

function walk(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    return entry.isDirectory() ? walk(full) : [full];
  });
}

/** `guide/tour.md` -> `docs/guide/tour`; the docs home (README.md) -> `docs`. */
export function idOf(rel) {
  const noExt = rel.replace(/\.mdx?$/, "");
  return noExt === "README" ? "docs" : `docs/${noExt}`;
}

/** Every published page: `{ rel, file, id }`, sorted. */
export function publishedPages() {
  return walk(DOCS_ROOT)
    .map((file) => path.relative(DOCS_ROOT, file).split(path.sep).join("/"))
    .filter((rel) => /\.mdx?$/.test(rel) && !isUnpublished(rel))
    .sort()
    .map((rel) => ({ rel, file: path.join(DOCS_ROOT, rel), id: idOf(rel) }));
}

/** Does a published page exist for this id (`docs/guide/tour`)? */
export function pageExists(id) {
  return publishedPages().some((page) => page.id === id);
}
