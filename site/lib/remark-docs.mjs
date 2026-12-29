// Remark plugins that make the files in docs/ read the same on GitHub and on
// the site. They only touch files under docs/.
import fs from "node:fs";
import path from "node:path";
import { visit } from "unist-util-visit";
import { fromHtml } from "hast-util-from-html";
import { renderMermaidSVG } from "beautiful-mermaid";
import { DOCS_ROOT } from "./published.mjs";
import { rewriteHref } from "./links.mjs";

const inDocs = (file) => Boolean(file?.path) && file.path.startsWith(`${DOCS_ROOT}/`);

/** Starlight draws the title from the frontmatter; a page that still opens
 * with `# Title` (no frontmatter yet) would show it twice. */
export function remarkDropTitle() {
  return (tree, file) => {
    if (!inDocs(file)) return;
    for (let i = 0; i < tree.children.length; i += 1) {
      const node = tree.children[i];
      if (node.type === "heading" && node.depth === 1) {
        tree.children.splice(i, 1);
        return;
      }
      if (node.type === "heading") return; // an h2 came first: no title to drop
    }
  };
}

/** `[x](../reference/cli.md#a)` -> the page's URL, under any base. Images are
 * left to Astro. A link to a file that is not there fails the build. */
export function remarkDocLinks() {
  return (tree, file) => {
    if (!inDocs(file)) return;
    visit(tree, ["link", "definition"], (node) => {
      const next = rewriteHref(file.path, node.url);
      if (next) node.url = next;
    });
    // A screenshot that has a `-light` twin is two images; the stylesheet
    // shows the one for the site's theme.
    visit(tree, "image", (node, index, parent) => {
      rewriteHref(file.path, node.url, { image: true }); // existence only
      const twin = node.url.replace(/\.png$/, "-light.png");
      if (twin === node.url || index === undefined || !parent) return;
      const target = path.resolve(path.dirname(file.path), twin);
      if (!fs.existsSync(target)) return;
      const dark = { ...node, data: { hProperties: { className: ["shot-dark"] } } };
      const light = { ...node, url: twin, data: { hProperties: { className: ["shot-light"] } } };
      parent.children.splice(index, 1, dark, light);
      return index + 2;
    });
  };
}

/** ```mermaid -> an SVG drawn now, with the site's colours as CSS variables, so
 * both themes work with no script and no library in the browser. */
export function remarkMermaid() {
  return (tree, file) => {
    if (!inDocs(file)) return;
    visit(tree, "code", (node, index, parent) => {
      if (node.lang !== "mermaid" || index === undefined) return;
      let svg;
      try {
        svg = renderMermaidSVG(node.value, {
          bg: "var(--mac-diagram-bg)",
          fg: "var(--mac-diagram-fg)",
          line: "var(--mac-diagram-line)",
          accent: "var(--mac-diagram-accent)",
          muted: "var(--mac-diagram-muted)",
          surface: "var(--mac-diagram-surface)",
          border: "var(--mac-diagram-border)",
          font: "system-ui, sans-serif",
          transparent: true,
          padding: 16,
        });
      } catch (error) {
        throw new Error(`${file.path}: a mermaid diagram does not render: ${error.message}`);
      }
      // The renderer asks Google Fonts for its font in a CSS @import. The site
      // loads nothing from outside: the system font stack is used instead.
      svg = svg.replace(/@import url\([^)]*\);?/g, "");
      // A diagram shrinks to its column while its text stays readable;
      // below that it keeps that width and the box scrolls instead.
      const width = Number(svg.match(/<svg[^>]*\swidth="([\d.]+)"/)?.[1]);
      const sizes = [...svg.matchAll(/font-size="([\d.]+)"/g)].map((m) => Number(m[1]));
      // Node labels stay at 11px or more, the smallest text (edge labels) at 10.
      const scale = sizes.length ? Math.min(1, Math.max(11 / Math.max(...sizes), 10 / Math.min(...sizes))) : 1;
      const style =
        width > 0
          ? `--w:${Math.round(width)}px;--minw:${Math.round(width * scale)}px`
          : undefined;
      const fragment = fromHtml(svg, { fragment: true });
      parent.children[index] = {
        type: "paragraph",
        children: [],
        data: {
          hName: "div",
          hProperties: { className: ["diagram"], ...(style ? { style } : {}) },
          hChildren: fragment.children,
        },
      };
    });
  };
}
