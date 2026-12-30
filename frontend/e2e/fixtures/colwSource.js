/**
 * Source checks on grid tracks: a resizable track is written
 * `var(--cw-<column>, <default>)`; with no user width the default applies.
 * This returns the source with each such wrapper replaced by its default, so
 * a static check keeps asserting the exact default track.
 */
export const defaultTracks = (src) =>
  src.replace(/var\(--cw-[\w-]+,\s*((?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)/g, '$1');
