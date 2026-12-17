// Pure helpers behind the shared UI primitives (Pill, Switch, Notice,
// ModalShell size, icons). Kept DOM-free so Vitest can cover the logic;
// the .svelte files only render what these return.

export const PILL_TONES = ['long', 'short', 'info', 'action', 'muted', 'warn', 'stale'];
export const PILL_SIZES = ['sm', 'md'];
export const NOTICE_TONES = ['info', 'warn', 'error', 'success'];
export const MODAL_SIZES = ['sm', 'md', 'lg', 'full'];

/** Return `v` when it is one of `allowed`, else `fallback` (never throws). */
export function pick(v, allowed, fallback) {
  return allowed.includes(v) ? v : fallback;
}

/** Class string for <Pill>: `pill pill-<tone> pill-<size>`. */
export function pillClass(tone = 'muted', size = 'sm') {
  return `pill pill-${pick(tone, PILL_TONES, 'muted')} pill-${pick(size, PILL_SIZES, 'sm')}`;
}

/** Class string for <Notice>: `notice notice-<tone>`. */
export function noticeClass(tone = 'info') {
  return `notice notice-${pick(tone, NOTICE_TONES, 'info')}`;
}

/** error/warn interrupt (alert); info/success are polite (status). */
export function noticeRole(tone = 'info') {
  const t = pick(tone, NOTICE_TONES, 'info');
  return t === 'error' || t === 'warn' ? 'alert' : 'status';
}

/** Default glyph per notice tone. */
export function noticeIcon(tone = 'info') {
  return { info: 'ℹ', warn: '⚠', error: '⚠', success: '✓' }[pick(tone, NOTICE_TONES, 'info')];
}

/** CSS width for a ModalShell size, or null (= caller sizes its own panel). */
export function modalSizeWidth(size) {
  return MODAL_SIZES.includes(size) ? `var(--modal-w-${size})` : null;
}

/** ModalShell default stacking tier. */
export const MODAL_DEFAULT_Z = 'var(--z-modal)';

/** Switch: next checked value from a change event target. */
export function nextChecked(current, eventChecked) {
  return typeof eventChecked === 'boolean' ? eventChecked : !current;
}
