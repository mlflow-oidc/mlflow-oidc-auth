/**
 * Helpers for types derived from the generated API contract (`components["schemas"]`).
 *
 * The contract types a field the server restricts to a few values (a permission level, a mode)
 * as a plain `string`. The UI wants the union. {@link Narrow} states that once, next to the
 * type, and checks it against the contract: every narrowed key has to exist in the schema and
 * its union has to be a subset of the schema's type, so a renamed or retyped field is a compile
 * error here. What it cannot check is that the server only sends those values; the call that
 * produces the narrowed type says so with a cast.
 */

/** `T` with the fields named in `N` narrowed to the types in `N`. */
export type Narrow<
  T,
  N extends { [K in keyof N]: K extends keyof T ? T[K] : never },
> = Omit<T, keyof N> & N;

/**
 * Read an API response as a narrowed type `R` (built with {@link Narrow}). `R` has to be a
 * subtype of the response's own type, so a field the server renamed or retyped fails to compile
 * here instead of being cast away. Only the narrowed values are taken on trust.
 *
 * @example
 * return narrowTo<WorkspaceRuleList>()(await apiRequest("get", "/api/3.0/mlflow/workspace-rules"));
 */
export const narrowTo =
  <R>() =>
  <T>(value: T & ([R] extends [T] ? unknown : never)): R =>
    value as unknown as R;
