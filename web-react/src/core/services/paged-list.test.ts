import { describe, it, expect, vi, beforeEach } from "vitest";
import * as apiUtils from "./api-utils";
import { fetchListPage, listQueryParams } from "./paged-list";

vi.mock("./api-utils", () => ({ requestWithHeaders: vi.fn() }));

type Item = { name: string };
const items: Item[] = ["alpha", "beta", "Gamma", "delta", "epsilon"].map(
  (name) => ({ name }),
);
// Any list endpoint of the contract will do; the response body is whatever the mock returns.
const LIST = "/api/2.0/mlflow/permissions/experiments";
const options = {
  extract: (body: unknown) => body as Item[],
  displayKey: (item: Item) => item.name,
};

const respond = (data: Item[], headers: Record<string, string> = {}) =>
  vi.mocked(apiUtils.requestWithHeaders).mockResolvedValue({
    data,
    status: 200,
    headers: new Headers(headers),
  });

describe("listQueryParams", () => {
  it("omits everything for a full-list request", () => {
    expect(listQueryParams({})).toEqual({});
  });

  it("sends limit, offset and search when set", () => {
    expect(listQueryParams({ limit: 20, offset: 40, search: "x" })).toEqual({
      limit: 20,
      offset: 40,
      search: "x",
    });
  });

  it("defaults offset to 0 with a limit and drops an empty search", () => {
    expect(listQueryParams({ limit: 20, search: "" })).toEqual({
      limit: 20,
      offset: 0,
    });
  });
});

describe("fetchListPage", () => {
  beforeEach(() => vi.clearAllMocks());

  it("uses X-Total-Count and the body as the page when the server paginates", async () => {
    respond(items.slice(0, 2), { "X-Total-Count": "134" });
    const result = await fetchListPage(
      LIST,
      { limit: 2, offset: 0, search: "a" },
      { ...options, queryParams: { service: true } },
    );
    expect(result).toEqual({ items: items.slice(0, 2), total: 134 });
    expect(apiUtils.requestWithHeaders).toHaveBeenCalledWith(
      LIST,
      expect.objectContaining({
        method: "GET",
        queryParams: { service: true, limit: 2, offset: 0, search: "a" },
      }),
    );
  });

  it("falls back to local search and slicing when the header is absent", async () => {
    respond(items);
    const result = await fetchListPage(
      LIST,
      { limit: 2, offset: 2, search: "A" },
      options,
    );
    // alpha, beta, Gamma and delta contain "a"; epsilon does not.
    expect(result.total).toBe(4);
    expect(result.items.map((i) => i.name)).toEqual(["Gamma", "delta"]);
  });

  it("returns the whole list without a limit and without the header", async () => {
    respond(items);
    const result = await fetchListPage(LIST, {}, options);
    expect(result).toEqual({ items, total: 5 });
  });

  it("ignores a malformed X-Total-Count", async () => {
    respond(items, { "X-Total-Count": "lots" });
    const result = await fetchListPage(LIST, { limit: 2, offset: 0 }, options);
    expect(result.total).toBe(5);
    expect(result.items).toHaveLength(2);
  });
});

