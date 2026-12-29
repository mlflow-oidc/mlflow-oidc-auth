// Where the site lives. The one place: `astro.config.mjs`, the landing page,
// the link plugin and the checker all read this, so moving the site is an
// environment change (SITE_URL, SITE_BASE), not an edit.
//
//   SITE_URL   the origin, no trailing slash
//   SITE_BASE  the path the site is served under: "/" or "/something"
//
// The defaults are the GitHub Pages project address. To preview at a root:
//   SITE_URL=https://example.com SITE_BASE=/ npm run build

const DEFAULT_SITE = "https://mlflow-oidc.github.io";
const DEFAULT_BASE = "/mlflow-oidc-auth";

export const SITE = (process.env.SITE_URL || DEFAULT_SITE).replace(/\/+$/, "");

/** "/" or "/segment[/segment]", never with a trailing slash except the root. */
function normaliseBase(value) {
  const trimmed = value.trim().replace(/^\/+|\/+$/g, "");
  return trimmed ? `/${trimmed}` : "/";
}
export const BASE = normaliseBase(process.env.SITE_BASE ?? DEFAULT_BASE);

/** BASE as a prefix for a path that starts with "/": "" at the root. */
export const BASE_PREFIX = BASE === "/" ? "" : BASE;

export const REPO_URL = "https://github.com/mlflow-oidc/mlflow-oidc-auth";
export const REPO_BRANCH = "main";
export const PYPI_URL = "https://pypi.org/project/mlflow-oidc-auth/";
