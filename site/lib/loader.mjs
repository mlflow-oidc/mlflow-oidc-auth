// The docs collection: ../docs read in place, restricted to what is published,
// ids shaped as URLs (`docs/guide/tour`), and a title for a page that has no
// frontmatter yet (taken from its first `# Heading`).
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { glob } from "astro/loaders";
import { DOCS_ROOT, REPO_ROOT, PATTERN } from "./published.mjs";

/** When each file under docs/ last changed, from git: `{ absolute path: Date }`.
 * Starlight only does this for its own content folder. Empty when there is no
 * history (a source tarball); a shallow clone dates everything to its tip, so
 * CI checks out the full history. */
function lastChanged() {
  const log = spawnSync("git", ["log", "--format=t:%ct", "--name-only", "-z", "--", "docs"], {
    cwd: REPO_ROOT,
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
  });
  const dates = new Map();
  if (log.error || log.status !== 0) return dates;
  let when = 0;
  for (const raw of log.stdout.split("\0")) {
    const entry = raw.replace(/^\n/, "");
    if (!entry) continue;
    if (/^t:\d+$/.test(entry)) when = Number(entry.slice(2)) * 1000;
    else if (!dates.has(entry)) dates.set(entry, new Date(when));
  }
  return dates;
}

export function titleFromBody(text) {
  const body = text.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, "");
  const match = body.match(/^#\s+(.+?)\s*#*\s*$/m);
  return match ? match[1].replace(/[`*_]/g, "").trim() : undefined;
}

export function docsLoader() {
  const dates = lastChanged();
  const inner = (context) =>
    glob({
      base: DOCS_ROOT,
      pattern: PATTERN,
      generateId: ({ entry }) => {
        const noExt = entry.replace(/\.mdx?$/, "");
        return noExt === "README" ? "docs" : `docs/${noExt}`;
      },
    }).load({
      ...context,
      parseData: async (props) => {
        const data = { ...props.data };
        if (!data.title && props.filePath) {
          const text = fs.readFileSync(props.filePath, "utf8");
          const title = titleFromBody(text);
          if (!title) throw new Error(`${props.filePath}: no title in the frontmatter and no # heading`);
          data.title = title;
        }
        const changed = props.filePath && dates.get(path.relative(REPO_ROOT, props.filePath));
        if (changed && data.lastUpdated === undefined) data.lastUpdated = changed;
        return context.parseData({ ...props, data });
      },
    });
  return { name: "mlflow-oidc-auth-docs", load: inner };
}