describe("fetchListPage for an endpoint whose unpaged response is not the full list", () => {
  const paging = { ...options, fullListNeedsPaging: true };

  beforeEach(() => vi.mocked(apiUtils.requestWithHeaders).mockReset());

  it('walks the server pages for "All" until the total is reached', async () => {
    const many: Item[] = Array.from({ length: 1200 }, (_, i) => ({
      name: `hook-${i}`,
    }));
    vi.mocked(apiUtils.requestWithHeaders).mockImplementation((_url, init) => {
      const { limit, offset } = (init?.queryParams ?? {}) as {
        limit: number;
        offset: number;
      };
      return Promise.resolve({
        data: many.slice(offset, offset + limit),
        status: 200,
        headers: new Headers({ "X-Total-Count": "1200" }),
      });
    });

    const result = await fetchListPage(LIST, {}, paging);

    expect(result.total).toBe(1200);
    expect(result.items).toHaveLength(1200);
    const offsets = vi
      .mocked(apiUtils.requestWithHeaders)
      .mock.calls.map(
        ([, init]) => (init?.queryParams as { offset: number }).offset,
      );
    expect(offsets).toEqual([0, 500, 1000]);
  });

  it("stops on an empty page so a list that shrinks cannot loop", async () => {
    vi.mocked(apiUtils.requestWithHeaders)
      .mockResolvedValueOnce({
        data: items,
        status: 200,
        headers: new Headers({ "X-Total-Count": "900" }),
      })
      .mockResolvedValueOnce({
        data: [],
        status: 200,
        headers: new Headers({ "X-Total-Count": "900" }),
      });

    const result = await fetchListPage(LIST, {}, paging);

    expect(result.items).toEqual(items);
    expect(apiUtils.requestWithHeaders).toHaveBeenCalledTimes(2);
  });

  it("still asks for a single page when a page size is chosen", async () => {
    respond(items.slice(0, 2), { "X-Total-Count": "5" });

    const result = await fetchListPage(LIST, { limit: 2, offset: 0 }, paging);

    expect(result).toEqual({ items: items.slice(0, 2), total: 5 });
    expect(apiUtils.requestWithHeaders).toHaveBeenCalledTimes(1);
  });
});

describe("fetchListPage", () => {
  beforeEach(() => vi.clearAllMocks());

  it("calls the contract path with the page window as its query", async () => {
    vi.mocked(apiUtils.requestWithHeaders).mockResolvedValue({
      data: ["alice", "bob"],
      status: 200,
      headers: new Headers({ "X-Total-Count": "9" }),
    });

    const result = await fetchListPage(
      "/api/2.0/mlflow/users",
      { limit: 2, offset: 4, search: "a" },
      {
        extract: (body) => body ?? [],
        displayKey: (name) => name,
        queryParams: { service: true },
      },
    );

    expect(result).toEqual({ items: ["alice", "bob"], total: 9 });
    expect(apiUtils.requestWithHeaders).toHaveBeenCalledWith(
      "/api/2.0/mlflow/users",
      expect.objectContaining({
        method: "GET",
        queryParams: { service: true, limit: 2, offset: 4, search: "a" },
      }),
    );
  });

  it("substitutes and encodes the path parameters", async () => {
    vi.mocked(apiUtils.requestWithHeaders).mockResolvedValue({
      data: { tokens: [] },
      status: 200,
      headers: new Headers(),
    });

    await fetchListPage(
      "/api/2.0/mlflow/users/{username}/tokens",
      {},
      {
        path: { username: "a/b" },
        extract: (body) => body?.tokens ?? [],
        displayKey: (token) => token.name,
      },
    );

    expect(apiUtils.requestWithHeaders).toHaveBeenCalledWith(
      "/api/2.0/mlflow/users/a%2Fb/tokens",
      expect.anything(),
    );
  });

  it("checks the path parameters against the contract", () => {
    const options = {
      extract: (body: unknown) => body as Item[],
      displayKey: (item: Item) => item.name,
    };
    // Compile-time only: the calls are never made.
    const TOKENS = "/api/2.0/mlflow/users/{username}/tokens";
    const neverCalled = () => {
      // @ts-expect-error a path parameter the endpoint does not have
      void fetchListPage(TOKENS, {}, { ...options, path: { user: "a" } });
      // @ts-expect-error the endpoint's path parameter is missing
      void fetchListPage(TOKENS, {}, options);
      // @ts-expect-error a collection takes no path parameters
      void fetchListPage(LIST, {}, { ...options, path: { username: "a" } });
      // @ts-expect-error not a path of the contract
      void fetchListPage("/api/2.0/mlflow/nope", {}, options);
    };
    expect(neverCalled).toBeTypeOf("function");
  });
});
