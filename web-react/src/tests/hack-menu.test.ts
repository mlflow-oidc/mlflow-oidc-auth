// The script the plugin injects into MLflow's own UI (mlflow_oidc_auth/hack/menu.html). It adds
// the user, Permissions and Logout entries to MLflow's sidebar, after Settings or, before a
// workspace is selected, after Docs. The sidebars below follow MLflow's markup (3.16 and later):
// an <aside> holding a <nav> whose items are <li><a>, with Docs and Settings in a trailing <div>.
// The whitespace between items is deliberate: React renders none, but the reorder used to loop
// forever on a text node between two items.
import { afterEach, describe, expect, it, vi } from "vitest";
import menuHtml from "../../../mlflow_oidc_auth/hack/menu.html?raw";

const script =
  new DOMParser().parseFromString(menuHtml, "text/html").querySelector("script")
    ?.textContent ?? "";
const ITEMS = ["Alice", "Permissions", "Logout"];

class FakeXhr {
  static DONE = 4;
  readyState = 0;
  status = 0;
  responseText = "";
  onreadystatechange: (() => void) | null = null;
  open() {}
  send() {
    this.readyState = FakeXhr.DONE;
    this.status = 200;
    this.responseText = JSON.stringify({ display_name: "Alice" });
    this.onreadystatechange?.();
  }
}

// Every observer the script creates, so each test can disconnect them: an observer left behind
// would act on the next test's DOM.
const observers: MutationObserver[] = [];
class TrackedObserver extends MutationObserver {
  constructor(callback: MutationCallback) {
    super(callback);
    observers.push(this);
  }
}

function sidebar(docsHref: string, settings: boolean): string {
  return `
    <aside><nav>
      <ul><li><a href="#/experiments">Experiments</a></li></ul>
      <div>
        <li><a href="${docsHref}" target="_blank">Docs</a></li>
        ${settings ? '<li><a href="#/settings/general">Settings</a></li>' : ""}
      </div>
    </nav></aside>`;
}

// Runs the script as the page would, once. Its DOMContentLoaded handler is called directly rather
// than through a dispatched event, which would also reach every earlier test's handler.
function run(body: string): void {
  document.body.innerHTML = body;
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  vi.stubGlobal("MutationObserver", TrackedObserver);
  const listen = vi
    .spyOn(document, "addEventListener")
    .mockImplementation(() => {});
  // The repository's own menu.html, run as the page runs it; jsdom does not execute inserted scripts.
  // eslint-disable-next-line @typescript-eslint/no-implied-eval, @typescript-eslint/no-unsafe-call
  new Function(script)();
  const onLoad = listen.mock.calls.find(
    (call) => call[0] === "DOMContentLoaded",
  )?.[1] as () => void;
  listen.mockRestore();
  onLoad();
}

/** Lets the script's mutation observers run. */
async function settle(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

function labelsAfter(link: string): string[] {
  const anchor = Array.from(document.querySelectorAll("a")).find(
    (a) => a.textContent === link,
  );
  const labels: string[] = [];
  let li = anchor?.parentElement?.nextElementSibling;
  while (li) {
    labels.push(li.textContent ?? "");
    li = li.nextElementSibling;
  }
  return labels;
}

describe("hack/menu.html", () => {
  afterEach(() => {
    observers.splice(0).forEach((observer) => observer.disconnect());
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  it.each([
    ["GenAI", "https://mlflow.org/docs/latest/genai/"],
    ["model training", "https://mlflow.org/docs/latest/ml/"],
    ["no mode", "https://mlflow.org/docs/latest/"],
    ["www", "https://www.mlflow.org/docs/latest/ml/"],
  ])(
    "anchors on the sidebar's Docs link before a workspace is selected (%s)",
    (_, docsHref) => {
      run(sidebar(docsHref, false));
      expect(labelsAfter("Docs")).toEqual(ITEMS);
    },
  );

  it("prefers Settings when it is shown", () => {
    run(sidebar("https://mlflow.org/docs/latest/ml/", true));
    expect(labelsAfter("Settings")).toEqual(ITEMS);
  });

  it("ignores docs links outside the sidebar", () => {
    run(`
      <main><ul><li><a href="https://mlflow.org/docs/latest/ml/tracking/quickstart/">Learn more</a></li></ul></main>
      ${sidebar("https://mlflow.org/docs/latest/ml/", false)}`);
    expect(labelsAfter("Learn more")).toEqual([]);
    expect(labelsAfter("Docs")).toEqual(ITEMS);
  });

  it("ignores sidebar links that are not to the docs", () => {
    run(
      `<aside><nav><div><li><a href="https://example.com/">Elsewhere</a></li></div></nav></aside>`,
    );
    expect(document.body.textContent).not.toContain("Permissions");
  });

  it("follows Settings when it appears in another list than Docs", async () => {
    run(sidebar("https://mlflow.org/docs/latest/ml/", false));
    const list = document.createElement("div");
    list.innerHTML = '<li><a href="#/settings/general">Settings</a></li>';
    document.querySelector("aside nav")?.appendChild(list);
    await settle();
    expect(labelsAfter("Settings")).toEqual(ITEMS);
    expect(labelsAfter("Docs")).toEqual([]);
  });

  it("settles when a text node lands between the anchor and the items", async () => {
    run(sidebar("https://mlflow.org/docs/latest/ml/", false));
    const anchorLi = Array.from(document.querySelectorAll("a")).find(
      (a) => a.textContent === "Docs",
    )?.parentElement;
    // A reorder that never settles moves an item on every mutation; stop it after a bound.
    // Called below with .call(this, ...), so the unbound reference is intended.
    // eslint-disable-next-line @typescript-eslint/unbound-method
    const insertBefore = Node.prototype.insertBefore;
    let moves = 0;
    vi.spyOn(Node.prototype, "insertBefore").mockImplementation(function <
      T extends Node,
    >(this: Node, node: T, child: Node | null): T {
      moves += 1;
      if (moves > 50) throw new Error("the reorder does not settle");
      return insertBefore.call(this, node, child) as T;
    });
    anchorLi?.after(document.createTextNode(" "));
    await settle();
    expect(moves).toBeLessThan(10);
    expect(labelsAfter("Docs").filter(Boolean)).toEqual(ITEMS);
  });
});
