// Pure HTML-string builders for the MarketPulse ag-Grid cell renderers and
// row-class helpers. Extracted from MarketPulse.svelte (no behaviour
// change): every function takes values as arguments — the component's
// thin wrappers read the reactive state at call time and pass it in as
// `ctx`, so no tracking is lost.
import { usesVirtualRoot } from '$lib/data/exchangeSegment.js';
import { resolveVirtual, formatPositionSymbol } from '$lib/data/rootOf.js';
import { qtyFmt, fmtPctScaled } from '$lib/format';
import { lotsForRow, fmtLots } from '$lib/data/lotsForRow';

/**
 * Memoising formatter for Pulse symbol cells (one cache per component
 * instance). Thin wrapper over the shared `formatPositionSymbol()`.
 */
export function createPulseSymFormatter() {
  const cache = new Map();
  /** @param {string} s @param {string} [exch] */
  function fmtSym(s, exch = '') {
    if (!s) return '';
    const cacheKey = `${s}|${exch}`;
    if (cache.size > 600) cache.clear();
    let v = cache.get(cacheKey);
    if (v === undefined) {
      v = formatPositionSymbol(s, exch);
      cache.set(cacheKey, v);
    }
    return v;
  }
  return { fmtSym, clear: () => cache.clear() };
}


/**
 * Build the lot-chip and P/H/W/U/M badge cluster HTML for the symbol cell.
 * Returns { lotChip, badgeHtml } separately so symRenderer can interleave
 * aliasTail between them (matching original: sym + lotChip + aliasTail + badgeHtml).
 */
export function symCellBadges(row, ctx) {
  let lotChip = '';
  if (row.src?.h) {
    try {
      const symStr = String(row.tradingsymbol || '').toUpperCase();
      const lot = symStr ? ctx.fnoLotFor(symStr) : 0;
      if (lot > 0) {
        const lotsRounded = lotsForRow(row) ?? 0;
        if (lotsRounded >= 0.1) {
          const lotsStr = fmtLots(lotsRounded);
          const _hasPos = ctx.underlyingsWithActivePositions.has(symStr);
          const _cls = _hasPos ? 'badge-fno-lot badge-fno-lot-pos' : 'badge-fno-lot';
          const _plural = lotsRounded === 1 ? '' : 's';
          const _title = _hasPos
            ? `Covered-call viable — ${lotsStr} lot${_plural} (lot size ${lot}). Underlying already has an open derivative position; review exposure before writing more.`
            : `Covered-call viable — ${lotsStr} lot${_plural} (lot size ${lot})`;
          lotChip = `<span class="sym-badge ${_cls}" title="${_title}">${lotsStr}L</span>`;
        }
      }
    } catch (_) { /* defensive */ }
  }
  const badges = [];
  if (row.src?.p) {
    const q = Number(row.qty_pos) || 0;
    const _pLots = lotsForRow(row);
    const _pLabel = (_pLots != null && _pLots !== 0) ? `${fmtLots(_pLots)}L` : qtyFmt(q);
    badges.push(`<span class="sym-badge badge-p" title="Position (${qtyFmt(q)} contracts)">P ${_pLabel}</span>`);
  }
  if (row.src?.h) {
    const q = Number(row.qty_hold) || 0;
    badges.push(`<span class="sym-badge badge-h" title="Holding">H ${qtyFmt(q)}</span>`);
  }
  if (row.src?.w) {
    badges.push(`<span class="sym-badge badge-w" title="Watchlist">W</span>`);
  }
  if (row.src?.u) {
    badges.push(`<span class="sym-badge badge-u" title="Option underlying">U</span>`);
  }
  if (row.src?.m) {
    const pct = row._mover_change_pct;
    const dir = pct != null && pct >= 0 ? 'pos' : 'neg';
    const arrow = pct != null && pct >= 0 ? '↑' : '↓';
    const sticky = row._mover_sticky ? ' (sticky)' : '';
    const label = pct != null ? fmtPctScaled(pct, 2, true) : '';
    badges.push(`<span class="sym-badge badge-m badge-m-${dir}" title="Top mover ${label}${sticky}">M${arrow}</span>`);
  }
  if (row.src?.p && row.is_orphan) {
    badges.push(`<span class="sym-badge badge-o" title="No active order tracking this position">O</span>`);
  }
  const badgeHtml = badges.length ? `<span class="sym-badges">${badges.join('')}</span>` : '';
  return { lotChip, badgeHtml };
}

