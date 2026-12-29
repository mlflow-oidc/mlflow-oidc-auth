// The sidebar, in one file, grouped for someone looking for a task.
//
// A page is a path under docs/ without its extension (`permissions`); the home
// of the docs is `README`. A page that does not exist yet is left out, so the
// build passes whichever order branches land in. `npm run check` fails for a
// published page this file does not list.
import { publishedPages } from "./lib/published.mjs";

export const GROUPS = [
  {
    label: "Get started",
    pages: [["README", "Overview"], ["installation"], ["upgrading"]],
  },
  {
    label: "Authentication",
    pages: [["oidc"], ["saml-auth"], ["programmatic-access"], ["kubernetes-auth"], ["scim"]],
  },
  {
    label: "Authorization",
    pages: [
      ["permissions"],
      ["regex-and-roles"],
      ["resource-permissions"],
      ["workspaces"],
      ["admin-ui"],
    ],
  },
  {
    label: "Operations",
    pages: [
      ["deployment"],
      ["configuration"],
      ["configuration-providers"],
      ["cli"],
      ["audit"],
      ["security"],
      ["troubleshooting"],
    ],
  },
  {
    label: "Reference",
    pages: [["api-reference"], ["architecture"]],
  },
  {
    label: "Contributing",
    pages: [["development"], ["performance-baseline"], ["agentic-development"]],
  },
];

const idOf = (page) => (page === "README" ? "docs" : `docs/${page}`);

/** Every page the sidebar lists, as ids. */
export function listedIds() {
  return GROUPS.flatMap((group) => group.pages.map(([page]) => idOf(page)));
}

/** Starlight's `sidebar` option: only the pages that exist. */
export function sidebar() {
  const existing = new Set(publishedPages().map((page) => page.id));
  return GROUPS.map((group) => ({
    label: group.label,
    items: group.pages
      .filter(([page]) => existing.has(idOf(page)))
      .map(([page, label]) => (label ? { slug: idOf(page), label } : { slug: idOf(page) })),
  })).filter((group) => group.items.length > 0);
}
