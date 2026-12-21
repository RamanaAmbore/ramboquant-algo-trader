<script>
  import { AUTHOR_NAME } from '$lib/data/authorProfile.js';
  let { pageLabel } = $props();
</script>

<footer class="algo-footer scroll-x">
  <span class="algo-footer-brand">
    <span class="algo-footer-text"><span class="algo-brand-full">RamboQuant Analytics</span><span class="algo-brand-short">RamboQuant</span></span>
    <span class="algo-footer-sep">·</span>
  </span>
  <span class="algo-footer-text">{pageLabel}</span>
  <span class="algo-footer-sep">·</span>
  <span class="algo-footer-text">
    Built by
    <a class="algo-footer-link"
       href="https://ramanaambore.me" target="_blank" rel="noopener">{AUTHOR_NAME}</a>
    &amp; <span class="algo-footer-link">Gopi Podicheti</span>
  </span>
</footer>

<style>
  /* ── Footer ─────────────────────────────────────────────────────────────── */
  .algo-footer {
    /* Fixed-bottom — matches the navbar's fixed pattern. Sticky was
       drifting on some scroll contexts; fixed guarantees the footer
       stays on the viewport bottom edge. Padding matches .algo-nav-inner
       (0 0.5rem) so footer left/right edges align with the navbar. */
    position: fixed;
    bottom: 0;
    left: 0;
    right: 0;
    z-index: var(--z-footer);
    background: var(--algo-bg-elev1);
    /* Slice AT audit fix: was var(--algo-amber-20), now matches the
       navbar's --algo-amber-border so all three chrome bands share
       the same hairline weight. */
    border-top: 1px solid var(--algo-amber-border);
    /* height is a hard ceiling (not just a target) — min-height/
       max-height pin it so wrapped/overflowing content can never grow
       the footer taller, consistent with the standing header-overflow
       invariant (content scrolls, chrome never resizes). Without this,
       a narrow viewport that still allowed internal text wrap could
       make the footer's box taller than 1.6rem despite `height`. */
    height: 1.6rem;
    min-height: 1.6rem;
    max-height: 1.6rem;
    display: flex;
    flex-wrap: nowrap;
    align-items: center;
    /* flex-start (unchanged) — bare `justify-content: center` inside a
       scrollable (`overflow-x: auto`) row centers the CONTENT'S VIRTUAL
       BOX, not the visible viewport, so when content overflows, the
       default scroll position (scrollLeft: 0) lands partway into that
       centered box — clipping the FIRST item ("RamboQuant") from the
       very start, even though it's never been scrolled. `justify-
       content: safe center` (CSS Box Alignment L3) would fix that, but
       isn't universally supported across the Safari versions this app
       targets, so the actual "footer is not centered" fix below uses
       flex auto-margins instead — supported everywhere flexbox is:
       `margin-left: auto` on the first child + `margin-right: auto` on
       the last child (see `.algo-footer-brand`/the final
       `.algo-footer-text` below) absorb the container's free space
       equally on BOTH sides, visually centering the row — and auto
       margins can never go negative, so the instant content overflows
       they resolve to 0 and the row falls back to exactly this
       flex-start packing, with the first item never clipped. */
    justify-content: flex-start;
    gap: 0;
    padding: 0 0.5rem;
    /* Scroll horizontally instead of wrapping/shrinking when the row
       doesn't fit — same `.ats-scroll`/`.ob-status-bar` pattern used
       elsewhere in this app (scrollbar-hiding mechanics shared via the
       `.scroll-x` utility, app.css). Every child below is `white-space:
       nowrap` so nothing wraps internally either; overflow is reachable
       by scroll, never by growing the footer's height. */
    overflow-y: hidden;
    overscroll-behavior-x: contain;
  }


  /* `margin-left: auto` here + `margin-right: auto` on the footer's own
     last child (below) are the centering mechanism — see the
     `.algo-footer` comment above. */
  .algo-footer-brand { flex-shrink: 0; white-space: nowrap; margin-left: auto; }


  .algo-footer-text { font-size: var(--fs-sm); color: rgba(160,185,220,0.7); font-family: var(--font-numeric); flex-shrink: 0; white-space: nowrap; }


  /* Scoped to `.algo-footer`'s own last child specifically, not every
     `.algo-footer-text` — that class is also reused for `pageLabel` in
     the middle of the row, which must NOT get an auto margin. */
  .algo-footer > .algo-footer-text:last-child { margin-right: auto; }


  .algo-footer-sep  { font-size: var(--fs-sm); color: rgba(251,191,36,0.6); margin: 0 0.4rem; flex-shrink: 0; }


  .algo-footer-link {
    color: var(--algo-amber-85);
    text-decoration: none;
    border-bottom: 1px dotted var(--algo-amber-45);
    white-space: nowrap;
  }


  .algo-footer-link:hover { color: var(--c-action); border-bottom-color: var(--c-action); }


  .algo-brand-short { display: none; }


  @media (max-width: 640px) {
    .algo-footer-brand { display: inline; }
    .algo-brand-full  { display: none; }
    .algo-brand-short { display: inline; }
  }
  @media (max-width: 640px) {
    /* Mobile chrome — footer keeps the same 0.25rem horizontal padding as
       the navbar so their inner content aligns vertically. */
    .algo-footer    { padding: 0 0.25rem; }
  }

</style>