/**
 * Return { optClass, symTitle } for the symbol span.
 * optClass: CE/PE tint class (or empty string).
 * symTitle: virtual-root title attribute string for MCX/CDS rows (or empty string).
 *
 * @param {boolean} applyOptTint - CE/PE colour treatment (A5 Phase A:
 *   `.sym-main` base colour + weight, `.sym-ce`/`.sym-pe` split) is a
 *   "first column only" decoration (2026-09 fix), same rule as the
 *   account stripe/tint. The LEFT grid's symbol column IS the first
 *   column (mkLeftColDefs) → keeps the tint. The RIGHT grid's symbol
 *   column is SECOND (after the 'St' pos-state column, mkRightColDefs)
 *   → tint suppressed there. Caller passes false for the right grid.
 */
export function symCellClasses(row, main, applyOptTint = true) {
  const optClass = !applyOptTint ? ''
                 : row.opt_type === 'CE' ? 'sym-ce'
                 : row.opt_type === 'PE' ? 'sym-pe'
                 : '';
  const _exchU = String(row.exchange || '').toUpperCase();
  const _isMcxCds = usesVirtualRoot(_exchU);
  const _rawSym = String(row.tradingsymbol || '');
  const _resolvedContract = _isMcxCds ? resolveVirtual(_rawSym, _exchU) : _rawSym;
  const symTitle = (_isMcxCds && _resolvedContract && _resolvedContract !== main)
    ? ` title="${_resolvedContract}"`
    : '';
  return { optClass, symTitle };
}

// ── getRowClass helpers ──────────────────────────────────────────

/** Returns CSS classes for Movers direction/group dividers within the movers major-group. */
export function moverRowClasses(r) {
  const out = [];
  if (r._moverDirectionFirst && !r._majorFirst) out.push('mover-direction-divider');
  if (r._moverDirection)                        out.push(`mover-dir-row-${r._moverDirection}`);
  if (r._moverGroupFirst && !r._majorFirst && !r._moverDirectionFirst) out.push('mover-group-divider');
  if (r._moverGroup)                            out.push(`mover-${r._moverGroup}`);
  return out;
}

/**
 * Returns CSS classes driven by row source flags (p/h/w/u).
 * Preserves the original two-statement structure so that rows with s.p+s.u or
 * s.h+s.u receive BOTH the position/holding class AND row-und (s.u can co-fire).
 */
export function sourceRowClasses(r, s, ctx) {
  const out = [];
  if (s.p) {
    const q = Number(r.qty_pos) || 0;
    if (q < 0) out.push('pos-short');
    else if (q > 0) out.push('pos-long');
    else out.push('row-pos');
    if (r.is_orphan) {
      out.push('row-pos-orphan');
    } else if (r.pair_group_key) {
      out.push('row-pos-paired');
    }
  } else if (s.h) {
    const pnl = Number(r.pnl);
    if (Number.isFinite(pnl) && pnl > 0) out.push('row-hold-up');
    else if (Number.isFinite(pnl) && pnl < 0) out.push('row-hold-down');
    else out.push('row-hold-flat');
    try {
      if (ctx.hasInstrument) {
        const sym = String(r.tradingsymbol || '').toUpperCase();
        if (ctx.fnoLotFor(sym) > 0) out.push('row-hold-fno');
      }
    } catch (_) { /* defensive — cache miss shouldn't break row class */ }
  }
  if (s.w && !s.p && !s.h) out.push('row-watch');
  else if (s.u) out.push('row-und');
  if ((s.p || s.h) && (r.price_source === 'snapshot_settled' || r.price_source === 'snapshot')) {
    out.push('row-snapshot');
  }
  return out;
}

