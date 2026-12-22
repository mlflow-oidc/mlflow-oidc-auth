const warned = new Set<string>();

/** Report a server value the UI does not know, once per `what` and value. */
export function warnUnknownValue(what: string, value: string): void {
  const key = `${what}\u0000${value}`;
  if (warned.has(key)) return;
  warned.add(key);
  console.warn(
    `Unrecognized ${what} "${value}" in an API response; showing it as is.`,
  );
}

/** Reset the once-per-value warning memory: exposed for tests. */
export function _resetUnknownValueWarningsForTests(): void {
  warned.clear();
}

/**
 * Look a server-sent value up in a table keyed by the values the UI knows. The contract types
 * such fields as plain strings, so a value the table lacks must not break the page: it is
 * reported once and `fallback(value)` is used instead (typically the raw text or a neutral style).
 *
 * @param table - Entry per known value.
 * @param value - The value the server sent.
 * @param what - What the value is, for the warning, e.g. `"workspace rule mode"`.
 * @param fallback - What to show for an unknown value.
 */
export function lookupKnown<T>(
  table: Record<string, T>,
  value: string,
  what: string,
  fallback: (value: string) => T,
): T {
  if (Object.prototype.hasOwnProperty.call(table, value)) return table[value];
  warnUnknownValue(what, value);
  return fallback(value);
}
