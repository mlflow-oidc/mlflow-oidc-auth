import { defineRouteMiddleware } from "@astrojs/starlight/route-data";

type Item = { children?: Item[] };
const count = (items: Item[] = []): number =>
  items.reduce((n, item) => n + 1 + count(item.children), 0);

// "On this page" is a column that costs width; a page with fewer than three
// headings does not need one. (The first item is the page's own "Overview".)
export const onRequest = defineRouteMiddleware((context) => {
  const route = context.locals.starlightRoute;
  if (route.toc && count(route.toc.items as Item[]) - 1 < 3) route.toc = undefined;
});