export function buildSymCellHtml(row, applyOptTint, ctx) {
  // Two alias sources can light up the cell:
  //   - row.display_name — operator-supplied nickname on the
  //     WatchlistItem (e.g. "Crude oil" for CRUDEOIL26JUNFUT). Wins
  //     over the quote-key alias when present.
  //   - row.alias — quote-key vs tradingsymbol shim ("NIFTY 50"
  //     spot keyed off "NIFTY"). Shown as a "→ raw symbol" hint.
  const opAlias = row.display_name ? String(row.display_name) : '';
  // When the row's `main` is the raw tradingsymbol (no operator alias,
  // no quote-key alias), apply the Dhan-style hyphenated transform
  // so the cell reads as NIFTY-26JUN-22000-CE not NIFTY26JUN22000CE.
  // Aliases (display_name / quote-key) are operator-visible labels —
  // those bypass the formatter.
  const main = opAlias
             || row.alias
             || ctx.fmtSym(row.tradingsymbol || '', row.exchange || '');
  // Always surface the raw tradingsymbol after the main when an alias
  // is in play so the operator can still see what the row really is.
  const aliasTail = (opAlias || row.alias)
    ? `<span class="sym-alias" title="Tradingsymbol"> → ${ctx.fmtSym(row.tradingsymbol || '', row.exchange || '')}</span>`
    : '';
  // CE/PE tint + virtual-root title attribute (MCX/CDS only).
  const { optClass, symTitle } = symCellClasses(row, main, applyOptTint);
  // Lot-viable chip + P/H/W/U/M badge cluster.
  // lotChip sits immediately after the symbol text (before aliasTail + badgeHtml)
  // so the operator's eye lands on the actionable covered-call count first.
  const { lotChip, badgeHtml } = symCellBadges(row, ctx);
  // Per-row remove (×) — operator can drop a watchlist row inline.
  // Hidden on the shared global Pinned row for non-admin / non-
  // designated users since the backend would 403 the delete; UI
  // shouldn't tease an affordance that won't work.
  const _isGlobalRow = ctx.globalListIds.has(row.watchlist_list_id);
  const _canRemoveHere = (!_isGlobalRow || ctx.isDesignated) && !ctx.isDemo;
  const removeBtn = (row.src?.w && row.watchlist_item_id != null && _canRemoveHere)
    ? `<span class="sym-remove" data-item="${row.watchlist_item_id}" data-list="${row.watchlist_list_id ?? ''}" title="Remove from watchlist">×</span>`
    : '';
  // Per-row actions menu — ⋯ opens the unified SymbolContextMenu via
  // handleRowClick → `_tryHandleRowButton`'s `.sym-actions` branch
  // (openContextMenu, same entry point right-click/long-press uses).
  // Previously ALSO hidden on draft rows (2026-10) because the old
  // menu's "Place order →" was a non-draft-aware ticket path that
  // bypassed the draftId-threaded promote flow — fixed by the 2026-10-22
  // unification (the menu is now isDraft-aware: it offers Promote to
  // real / Select for clear instead), so the ⋯ affordance is safe and
  // shown on draft rows too. Still hidden on bare-underlying placeholder
  // rows where there's no resolvable symbol to act on.
  const isDraftRow = row.source === 'draft';
  const sym = String(row.tradingsymbol || '').trim();
  const exch = String(row.exchange || '').trim();
  const actionsBtn = sym
    ? `<span class="sym-actions" data-sym="${sym}" data-exch="${exch}" data-watchitem="${row.watchlist_item_id ?? ''}" title="Symbol actions">⋯</span>`
    : '';
  // Per-row ↑/↓ buttons — move the row's whole underlying group up
  // or down within its bucket. Visible on row hover (CSS handles
  // the hover-only display); the actual move happens in
  // handleRowClick via data-attr dispatch. Hidden on draft rows —
  // they're sorted to a fixed bottom group (sortDraftsLast) and don't
  // belong to a real underlying "move group" the operator can reorder.
  const moveBtns = (sym && !ctx.isDemo && !isDraftRow)
    ? `<span class="sym-move" data-dir="-1" title="Move group up">▲</span>` +
      `<span class="sym-move" data-dir="1"  title="Move group down">▼</span>`
    : '';
  // B2 — screen-reader direction label for pos-long / pos-short rows.
  let dirLabel = '';
  if (row.src?.p) {
    const q = Number(row.qty_pos) || 0;
    if (q > 0) dirLabel = '<span class="sr-only">Long position</span>';
    else if (q < 0) dirLabel = '<span class="sr-only">Short position</span>';
  }
  // Provisional rows — fill arrived but broker book hasn't updated yet.
  // Tilde prefix + muted chip so the operator sees "pending broker confirm".
  const provChip = row._provisional
    ? '<span class="sym-provisional" title="Provisional — awaiting broker confirmation">~</span>'
    : '';
  // Draft rows (2026-10 round 2; gesture reversed 2026-10-22) — the
  // bulk-removal checkbox is gone; long-press (touch,
  // _bindDraftTouchLongPress) or right-click (desktop, onCellContextMenu
  // in makeBucketGrid) now opens the unified context menu, whose own
  // "Select for clear" item enters selection. This wrapper carries
  // `data-draft-id` so both delegated handlers can resolve the draft id
  // from the DOM without a per-row listener (ag-Grid cellRenderer output
  // is a plain HTML string that gets torn down on virtualization), and a
  // `title` tooltip for discoverability — the header "Clear Selected
  // Drafts" button stays hidden until something is selected, so this is
  // the only passive hint on the row itself.
  const draftWrapOpen = (isDraftRow && row.draftId != null)
    ? `<span class="draft-row-hit" data-draft-id="${row.draftId}" title="Click to promote to a real order. Right-click or long-press for more options.">`
    : '';
  const draftWrapClose = draftWrapOpen ? '</span>' : '';
  return `${draftWrapOpen}${provChip}<span class="sym-main ${optClass}"${symTitle}>${main}</span>${lotChip}${aliasTail}${badgeHtml}${removeBtn}${moveBtns}${actionsBtn}${dirLabel}${draftWrapClose}`;
}

