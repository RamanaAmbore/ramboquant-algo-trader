/**
 * chainQuotes.js — data-layer helpers for OptionChainTab.svelte: parsing
 * /api/options/chain-quotes rows, the bid/ask poll cadence, and the
 * host-triggered spot-refresh staleness guard.
 *
 * Extracted here so this logic is unit-testable independently of the
 * Svelte component (Vitest has no Svelte-runes compiler plugin — see
 * CLAUDE.md). Visual rendering (e.g. the "(L)" depth-absent indicator,
 * the ATM row marker) lives in the component; full coverage of that
 * requires Playwright.
 */

/**
 * @typedef {{
 *   bid:          number | null,
 *   ask:          number | null,
 *   ltp:          number | null,
 *   sym:          string | null,
 *   ls:           number | null,
 *   exchange:     string | null,
 *   depthAvail:   boolean,
 * }} ChainSideQuote
 *
 * @typedef {{
 *   ce: ChainSideQuote,
 *   pe: ChainSideQuote,
 * }} ChainStrikeQuote
 */

/**
 * Parse a single row from the chain-quotes API response into a typed object.
 *
 * The `depthAvail` field is `true` only when the backend explicitly sends
 * `true`. An absent, null, or undefined field means the backend did not confirm
 * depth is available, so `depthAvail` defaults to `false` (no depth). A value
 * of `false` means the broker returned no real market depth for that side and
 * the bid/ask shown is actually the last traded price.
 *
 * @param {Record<string, unknown>} row  - raw row from r.rows[]
 * @param {string} [exchange]            - exchange from the outer response
 * @returns {[string, ChainStrikeQuote]} - [strike key, parsed quote]
 */
export function parseChainQuoteRow(row, exchange) {
  const key = String(/** @type {unknown} */ (row.k));
  const exch = String(/** @type {unknown} */ (row.exchange) || exchange || '');
  return [
    key,
    {
      ce: {
        bid:        row.ce_bid  == null ? null : Number(row.ce_bid),
        ask:        row.ce_ask  == null ? null : Number(row.ce_ask),
        ltp:        row.ce_ltp  == null ? null : Number(row.ce_ltp),
        sym:        /** @type {string|null} */ (row.ce_sym  || null),
        ls:         row.ce_ls   == null ? null : Number(row.ce_ls),
        exchange:   exch,
        depthAvail: row.ce_depth_available === true,
      },
      pe: {
        bid:        row.pe_bid  == null ? null : Number(row.pe_bid),
        ask:        row.pe_ask  == null ? null : Number(row.pe_ask),
        ltp:        row.pe_ltp  == null ? null : Number(row.pe_ltp),
        sym:        /** @type {string|null} */ (row.pe_sym  || null),
        ls:         row.pe_ls   == null ? null : Number(row.pe_ls),
        exchange:   exch,
        depthAvail: row.pe_depth_available === true,
      },
    },
  ];
}

/**
 * Chain-quotes bid/ask overlay poll cadence (ms) while the market is open.
 *
 * A live incident (2026-12-14: "chain strike prices flicker to a stale
 * value for GOLD/GOLDM") confirmed a fast-moving book visibly "jumps" on
 * a 30s poll even though each individual value is correct at the moment
 * it's fetched. The first fix for that incident set this to 5000 and
 * justified it by citing `/chain-quotes`'s own "the 5s frontend poll
 * retries naturally" comment in `backend/api/routes/options.py` — that
 * citation was examined on a follow-up audit and found WRONG: that
 * backend comment is about the ~120s post-restart window where the
 * instruments cache is cold (a one-time startup condition, unrelated to
 * steady-state cadence), not a claim that `/chain-quotes` itself expects
 * or benefits from a 5s poll.
 *
 * Re-examined (2026-12-14, same day): `/chain-quotes` has NO coalescing
 * or TTL cache while the market is open — every poll from every open
 * chain tab, for every operator, fires its own real `broker.quote()`
 * round-trip (`_chain_quotes_batch_quote()` in options.py). The only
 * cache that exists (`_CHAIN_QUOTES_CLOSED_CACHE`) serves CLOSED-market
 * reads, not open-market ones. So unlike `/strategy-analytics` (which
 * genuinely does coalesce identical polls server-side), this endpoint's
 * load scales directly and linearly with (open tabs ÷ this interval) —
 * confirmed by reading the route, not assumed.
 *
 * `isMarketOpen()` (the gate that selects this cadence, see
 * `_startChainQuotesPoll()`/the `marketOpenStore` subscriber in
 * OptionChainTab.svelte) is any-segment-open, so this cadence also runs
 * for the WHOLE MCX evening session (09:00-23:30ish IST), not just the
 * NSE day session — a NIFTY chain left open overnight polls at this rate
 * for hours.
 *
 * Decision: widened from 5000 to 10000. In-tab load is already bounded
 * (`_pricesFetching` allows only one request in flight per tab, with a
 * 10s abort timeout), but nothing bounds load ACROSS tabs/operators
 * except this interval, and the backend gives it no help while the
 * market is open. 10s is a third of the pre-incident 30s — still a real,
 * human-visible reduction in the "jump" a fast-moving GOLD/GOLDM book
 * showed on the old 30s poll — while halving the broker-call rate 5000ms
 * would have produced, with no server-side cache to absorb the
 * difference. A human operator reading bid/ask manually does not need
 * sub-10s refresh on a liquid option chain.
 */
