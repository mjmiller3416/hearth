/**
 * Shared, cached date formatters.
 *
 * Building an `Intl.DateTimeFormat` is expensive: on the wall tablet's CPU, the
 * calendar building one per event and per day (inside `toLocaleTimeString`
 * with options, too) cost ~900 ms of main-thread time each time Home or
 * Calendar rendered (CPU profile over adb, 2026-12-13). A formatter for the
 * same locale and options is reused here instead.
 */

const cache = new Map<string, Intl.DateTimeFormat>();

/**
 * The formatter for `options` (and `locale`, the device's own when omitted),
 * made once and reused. `dateFormat(o).format(d)` equals
 * `d.toLocaleString(locale, o)` for options that name their fields.
 */
export function dateFormat(options: Intl.DateTimeFormatOptions, locale?: string): Intl.DateTimeFormat {
  const key = `${locale ?? ""}|${JSON.stringify(options)}`;
  let found = cache.get(key);
  if (!found) {
    found = new Intl.DateTimeFormat(locale, options);
    cache.set(key, found);
  }
  return found;
}
