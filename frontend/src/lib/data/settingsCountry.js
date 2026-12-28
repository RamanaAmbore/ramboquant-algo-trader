// Country scoping of settings: the default country keeps the plain URLs and keys.

/** @type {string} */
export const DEFAULT_COUNTRY = 'IN';

/** '' for the default country, else `?country=XX`. @param {unknown} code */
export function countryQuery(code) {
  return typeof code === 'string' && code && code !== DEFAULT_COUNTRY
    ? `?country=${encodeURIComponent(code)}` : '';
}

/** Codes from /admin/settings/countries; anything else means the default alone.
 *  @param {unknown} raw @returns {string[]} */
export function countryList(raw) {
  return Array.isArray(raw) && raw.length && raw.every((c) => typeof c === 'string')
    ? raw : [DEFAULT_COUNTRY];
}

/** Unsaved edits that survive a country switch: an edit of a country-scoped key
 *  was made for the country left behind.
 *  @param {Record<string,string>} dirty
 *  @param {Array<{key:string, scope?:string}>} rows */
export function dropScopedEdits(dirty, rows) {
  const scoped = new Set(rows.filter((r) => r.scope === 'country').map((r) => r.key));
  return Object.fromEntries(Object.entries(dirty).filter(([k]) => !scoped.has(k)));
}

/** A scoped key outside the default country has no seeded default to reset to.
 *  @param {{scope?:string}} row @param {string} country */
export function hasNoDefault(row, country) {
  return row.scope === 'country' && country !== DEFAULT_COUNTRY;
}
