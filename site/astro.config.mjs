// @ts-check
import { defineConfig } from "astro/config";
import starlight from "@astrojs/starlight";
import mdx from "@astrojs/mdx";
import { unified } from "@astrojs/markdown-remark";
import { SITE, BASE, REPO_URL, REPO_BRANCH } from "./site.config.mjs";
import { sidebar } from "./sidebar.mjs";
import { remarkDropTitle, remarkDocLinks, remarkMermaid } from "./lib/remark-docs.mjs";

export default defineConfig({
  site: SITE,
  base: BASE,
  trailingSlash: "always",
  build: { format: "directory" },
  // Unified rather than the default processor: the three plugins below are
  // remark plugins. Starlight registers its own transforms for either.
  markdown: {
    processor: unified({
      remarkPlugins: [remarkDropTitle, remarkDocLinks, remarkMermaid],
    }),
  },
  vite: {
    // The collection, the font and the screenshots live outside site/.
    server: { fs: { allow: [".."] } },
  },
  integrations: [
    starlight({
      title: "MLflow Access Control",
      description:
        "Authentication and access control for MLflow: SSO (OIDC, SAML), SCIM provisioning, service accounts and per-resource permissions. Not affiliated with the MLflow Project, Databricks, the Linux Foundation, or LF Projects, LLC.",
      logo: {
        dark: "./src/assets/logo-dark.svg",
        light: "./src/assets/logo-light.svg",
        alt: "",
      },
      favicon: "/favicon.svg",
      social: [{ icon: "github", label: "GitHub", href: REPO_URL }],
      // docs/ is read in place: tell Starlight's Markdown transforms (asides,
      // heading links) to run on it.
      markdown: { processedDirs: ["../docs"] },
      sidebar: sidebar(),
      routeMiddleware: "./src/route-middleware.ts",
      lastUpdated: true,
      // Starlight appends the entry's path from this project's root
      // ("../docs/guide/tour.md"), so the base ends in site/ and the ".." takes
      // it back out. Dates come from git: CI must check out the full history.
      editLink: { baseUrl: `${REPO_URL}/edit/${REPO_BRANCH}/site/` },
      customCss: ["./src/styles/starlight.css"],
      components: { Footer: "./src/components/Footer.astro" },
      head: [
        {
          // Marks a diagram wider than its box so it can say it scrolls and be
          // reached with the keyboard.
          tag: "script",
          content:
            'addEventListener("DOMContentLoaded",function(){var m=function(){document.querySelectorAll(".diagram").forEach(function(d){var s=d.scrollWidth>d.clientWidth+1;d.toggleAttribute("data-scrolls",s);if(s){d.tabIndex=0;d.setAttribute("role","region");d.setAttribute("aria-label","Diagram, scrolls sideways")}else{d.removeAttribute("tabindex");d.removeAttribute("role");d.removeAttribute("aria-label")}})};m();addEventListener("resize",m)})',
        },
        { tag: "meta", attrs: { property: "og:image", content: `${SITE}${BASE === "/" ? "" : BASE}/og.png` } },
        { tag: "meta", attrs: { property: "og:image:width", content: "1200" } },
        { tag: "meta", attrs: { property: "og:image:height", content: "630" } },
        { tag: "meta", attrs: { name: "twitter:card", content: "summary_large_image" } },
        { tag: "meta", attrs: { name: "twitter:image", content: `${SITE}${BASE === "/" ? "" : BASE}/og.png` } },
      ],
      expressiveCode: {
        themes: ["github-dark-dimmed", "github-light"],
        // No window dots or title bar: a code block is a box, as in the app.
        defaultProps: { frame: "none" },
        styleOverrides: { borderRadius: "8px" },
      },
    }),
    mdx(),
  ],
});