/**
 * Inline SVG sparkline for the last N daily closes.
 * ~32×14px, no axes/labels, stroke coloured by direction.
 *
 * Render contract (hardened Jun 2026):
 *   1. "—" only when sparklines[sym] is absent or empty (no historical data).
 *   2. Historical bars always render when ≥ 1 bar is present.
 *   3. If liveTail > 0: replace the last bar with the live SSE LTP.
 *   4. If liveTail = 0 / null: render historical bars unchanged (no override).
 *
 * The live-LTP tail is an ENHANCEMENT only — never a gate on rendering.
 * The body renders regardless of whether SSE LTP is available.
 */
export function buildSparkHtml(row, sparklines, _liveLtpSnap) {
  const sym    = String(row.tradingsymbol || '').toUpperCase();
  let base     = sparklines[sym];
  if (!base || base.length === 0) {
    return '<span style="display:flex;align-items:center;justify-content:center;height:100%;color:var(--c-muted);font-size: var(--fs-sm)">—</span>';
  }
  // Defensive: when the backend ships only the current LTP (movers
  // entering a fresh universe with no cached history + broker rate-
  // limited), duplicate the single point so the polyline can draw
  // a flat baseline. Backend (quote.py:batch_sparkline) also pads
  // this case server-side; this branch handles older deploys + any
  // race where the response slipped through with length=1.
  if (base.length === 1) {
    base = [base[0], base[0]];
  }
  // Live-LTP tail override — ENHANCEMENT only, never gates the render.
  // Replace the last historical close with the live SSE LTP when strictly
  // positive. When liveTail is 0 or absent, closes = base and the
  // historical body renders unchanged. The backend's batch_sparkline already
  // appends a live LTP; this refreshes it with the SSE tick (sub-second vs
  // polling interval). _buildLtpSnap excludes non-positive values; the
  // `liveTail > 0` guard here is belt-and-suspenders against any transient
  // 0 collapsing the polyline to baseline.
  //
  // quote_symbol-first lookup (2026-12-14 fix, same class as
  // mkResolveCellLtp/pulseUnified.js:mergeMoverRows): an MCX mover row's
  // `tradingsymbol` is the bare commodity root ("CRUDEOIL") while SSE
  // ticks land on the resolved front-month contract, `row.quote_symbol`
  // ("CRUDEOIL25AUGFUT"). Before this fix, `_liveLtpSnap[sym]` read the
  // bare-root key, which only the ~30s mover poll itself ever refreshes
  // — the sparkline's own "sub-second vs polling interval" live-tail
  // enhancement silently never fired for a bare-root MCX mover, even
  // though the SAME row's LTP cell (mkResolveCellLtp) was already
  // showing a genuinely live price via the quote_symbol key.
  const quoteSym = row.quote_symbol ? String(row.quote_symbol).toUpperCase() : null;
  const liveTail = (quoteSym && _liveLtpSnap[quoteSym] > 0) ? _liveLtpSnap[quoteSym] : _liveLtpSnap[sym];
  const closes = (typeof liveTail === 'number' && liveTail > 0)
    ? [...base.slice(0, -1), liveTail]
    : base;
  // SVG centered inside a flex wrapper that fills the cell, so left
  // and right whitespace are equal regardless of column width. An
  // inline-block + symmetric padding earlier sat against the cell's
  // left edge (cells default to text-align:left in ag-Grid), making
  // the curve look pushed against the left border.
  const W = 32, H = 14, PAD = 2;
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  // Flat-line centering (Jun 2026 hydration races fix): when every
  // close is identical (backend's [ltp, ltp] pad shipped on a
  // historical-data rate-limit, OR a genuinely flat-day symbol),
  // the prior `range = max - min || 1` left the line glued to the
  // bottom of the cell because `(1 - 0/1) * (H - 2*PAD)` resolved
  // to the lowest Y. Render the flat line at vertical CENTER so it
  // reads as a deliberate "no movement" indicator rather than a
  // rendering bug. Operator: "sparkline shows either dash or flat
  // line" — this addresses the flat-at-bottom edge of that complaint.
  const flat  = (max === min);
  const range = flat ? 1 : (max - min);
  const xStep = (W - PAD * 2) / (closes.length - 1);
  const yMid  = H / 2;
  const yOf   = (v) => flat ? yMid : (PAD + (1 - (v - min) / range) * (H - PAD * 2));
  const pts   = closes.map((v, i) => `${(PAD + i * xStep).toFixed(1)},${yOf(v).toFixed(1)}`).join(' ');
  const up    = closes[closes.length - 1] >= closes[0];
  const lineColor = flat
    ? 'rgba(126,151,184,0.55)'  // muted slate for the no-movement case
    : (up ? 'rgba(91,142,149,0.85)' : 'rgba(196,122,61,0.85)');
  const areaBase = flat
    ? 'rgba(126,151,184,1)'
    : (up ? 'rgba(91,142,149,1)' : 'rgba(196,122,61,1)');
  const gradId = `sg${sym.replace(/[^A-Za-z0-9]/g, '')}`;
  const firstX = PAD.toFixed(1);
  const lastX  = (PAD + (closes.length - 1) * xStep).toFixed(1);
  const areaPts = `${firstX},${H} ${pts} ${lastX},${H}`;
  const svgInner = [
    `<defs><linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">`,
    `<stop offset="0%" stop-color="${areaBase}" stop-opacity="0.22"/>`,
    `<stop offset="100%" stop-color="${areaBase}" stop-opacity="0"/>`,
    `</linearGradient></defs>`,
    `<polygon points="${areaPts}" fill="url(#${gradId})" stroke="none"/>`,
    `<polyline points="${pts}" fill="none" stroke="${lineColor}" stroke-width="1.2" stroke-linejoin="round" stroke-linecap="round"/>`,
  ].join('');
  return `<span style="display:flex;align-items:center;justify-content:center;height:100%"><svg width="${W}" height="${H}" style="display:block;overflow:visible">${svgInner}</svg></span>`;
}
