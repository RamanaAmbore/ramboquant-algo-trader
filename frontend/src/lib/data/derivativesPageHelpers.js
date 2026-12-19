// Pure helpers extracted verbatim from admin/derivatives/+page.svelte (no behaviour change).

export const MCX_UNDERLYINGS = new Set([
  'GOLD', 'GOLDM', 'GOLDGUINEA', 'GOLDPETAL',
  'SILVER', 'SILVERM', 'SILVERMIC',
  'CRUDEOIL', 'CRUDEOILM', 'NATURALGAS', 'NATURALGASM',
  'COPPER', 'ZINC', 'ZINCMINI', 'LEAD', 'LEADMINI',
  'ALUMINIUM', 'ALUMINI', 'NICKEL',
  'MENTHAOIL', 'COTTON', 'CASTORSEED', 'KAPAS',
]);

/** Enter/Space activates a hint chip like a button. */
export function sumHintKeydown(/** @type {KeyboardEvent} */ e, /** @type {() => void} */ fn) {
  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fn(); }
}

/** Trigger a browser download for a Blob. */
export function downloadBlob(/** @type {Blob} */ blob, /** @type {string} */ filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  // Deferred revoke (not synchronous) — Safari can abort the
  // download if the blob URL is revoked before the browser's own
  // save-dialog hand-off finishes.
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}
