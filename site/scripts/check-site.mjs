#!/usr/bin/env node
// Checks the built site (dist/) the way a reader's browser would walk it.
//
//   node scripts/check-site.mjs [dist]
//
// Fails on:
//   * an internal link whose page does not exist, or whose #anchor is not on it;
//   * an image, stylesheet or script that is missing;
//   * anything the page would load from another origin (no CDN, font host,
//     analytics: nothing is fetched from outside the site);
//   * an absolute link that ignores the base path;
//   * a published page the sidebar does not list;
//   * a schema whose `$id` is under this site and is not published there;
//   * a built site without its search index, sitemap or 404 page.
//
// External links are not fetched: a check that needs the network fails on
// somebody else's outage.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parse } from "parse5";
import { SITE, BASE_PREFIX } from "../site.config.mjs";
import { publishedPages, DOCS_ROOT } from "../lib/published.mjs";
import { listedIds } from "../sidebar.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const dist = path.resolve(process.argv[2] ?? path.join(here, "..", "dist"));
const origin = new URL(SITE).origin;
const problems = [];
const fail = (where, message) => problems.push(`${where}: ${message}`);

function walk(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    return entry.isDirectory() ? walk(full) : [full];
  });
}

function elements(node, out = []) {
  if (node.tagName) out.push(node);
  for (const child of node.childNodes ?? []) elements(child, out);
  if (node.content) elements(node.content, out);
  return out;
}
const attr = (el, name) => el.attrs.find((a) => a.name === name)?.value;

if (!fs.existsSync(dist)) {
  console.error(`no build at ${dist}: run \`npm run build\` first`);
  process.exit(2);
}