export const CHAIN_QUOTES_POLL_MS_OPEN = 10000;

/**
 * Cadence while the market is closed — unchanged from the prior always-30s
 * poll. No reason to poll a closed market aggressively; keeps this
 * battery/bandwidth-friendly overnight and on weekends/holidays.
 */
export const CHAIN_QUOTES_POLL_MS_CLOSED = 30000;

/**
 * Resolve the chain-quotes bid/ask overlay's poll interval (ms) for the
 * current market-open state (Fix B, 2026-12-14 live incident).
 *
 * @param {boolean} marketOpen
 * @returns {number}
 */
export function resolveChainQuotesPollMs(marketOpen) {
  return marketOpen ? CHAIN_QUOTES_POLL_MS_OPEN : CHAIN_QUOTES_POLL_MS_CLOSED;
}

/**
 * Decide whether an in-flight `/api/options/spot` response — issued by
 * OptionChainTab.svelte's host-triggered ("refresh") spot fetch — is
 * still the CURRENT one and safe to apply.
 *
 * Two independent races can stale a response:
 *   1. A double-tap: a second refresh fires before the first resolves
 *      (`refreshKey` advances past the value captured at issue time).
 *   2. An underlying/expiry switch fires while the fetch is still in
 *      flight. The response was issued FOR the old underlying/expiry
 *      and must never be applied under the new one, and must never
 *      stamp `chainSpotKey` back to the old pair — doing so would make
 *      every subsequent CORRECT refresh for the NEW underlying get
 *      discarded by this file's other spot-fetch guards (which compare
 *      against `chainSpotKey`), until the underlying changes again.
 *      Confirmed audit finding, 2026-12-14: switching GOLD → SILVER
 *      mid-fetch could leave the ATM marker showing GOLD's spot under
 *      SILVER's context, stuck, until a further underlying change.
 *
 * Extracted as a pure function (rather than inlined in the `.then()`/
 * `.catch()` callbacks) so the exact decision the component ships can be
 * unit-tested without mounting the `.svelte` file — Vitest has no
 * Svelte-runes compiler plugin configured (see docs/reference/frontend-ui.md's "Pure logic
 * split out of a runes file" convention).
 *
 * @param {{issuedRefreshKey: number, issuedUnderlying: string, issuedExpiry: string|null}} issued
 *   The refreshKey + underlying/expiry captured at fetch-ISSUE time.
 * @param {{currentRefreshKey: number, currentUnderlying: string, currentExpiry: string|null}} current
 *   The LIVE refreshKey + underlying/expiry read at callback time.
 * @returns {boolean} true only when nothing has changed since issue —
 *   the response may be applied; false means it must be silently dropped.
 */
export function isChainSpotRefreshResponseCurrent(issued, current) {
  if (issued.issuedRefreshKey !== current.currentRefreshKey) return false;
  const issuedU = (issued.issuedUnderlying || '').toUpperCase();
  const currentU = (current.currentUnderlying || '').toUpperCase();
  if (issuedU !== currentU) return false;
  if ((issued.issuedExpiry || null) !== (current.currentExpiry || null)) return false;
  return true;
}