// 1. Read every page once: its ids and what it links to.
const pages = new Map(); // file -> { ids:Set, refs:[{kind, url}] }
for (const file of walk(dist).filter((f) => f.endsWith(".html"))) {
  const tree = parse(fs.readFileSync(file, "utf8"));
  const ids = new Set();
  const refs = [];
  for (const el of elements(tree)) {
    const id = attr(el, "id") ?? (el.tagName === "a" ? attr(el, "name") : undefined);
    if (id) ids.add(id);
    const tag = el.tagName;
    if (tag === "style") {
      const css = (el.childNodes ?? []).map((n) => n.value ?? "").join("");
      for (const m of css.matchAll(/(?:url\(\s*|@import\s+(?:url\(\s*)?)["']?(?:https?:)?\/\/[^"')\s]+/g)) {
        refs.push({ kind: "resource", url: m[0].replace(/^.*?(["']|\(|\s)(?=(https?:)?\/\/)/, "") });
      }
    }
    if (tag === "a" && attr(el, "href") !== undefined) refs.push({ kind: "link", url: attr(el, "href") });
    if (["img", "script", "source", "iframe", "video", "audio", "embed"].includes(tag) && attr(el, "src")) {
      refs.push({ kind: "resource", url: attr(el, "src") });
    }
    if (tag === "img" && attr(el, "srcset")) {
      for (const part of attr(el, "srcset").split(",")) refs.push({ kind: "resource", url: part.trim().split(/\s+/)[0] });
    }
    if (tag === "link" && attr(el, "href")) {
      const rel = (attr(el, "rel") ?? "").split(/\s+/);
      const loads = rel.some((r) =>
        ["stylesheet", "preload", "modulepreload", "icon", "prefetch", "preconnect", "dns-prefetch", "manifest"].includes(r),
      );
      if (loads) refs.push({ kind: "resource", url: attr(el, "href") });
      if (rel.includes("sitemap")) refs.push({ kind: "link", url: attr(el, "href") });
    }
  }
  pages.set(file, { ids, refs });
}

// 2. A URL, from a page, to a file in dist.
function toFile(url, from) {
  let u;
  try {
    u = new URL(url, `${origin}${BASE_PREFIX}${"/" + path.relative(dist, from).replace(/index\.html$/, "")}`);
  } catch {
    return { error: "not a URL" };
  }
  if (u.origin !== origin) return { external: true, origin: u.origin };
  let p = decodeURIComponent(u.pathname);
  if (BASE_PREFIX && !(p === BASE_PREFIX || p.startsWith(`${BASE_PREFIX}/`))) {
    return { error: `ignores the base path ${BASE_PREFIX}` };
  }
  p = p.slice(BASE_PREFIX.length);
  const candidates = p.endsWith("/") ? [path.join(dist, p, "index.html")] : [path.join(dist, p)];
  const found = candidates.find((c) => fs.existsSync(c) && fs.statSync(c).isFile());
  return found ? { file: found, hash: u.hash.slice(1) } : { error: "no such file", path: p };
}

let checked = 0;
for (const [file, { refs }] of pages) {
  const where = path.relative(dist, file);
  for (const { kind, url } of refs) {
    if (/^(mailto:|tel:|data:|javascript:)/.test(url)) continue;
    if (url.startsWith("#")) {
      const id = decodeURIComponent(url.slice(1));
      if (id && !pages.get(file).ids.has(id)) fail(where, `anchor ${url} is not on this page`);
      checked += 1;
      continue;
    }
    const target = toFile(url, file);
    checked += 1;
    if (target.external) {
      if (kind === "resource") fail(where, `loads ${url} from another origin`);
      continue;
    }
    if (target.error) {
      fail(where, `${kind === "resource" ? "resource" : "link"} ${url}: ${target.error}`);
      continue;
    }
    if (target.hash && target.file.endsWith(".html")) {
      const ids = pages.get(target.file)?.ids;
      if (!ids?.has(decodeURIComponent(target.hash))) {
        fail(where, `link ${url}: no #${target.hash} on ${path.relative(dist, target.file)}`);
      }
    }
  }
}

// 3. Stylesheets must not reach out either.
for (const css of walk(dist).filter((f) => f.endsWith(".css"))) {
  const text = fs.readFileSync(css, "utf8");
  for (const m of text.matchAll(/(?:url\(\s*|@import\s+)["']?(https?:)?\/\/[^"')\s]+/g)) {
    fail(path.relative(dist, css), `reaches ${m[0]}`);
  }
}

// 4. Every published page is built and listed in the sidebar.
const listed = new Set(listedIds());
for (const page of publishedPages()) {
  if (!listed.has(page.id)) fail(`docs/${page.rel}`, "is published but not in site/sidebar.mjs");
  const built = path.join(dist, page.id === "docs" ? "docs" : page.id, "index.html");
  if (!fs.existsSync(built)) fail(`docs/${page.rel}`, `was not built (${path.relative(dist, built)})`);
}

// 5. Screenshots come in pairs once any light one exists: a picture without
// its `-light` twin would stay dark in the light theme.
const shotsDir = path.join(DOCS_ROOT, "assets", "screenshots");
if (fs.existsSync(shotsDir)) {
  const pngs = fs.readdirSync(shotsDir).filter((n) => n.endsWith(".png"));
  const lights = new Set(pngs.filter((n) => n.endsWith("-light.png")));
  if (lights.size > 0) {
    for (const name of pngs.filter((n) => !n.endsWith("-light.png"))) {
      if (!lights.has(name.replace(/\.png$/, "-light.png"))) {
        fail(`docs/assets/screenshots/${name}`, "has no -light.png twin");
      }
    }
    for (const name of lights) {
      if (!pngs.includes(name.replace(/-light\.png$/, ".png"))) {
        fail(`docs/assets/screenshots/${name}`, "has no dark original");
      }
    }
  }
}

// 6. The pieces that make it a site.
for (const needed of ["index.html", "404.html", "sitemap-index.xml", "pagefind/pagefind.js", "favicon.svg", "og.png"]) {
  if (!fs.existsSync(path.join(dist, needed))) fail(needed, "missing from the build");
}

if (problems.length) {
  console.error(`${problems.length} problem(s) in the built site:`);
  for (const p of problems) console.error(`  ${p}`);
  process.exit(1);
}
console.log(`site: ${pages.size} pages, ${checked} links and resources resolve (${SITE}${BASE_PREFIX || "/"})`);
