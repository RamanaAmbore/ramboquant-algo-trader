/**
 * API helpers — thin wrappers around the Litestar REST endpoints.
 * All functions return plain JS objects matching the Pydantic response schemas.
 *
 * Auth: protected endpoints require a JWT stored in sessionStorage as 'ramboq_token'.
 * A 401 response clears the token and redirects to /signin.
 *
 * Base URL resolves to the Vite dev-proxy (/api → http://localhost:8000)
 * in dev mode, and to the same origin in production.
 */

const BASE = '/api';

import { confirmedSend } from '$lib/order/orderConfirm.js';
import { takeSpreadAck, recentSpreadMax } from '$lib/data/spreadGate.js';
import { authStore, kickChasePoll } from '$lib/stores';
import { maskAccountIdsInText } from '$lib/account';
import { createPerfRing, perfLine, createInflight } from '$lib/data/requestResilience.js';
import { surfaceWarnings } from '$lib/data/saveWarnings.js';
import { countryQuery } from '$lib/data/settingsCountry.js';
import { beginIntent, settleIntent, IDEMPOTENCY_HEADER } from '$lib/data/idempotencyKey.js';

/** Return auth headers if a token is present, empty object otherwise. */
function _authHeaders() {
  const token = authStore.getToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

function _hasToken() { return !!authStore.getToken(); }

/** Handle 401 — clear the token and (only if there was one) redirect
 *  to signin. An anonymous demo session can hit endpoints that 401
 *  for unauthenticated requests; those shouldn't bounce the visitor
 *  to /signin (they're browsing the public algo demo, not a stale
 *  admin session). The redirect now fires only when a token actually
 *  existed — i.e., a session expired. */
function _handle401() {
  const hadToken = !!authStore.getToken();
  authStore.logout();
  if (hadToken && typeof window !== 'undefined') {
    window.location.href = '/signin';
  }
}

// ── Error handling: friendly UI message + raw console log ────────────
// Anonymous sessions on prod = demo. We treat them as such for two
// reasons: (1) error messages should explain "this is read-only" rather
// than "Unauthorized"; (2) raw console output must be masked so account
// IDs / tokens don't leak to a recruiter who opens devtools.
function _isAnonymous() { return !authStore.getToken(); }

// Patterns we mask before printing to console in anonymous (demo)
// sessions. Backend already masks accounts via mask_column() in row
// data; this is a defence-in-depth net for stack traces or error
// detail strings that might still carry the raw values.
const _SECRET_PATTERNS = [
  { re: /\b[A-Z0-9]{32,}\b/g, sub: '<key>' },                             // long uppercase tokens / keys
  { re: /\bbearer\s+[a-zA-Z0-9._-]{20,}\b/gi, sub: 'bearer <token>' },    // JWT-shaped strings
  { re: /\b[A-Za-z0-9._-]+@[A-Za-z0-9.-]+\.[A-Z]{2,}\b/gi, sub: '<email>' }, // email addresses
];

function _maskForDemoLog(/** @type {unknown} */ value) {
  if (typeof value === 'string') {
    let out = value;
    out = maskAccountIdsInText(out);   // account IDs -> canonical ZG#### shape (account.js SSOT)
    for (const { re, sub } of _SECRET_PATTERNS) out = out.replace(re, sub);
    return out;
  }
  if (value && typeof value === 'object') {
    try {
      return JSON.parse(_maskForDemoLog(JSON.stringify(value)));
    } catch (_) { return value; }
  }
  return value;
}

/** Log the raw error to the browser console for debugging. In an
 *  anonymous (demo) session, account IDs and secrets are masked first
 *  so accidental leaks via console.error never show real values. */
function _logApiError(/** @type {string} */ path,
                     /** @type {number|null} */ status,
                     /** @type {unknown} */ raw) {
  const safe = _isAnonymous() ? _maskForDemoLog(raw) : raw;
  // Use console.warn rather than .error so a transient 5xx during a
  // poll doesn't tag every page with the red-error glyph in devtools.
  console.warn(`[api] ${path}${status ? ` (${status})` : ' (network)'}:`, safe);
}

// Strip HTTP-method boilerplate. `_fullDetail` returns the complete,
// untruncated text (all `blocked[]` reasons joined, not just the
// first); `_trimDetail` clamps it to one banner line for the inline
// UI. R6 fix (2026-09): every error used to be truncated to ~32 chars
// at this single point, so a 422 preflight block, a broker rejection,
// a 503 lot-size guard, and a chase timeout all rendered as
// indistinguishable fragments. The short banner convention itself is
// intentional (CLAUDE.md: ~25-35 chars so layout doesn't shift) — the
// fix is exposing the full text via `err.fullMessage` (see `_request`)
// so callers that have room (a tooltip, an expandable detail) can show
// the operator what actually happened.
// Non-string inputs (e.g. structured 422 detail = {blocked: [...]})
// are summarised before regex-replace so .replace never blows up.
const _METHOD_PREFIX_RE = /^(GET|POST|PUT|PATCH|DELETE)\s+\S+\s+failed:\s*/i;
function _fullDetail(/** @type {unknown} */ s) {
  let str;
  if (typeof s === 'string') {
    str = s;
  } else if (s && typeof s === 'object') {
    const o = /** @type {any} */ (s);
    if (Array.isArray(o.blocked) && o.blocked.length) {
      str = o.blocked
        .map((/** @type {any} */ b) => b?.reason)
        .filter(Boolean)
        .join(' · ') || 'Order blocked.';
    } else {
      str = o.reason || o.message || JSON.stringify(o);
    }
  } else {
    str = String(s ?? '');
  }
  return str.replace(_METHOD_PREFIX_RE, '');
}
function _trimDetail(/** @type {unknown} */ s) {
  const cleaned = _fullDetail(s);
  return cleaned.length > 35 ? cleaned.slice(0, 32) + '…' : cleaned;
}

/** Translate a fetch failure into a short UI string. Pages render
 *  this verbatim in a small banner — keep it terse (~25-35 chars) so
 *  the layout doesn't shift. Full detail goes to the console via
 *  _logApiError; operators open devtools for the long form.
 *
 *  Demo mode (anonymous on prod) gets a single soft message regardless
 *  of underlying status. A recruiter doesn't need to see "Server busy"
 *  or "Permission denied" — every error reads the same way: "Demo
 *  mode — feature unavailable". The raw error still goes to
 *  console.warn for operators inspecting devtools.
 */
function _friendlyError(/** @type {number|null} */ status,
                        /** @type {string|null} */ detail) {
  const isAnon = _isAnonymous();
  if (isAnon) {
    // 404 typically means "page no longer exists" (e.g. stale bookmark
    // to a deleted stub) rather than a feature gate — show a clearer
    // hint than the generic demo banner.
    if (status === 404) return 'Not available.';
    // 401 / 403 in demo IS the gating mechanism — surface that.
    if (status === 401 || status === 403) {
      return 'Demo mode — feature unavailable.';
    }
    // Every other error in demo (5xx, network, 429) is transient and
    // unrelated to gating — fall through to the same handling auth
    // users get so the operator/recruiter sees 'Server busy' not
    // 'Demo mode' when the broker is having a moment.
  }
  if (status === 401) {
    if (detail) return _trimDetail(detail);
    return 'Session expired.';
  }
  if (status === 403) {
    // cap_guard() (backend/api/rbac.py) raises the raw internal capability
    // name verbatim, e.g. "Capability 'view_agents_catalog' required" —
    // meaningless to an operator and was leaking straight into the UI
    // banner. Recognize that specific shape and show a role-gate message
    // instead; any other 403 detail (broker/order rejections etc.) still
    // passes through unchanged.
    if (detail && /^Capability '.+' required$/i.test(detail)) {
      return 'Not available for your account role.';
    }
    if (detail) return _trimDetail(detail);
    return 'Not allowed.';
  }
  if (status === 404)              return 'Not available.';
  if (status === 429)              return 'Too many requests.';
  // 5xx — backend detail wins when present so specific upstream
  // problems (e.g. "Broker (Kite) is temporarily unavailable") read
  // accurately instead of the generic "Server busy" line. Falls back
  // to the generic when the server didn't supply a detail.
  if (status === 504)              return 'Timed out — try a shorter question.';
  if (status && status >= 500)     return detail ? _trimDetail(detail) : 'Server busy — retry.';
  if (status == null || status === 0) return 'No connection.';
  if (detail) return _trimDetail(detail);
  return 'Request rejected.';
}

/** One fetch wrapper to rule them all. Replaces ~15 hand-rolled
 *  fetch+401+error blocks, and routes every error through the
 *  friendly-message + masked-log pipeline.
 *
 *  Callers may pass an `AbortSignal` via `opts.signal` so they can
 *  cancel in-flight requests (e.g. component unmount, per-call timeout).
 *  An AbortError is re-thrown as-is so the caller can distinguish
 *  intentional cancellation from a real network failure.
 *
 *  `opts.throwOnTimeout` (D3 fix, 2026-09, opt-in — default behaviour
 *  unchanged for every other caller): when the INTERNAL 15s timeout
 *  fires (no external signal supplied), throw a distinctly-named
 *  `TimeoutError` instead of quietly returning `null`. Order placement
 *  (`placeTicketOrder`) sets this — a timed-out submit must never be
 *  mistaken for a `null`/204 "no content" response, which is what
 *  produced a false "order placed" confirmation with `#?` as the order
 *  id. Left off (the default) for every poll/read call site, which
 *  intentionally relies on the null-swallow so a single hung background
 *  fetch doesn't surface an error banner. */
async function _requestCore(/** @type {string} */ method,
                        /** @type {string} */ path,
                        /** @type {{auth?: boolean, body?: unknown, signal?: AbortSignal, throwOnTimeout?: boolean, headers?: Record<string, string>}} */ opts = {}) {
  const { auth = false, body, signal, throwOnTimeout = false } = opts;
  /** @type {Record<string, string>} */
  const headers = { ...(auth ? _authHeaders() : {}), ...(opts.headers || {}) };
  /** @type {RequestInit} */
  const init = { method, headers };
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  // Apply default 15 s timeout when the caller did not supply their own signal.
  // Prevents any single hung fetch from stranding the page indefinitely.
  // Callers that supply their own AbortController (e.g. NavTab with per-fetch
  // cancel) keep full control — their signal takes precedence.
  const _defaultAc = signal ? null : new AbortController();
  const _timeoutId = _defaultAc
    ? setTimeout(() => _defaultAc.abort(), 15_000)
    : null;
  init.signal = signal ?? _defaultAc?.signal;
  let res;
  try {
    res = await fetch(`${BASE}${path}`, init);
  } catch (e) {
    if (_timeoutId != null) clearTimeout(_timeoutId);
    if (/** @type {any} */ (e)?.name === 'AbortError') {
      // Internal 15s timeout (no external signal was supplied). Default:
      // swallow quietly so a slow poll doesn't surface an uncaught error
      // to the UI. `throwOnTimeout` opts a caller (order placement) into
      // a distinctly-named error instead, so a timeout can never be
      // mistaken for a genuine (possibly empty/204) success response.
      // Caller-supplied signal aborts propagate so the caller can detect
      // intentional cancellation (e.g. component unmount, navigation).
      if (_defaultAc) {
        if (throwOnTimeout) {
          const timeoutErr = new Error('Request timed out.');
          timeoutErr.name = 'TimeoutError';
          throw timeoutErr;
        }
        return null;
      }
      throw e;
    }
    _logApiError(path, null, /** @type {any} */ (e)?.message || e);
    throw new Error(_friendlyError(null, null));
  }
  if (_timeoutId != null) clearTimeout(_timeoutId);
  if (res.status === 401) {
    _handle401();
    const friendly = _friendlyError(401, null);
    _logApiError(path, 401, friendly);
    throw new Error(friendly);
  }
  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    const detail = errBody?.detail || res.statusText || null;
    _logApiError(path, res.status, detail);
    const err = new Error(_friendlyError(res.status, detail));
    /** @type {any} */ (err).status = res.status;
    /** @type {any} */ (err).detail = detail;
    /** @type {any} */ (err).extra = errBody?.extra;
    // R6 fix — full, untruncated detail for callers with room to show
    // it (tooltip / expandable). Demo (anonymous) sessions keep the
    // short friendly message here too — `_friendlyError` already
    // suppresses raw backend detail for anonymous visitors, and the
    // full form must not leak past that gate.
    /** @type {any} */ (err).fullMessage =
      (!_isAnonymous() && detail) ? _fullDetail(detail) : err.message;
    throw err;
  }
  if (res.status === 204) return null;
  return res.json();
}


/** Timing + ring wrapper around the core request (never alters the result).
 *  Slow/aborted calls log one concise `[perf]` line; `window.__rbqPerf`
 *  exposes the last 200 entries. Recording happens after settle. */
const _perfRing = createPerfRing(200);
if (typeof window !== 'undefined') /** @type {any} */ (window).__rbqPerf = _perfRing;
const _perfAttempts = new Map();
async function _request(/** @type {string} */ method,
                        /** @type {string} */ path,
                        /** @type {any} */ opts = {}) {
  const t0 = (typeof performance !== 'undefined' ? performance.now() : Date.now());
  const ep = path.split('?')[0];
  const attempt = (_perfAttempts.get(ep) || 0) + 1;
  _perfAttempts.set(ep, attempt);
  /** @type {any} */ let status = 200;
  let aborted = false;
  try {
    const r = await _requestCore(method, path, opts);
    if (r === null && method === 'GET' && !opts.signal) { aborted = true; status = 'timeout'; }
    else _perfAttempts.set(ep, 0);
    return r;
  } catch (e) {
    const x = /** @type {any} */ (e);
    aborted = x?.name === 'AbortError' || x?.name === 'TimeoutError';
    status = x?.status ?? (aborted ? 'timeout' : 'error');
    throw e;
  } finally {
    const ms = (typeof performance !== 'undefined' ? performance.now() : Date.now()) - t0;
    const entry = { ep, method, ms: Math.round(ms), status, aborted, attempt, at: Date.now() };
    _perfRing.push(entry);
    const line = perfLine(entry);
    if (line) console.info(line);
  }
}

// Method-specific shortcuts over _request — same friendly-error +
// masked-log pipeline as everything else.
const _get   = (/** @type {string} */ path, /** @type {any} */ opts = {}) =>
  _request('GET', path, opts);
const _post  = (/** @type {string} */ path, /** @type {any} */ body, /** @type {any} */ opts = {}) =>
  _request('POST', path, { ...opts, body });
const _put   = (/** @type {string} */ path, /** @type {any} */ body, /** @type {any} */ opts = {}) =>
  _request('PUT', path, { ...opts, body });
const _patch = (/** @type {string} */ path, /** @type {any} */ body, /** @type {any} */ opts = {}) =>
  _request('PATCH', path, { ...opts, body });
const _del   = (/** @type {string} */ path, /** @type {any} */ opts = {}) =>
  _request('DELETE', path, opts);

/** POST /api/auth/login */
export const login = (username, password) =>
  _post('/auth/login', { username, password });

/** POST /api/auth/register */
export const register = (payload) =>
  _post('/auth/register', payload);

/** POST /api/auth/forgot-password */
export const forgotPassword = (identifier) =>
  _post('/auth/forgot-password', { identifier });

/** POST /api/auth/reset-password */
export const resetPassword = (token, password) =>
  _post('/auth/reset-password', { token, password });

/** POST /api/auth/change-password — force-change after an admin-issued reset. */
export const changePassword = (password) =>
  _post('/auth/change-password', { password }, { auth: true });

/** GET /api/auth/me/nav — operator's NAV slice (share_pct × firm NAV). */
export const fetchMyNav = () => _get('/auth/me/nav', { auth: true });

/** GET /api/auth/whoami — role + capability bootstrap. No auth required;
 *  anonymous demo sessions get back `{ role: 'demo', caps: [...] }`. */
export const fetchWhoami = () => _get('/auth/whoami', { auth: _hasToken() });

/** GET /api/auth/firm-nav — public unauthenticated firm-aggregate NAV.
 *  Used by NavCard on /performance for anonymous visitors so they see
 *  the live firm NAV without signing in. Backend caches at 30 s. */
export const fetchFirmNavPublic = () => _get('/auth/firm-nav', { auth: false });

/** GET /api/meta/fx-rates — INR-based exchange rate table for the
 *  navbar currency selector (`currencyStore.svelte.js`). Display-only,
 *  never a trading input. No auth required — the selector itself has
 *  no capability gate, so an anonymous/demo session can switch
 *  currencies too. `{ base: "INR", rates: {"USD": <rate>, ...} | null,
 *  as_of: <iso> | null }` — `rates: null` means a genuine fetch failure
 *  with no fresh cache on the backend side; callers must handle that
 *  gracefully (see currencyStore's own `convertFromInr`). */
export const fetchFxRates = () => _get('/meta/fx-rates', { auth: false });

/** POST /api/auth/impersonate/{username} — start a support session as
 *  the target user. Returns a LoginResponse-shaped object with a fresh
 *  30-min JWT carrying imp_by=actor. Caller should hand the response
 *  to authStore.startImpersonation. */
export const impersonateUser = (username) =>
  _post(`/auth/impersonate/${encodeURIComponent(username)}`, null, { auth: true });

/** POST /api/auth/stop-impersonate — end the current support session.
 *  Returns a LoginResponse for the ORIGINAL actor. Caller hands the
 *  response to authStore.stopImpersonation. */
export const stopImpersonation = () =>
  _post('/auth/stop-impersonate', null, { auth: true });

// ── Public data endpoints (read-only — no JWT required) ──────────────────────
// Pass auth header if available — backend masks accounts for non-admin
// Pass `fresh=true` to make the server bypass its 30-second cache and
// pull a live broker snapshot. The Refresh button uses it; page mount
// + WebSocket-driven auto-refresh rely on the cached value.
/**
 * Build query string for the three book endpoints.
 * `skipLtp` (per-exchange close-snapshot lifecycle, Jul 2026) forces the
 * daily_book snapshot path even when a segment is open. RefreshButton
 * passes this during both-markets-closed clicks so cash/margins/holdings
 * refresh from the broker while LTPs stay frozen at the snapshot value.
 */
function _bookQs(fresh, skipLtp) {
  const q = [];
  if (fresh)   q.push('fresh=1');
  if (skipLtp) q.push('skip_ltp=1');
  return q.length ? `?${q.join('&')}` : '';
}
// Concurrent identical book GETs (several stores mounting on one page each
// call fetchPositions() within the same tick) share ONE network request.
// Each caller gets its own structuredClone so a consumer mutating rows can
// never leak into another store. Settled requests are dropped immediately,
// so the next poll always hits the network; `fresh=1` is never shared.
/** @type {Map<string, Promise<any>>} */
const _bookInflight = new Map();
// Cold load: several independent stores (book poller, NavStrip, Pulse) each
// ask for the same book within one burst. A response that settled less than
// this long ago is reused (cloned) instead of re-fetched; poll cadence is
// seconds, so a poll never sees data older than one tick.
const BOOK_REUSE_MS = 1000;
/** @type {Map<string, {p: Promise<any>, t: number}>} */
const _bookSettled = new Map();
/** @param {string} path @param {boolean} fresh */
function _getBookShared(path, fresh) {
  // throwOnTimeout: a swallowed 15s abort must reject (store keeps last-good
  // + backs off), never resolve null (which parsed to an empty book).
  const opts = { auth: _hasToken(), throwOnTimeout: true };
  if (fresh) return _get(path, opts);
  const key = `${path}|${opts.auth}`;
  let p = _bookInflight.get(key);
  if (!p) {
    const recent = _bookSettled.get(key);
    if (recent && Date.now() - recent.t < BOOK_REUSE_MS) {
      p = recent.p;
    } else {
      const mine = _get(path, opts);
      p = mine;
      _bookInflight.set(key, mine);
      const drop = () => { if (_bookInflight.get(key) === mine) _bookInflight.delete(key); };
      mine.then((r) => { drop(); if (r != null) _bookSettled.set(key, { p: Promise.resolve(r), t: Date.now() }); }, drop);
    }
  }
  return p.then((r) => (r && typeof r === 'object' && typeof structuredClone === 'function' ? structuredClone(r) : r));
}
export const fetchHoldings  = ({ fresh = false, skipLtp = false } = {}) =>
  _getBookShared(`/holdings/${_bookQs(fresh, skipLtp)}`, fresh);
export const fetchPositions = ({ fresh = false, skipLtp = false } = {}) =>
  _getBookShared(`/positions/${_bookQs(fresh, skipLtp)}`, fresh);
export const fetchFunds     = ({ fresh = false, skipLtp = false } = {}) =>
  _getBookShared(`/funds/${_bookQs(fresh, skipLtp)}`, fresh);

// ── Protected endpoints (require JWT — order mutations) ───────────────────────
export const fetchOrders    = () => _get('/orders/',    { auth: true, throwOnTimeout: true });
// auth: optional — demo sessions (no JWT) can now reach /api/accounts/ via
// auth_or_demo_guard and receive masked account codes. Passing the token when
// present ensures admin callers get unmasked codes; anonymous viewers get
// D1####/ZG####/etc. so the account picker is populated on demo pages.
export const fetchAccounts  = () => _get('/accounts/', { auth: _hasToken() });

// ── Public endpoints (no JWT needed) ─────────────────────────────────────────
export const fetchMarket  = () => _get('/market/');
export const fetchNews    = () => _get('/news/');
export const fetchOutlook = () => _get('/market/outlook');

// ── Agent endpoints (admin) ───────────────────────────────────────────────────
export const fetchAgents      = () => _get('/agents/', { auth: true });

// ── Grammar tokens (admin) ────────────────────────────────────────────────────
// The Agent-grammar catalog — condition / notify / action tokens backing every
// agent. System tokens are toggle-only; custom tokens support full CRUD.
export const fetchGrammarTokens = (grammar) =>
  _get(`/admin/grammar/tokens${grammar ? `?grammar=${encodeURIComponent(grammar)}` : ''}`,
       { auth: true });
export const patchGrammarToken  = (id, payload) =>
  _patch(`/admin/grammar/tokens/${id}`, payload, { auth: true });
export const createGrammarToken = (payload) =>
  _post('/admin/grammar/tokens', payload, { auth: true });
export const deleteGrammarToken = (id) =>
  _del(`/admin/grammar/tokens/${id}`, { auth: true });
export const reloadGrammarRegistry = () => _post('/admin/grammar/reload', {}, { auth: true });

// Agent templates ("Tokens") — RETIRED (Sprint D2, Agent/Bracket/
// Template unification phase, 2026-10). The separate `/admin/fragments`
// CRUD + its backing `agent_fragments` table / `AgentTemplate` model are
// gone; a saved condition/notify sub-tree is now just an ordinary
// `Agent(kind='template')` row, authored/edited/deleted via the SAME
// `createAgent`/`updateAgent`/`deleteAgent` exports every other agent
// kind uses (see `consoleDispatch.js`'s `submitConsoleToken`/
// `updateConsoleToken`).

// Order templates ("Brackets") — RETIRED (Track 3, T3.1/T3.2, 2026-11,
// Bracket/Template/GTT removal). `fetchOrderTemplates`/`fetchOrderTemplate`/
// `createOrderTemplate`/`patchOrderTemplate`/`deleteOrderTemplate`
// (`/admin/templates/...`) and `previewTicketTemplate`
// (`/orders/ticket/preview`) are gone — the backend routes they called
// (`backend/api/algo/template_attach.py`, `bracket_registry.py`) were
// deleted along with the rest of the Bracket engine.

// ── Hedge proxies (admin) ───────────────────────────────────────────────
// Cross-reference table for proxy hedges (GOLDBEES → GOLD etc.). Backs
// the /admin/derivatives Underlying picker's proxy-aware Tier 4 + the
// proxy-eq leg math. Stage 2 lifted out of the frontend static const.
export const fetchHedgeProxies   = () => _get('/admin/hedge-proxies/', { auth: true });

// ── Payoff clip (admin/derivatives Payoff card — "Download" action) ────
// POST /api/derivatives/payoff-clip returns a binary video/mp4 body, not
// JSON, so this bypasses the shared _request() pipeline (which always
// calls res.json()) and its 15s default timeout (which silently resolves
// to null on abort — wrong for a real-money-adjacent action whose whole
// point is "don't fail silently", and too short for a server-side
// matplotlib+ffmpeg render that can queue behind a process-wide
// semaphore). It reuses the same auth-header / 401 / masked-console-log
// conventions as the shared pipeline.
//
// Returns { blob, filename } on success. Throws an Error with
// `.status` / `.detail` / `.fullMessage` on any non-2xx response, and a
// plain Error (name='TimeoutError' when the internal timeout — not a
// caller-supplied signal — fired) on network failure. Status-specific
// text per the route's own documented error cases (401/403/404/422/500):
// 401 follows the shared _handle401 (logout + redirect to /signin, same
// as every other authed call) rather than returning a message, since a
// toast would not survive the navigation anyway.
function _payoffClipErrorText(/** @type {number} */ status, /** @type {unknown} */ detail) {
  if (status === 403) return detail ? _fullDetail(detail) : 'Not authorised for this account.';
  if (status === 404) return detail ? _fullDetail(detail) : 'No position history to render.';
  if (status === 422) return detail ? _fullDetail(detail) : 'Invalid date range.';
  if (status >= 500)  return 'Clip rendering failed — try again.';
  return detail ? _fullDetail(detail) : 'Request failed.';
}

/**
 * @param {{underlying: string, accounts: string[], start_date?: string, end_date?: string}} payload
 * @param {{signal?: AbortSignal}} [opts] - Pass an AbortSignal (e.g. tied
 *   to component unmount) to cancel an in-flight render; omitting it
 *   falls back to an internal 150s ceiling (the render can legitimately
 *   queue behind another in-progress render on the shared semaphore).
 * @returns {Promise<{blob: Blob, filename: string}>}
 */
export async function fetchPayoffClip(payload, opts = {}) {
  const path = '/derivatives/payoff-clip';
  const { signal } = opts;
  const headers = { ..._authHeaders(), 'Content-Type': 'application/json' };
  const _ac = signal ? null : new AbortController();
  const _timeoutId = _ac ? setTimeout(() => _ac.abort(), 150_000) : null;
  let res;
  try {
    res = await fetch(`${BASE}${path}`, {
      method: 'POST',
      headers,
      body: JSON.stringify(payload),
      signal: signal ?? _ac?.signal,
    });
  } catch (e) {
    if (_timeoutId != null) clearTimeout(_timeoutId);
    if (/** @type {any} */ (e)?.name === 'AbortError') {
      if (_ac) {
        const timeoutErr = new Error('Clip render timed out.');
        timeoutErr.name = 'TimeoutError';
        throw timeoutErr;
      }
      throw e; // caller-supplied signal (e.g. unmount) — propagate as-is
    }
    _logApiError(path, null, /** @type {any} */ (e)?.message || e);
    throw new Error('No connection.');
  }
  if (_timeoutId != null) clearTimeout(_timeoutId);
  if (res.status === 401) {
    _handle401();
    throw new Error('Session expired — sign in again.');
  }
  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    const detail = errBody?.detail || res.statusText || null;
    _logApiError(path, res.status, detail);
    const err = new Error(_payoffClipErrorText(res.status, detail));
    /** @type {any} */ (err).status = res.status;
    /** @type {any} */ (err).detail = detail;
    /** @type {any} */ (err).extra = errBody?.extra;
    /** @type {any} */ (err).fullMessage = detail ? _fullDetail(detail) : err.message;
    throw err;
  }
  const blob = await res.blob();
  const cd = res.headers.get('Content-Disposition') || '';
  const m = /filename="?([^";]+)"?/i.exec(cd);
  const underlying = String(payload?.underlying || 'clip').trim().toLowerCase() || 'clip';
  const filename = m ? m[1] : `payoff-clip-${underlying}.mp4`;
  return { blob, filename };
}

/** Strategies (slice 6) — list / detail / mutate. Demo can READ. */
export const fetchStrategies      = ({ activeOnly = false } = {}) =>
  _get(`/strategies/${activeOnly ? '?active_only=1' : ''}`, { auth: _hasToken() });
export const fetchStrategy        = (id) =>
  _get(`/strategies/${id}`, { auth: _hasToken() });
export const createStrategy       = (payload) =>
  _post('/strategies/', payload, { auth: true });
export const updateStrategy       = (id, payload) =>
  _patch(`/strategies/${id}`, payload, { auth: true });
export const deleteStrategy       = (id) =>
  _del(`/strategies/${id}`, { auth: true });
export const fetchStrategyLots    = (id, { includeClosed = true, limit = 500 } = {}) => {
  const q = new URLSearchParams();
  if (!includeClosed) q.set('include_closed', '0');
  if (limit) q.set('limit', String(limit));
  return _get(`/strategies/${id}/lots${q.toString() ? '?' + q.toString() : ''}`,
              { auth: _hasToken() });
};
export const fetchStrategySnapshots = (id, { days = 90 } = {}) =>
  _get(`/strategies/${id}/snapshots?days=${Number(days) || 90}`,
       { auth: _hasToken() });
export const fetchStrategyMetrics = (id, { days = 90 } = {}) =>
  _get(`/strategies/${id}/metrics?days=${Number(days) || 90}`,
       { auth: _hasToken() });

/** Firm NAV (slice 7j) — daily aggregate.
 *  Pass `signal` to cancel a pending fetch (e.g. component unmount or
 *  a caller-managed AbortController timeout). */
export const fetchNavHistory = ({ days = 90, signal = undefined } = {}) =>
  _get(`/nav/?days=${Number(days) || 90}`, { auth: _hasToken(), signal });
/** GET /api/nav/by-account — LIVE per-account NAV breakdown (same
 *  per-account compute_firm_nav() computation as the firm total — each
 *  row carries its own `nav_formula`, "v5" or "v4_fallback", since
 *  2026-11-30; see backend/api/routes/nav.py's NavByAccountRow
 *  docstring). SSOT for PerformancePage's NAV grid — replaces the
 *  removed client-side navRowForAccount/navByAccount formula in
 *  data/nav.js. Unauthenticated callers get masked account codes (same
 *  pattern as /funds, /positions, /holdings), so no explicit auth flag
 *  is required. */
export const fetchNavByAccount = () =>
  _get('/nav/by-account', { auth: _hasToken() });
/** Investor portal admin (slice 7L) — token mint/revoke per LP.
 *  Returned token from mint is shown ONCE; subsequent list calls
 *  surface only a preview. Mirrors MCP token mint UX. */
export const fetchInvestorTokens = (/** @type {number} */ userId) =>
  _get(`/admin/users/${userId}/investor-tokens`, { auth: true });
export const mintInvestorToken   = (/** @type {number} */ userId,
                                    /** @type {{expires_in_days?:number, note?:string}} */ body = {}) =>
  _post(`/admin/users/${userId}/investor-tokens`, body, { auth: true });
export const revokeInvestorToken = (/** @type {number} */ userId, /** @type {number} */ tokenId) =>
  _del(`/admin/users/${userId}/investor-tokens/${tokenId}`, { auth: true });

/** Monthly statement audit (slice 7M continuation). */
export const fetchStatementAudit = ({ year = 0, month = 0 } = {}) => {
  const q = new URLSearchParams();
  if (year)  q.set('year',  String(year));
  if (month) q.set('month', String(month));
  const tail = q.toString() ? `?${q}` : '';
  return _get(`/admin/statements/${tail}`, { auth: true });
};
export const sendStatementNow = (/** @type {{user_id:number, year:number, month:number}} */ body) =>
  _post('/admin/statements/send', body, { auth: true });
export const deleteStatementRow = (/** @type {number} */ rowId) =>
  _del(`/admin/statements/${rowId}`, { auth: true });

/** Investor events — subscription / redemption / bootstrap journal
 *  (slice 7N). Passive log today; the next slice consumes these
 *  events for units-based NAV math. */
export const fetchInvestorEvents = (/** @type {number} */ userId) =>
  _get(`/admin/users/${userId}/investor-events`, { auth: true });
export const createInvestorEvent = (/** @type {number} */ userId,
                                    /** @type {{event_type:string, event_date:string, amount:number, nav_per_unit:number, note?:string}} */ body) =>
  _post(`/admin/users/${userId}/investor-events`, body, { auth: true });
export const deleteInvestorEvent = (/** @type {number} */ userId, /** @type {number} */ eventId) =>
  _del(`/admin/users/${userId}/investor-events/${eventId}`, { auth: true });

/** History — multi-day forensic surface (orders / trades / funds).
 *  Gated by view_audit cap (admin / risk / ops). */
const _toQs = (params) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') q.set(k, String(v));
  }
  const qs = q.toString();
  return qs ? '?' + qs : '';
};
export const fetchHistoryOrders = (params = {}) =>
  _get(`/admin/history/orders${_toQs(params)}`, { auth: true });
export const fetchHistoryTrades = (params = {}) =>
  _get(`/admin/history/trades${_toQs(params)}`, { auth: true });
export const fetchHistoryFunds  = (params = {}) =>
  _get(`/admin/history/funds${_toQs(params)}`,  { auth: true });
export const backfillHistoryFunds = (/** @type {{account:string, from_date:string, to_date:string}} */ body) =>
  _post('/admin/history/funds/backfill', body, { auth: true });
/** Realized P&L by expiry cycle — sourced from the Kite Console P&L-
 *  statement sync / Dhan REST backfill (broker_pnl_history table). Params: account,
 *  segment, instrument_type, symbol_root, expiry_from, expiry_to (all
 *  optional). See $lib/data/realizedPnlHistory.js for the param builder
 *  + response normalizer this is paired with. */
export const fetchHistoryRealizedPnl = (params = {}) =>
  _get(`/admin/history/realized-pnl${_toQs(params)}`, { auth: true });
/** Account × month realized-P&L pivot for the Performance page's
 *  "Historical Performance" container. Params: accounts, months (both
 *  optional, comma-separated — omitted/empty means "all"). See
 *  $lib/data/historicalPnlByMonth.js for the param builder + response
 *  normalizer this is paired with. `_toQs` (URLSearchParams-backed, not
 *  hand-built string concatenation) is load-bearing here specifically —
 *  masked account codes carry a literal '#', which starts a URL
 *  fragment and truncates a hand-built query string; URLSearchParams
 *  percent-encodes it correctly as '%23'. */
export const fetchHistoryPnlByAccountMonth = (params = {}) =>
  _get(`/admin/history/pnl-by-account-month${_toQs(params)}`, { auth: true });
/** Raw Kite/Dhan tradebook — one row per broker trade_id. Params (all
 *  optional): from_date, to_date, account, segment, instrument_type,
 *  symbol_root, exchange, broker, limit, offset. `account` matches
 *  either the raw broker code or its already-masked display form. */
export const fetchHistoryTradebook = (params = {}) =>
  _get(`/admin/history/tradebook${_toQs(params)}`, { auth: true });
/** Raw Kite Console Funds Statement ledger — one row per voucher.
 *  Params (all optional): from_date, to_date, account, segment,
 *  broker, limit, offset. */
export const fetchHistoryLedger = (params = {}) =>
  _get(`/admin/history/ledger${_toQs(params)}`, { auth: true });

/** GET /api/admin/audit — paginated audit log with filters. Gated
 *  by the `view_audit` cap server-side (admin / risk / ops). */
export const fetchAuditLog = (params = {}) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') q.set(k, String(v));
  }
  const qs = q.toString();
  return _get(`/admin/audit/${qs ? '?' + qs : ''}`, { auth: true });
};
export const createHedgeProxy    = (payload) =>
  _post('/admin/hedge-proxies/', payload, { auth: true });
export const updateHedgeProxy    = (id, payload) =>
  _patch(`/admin/hedge-proxies/${id}`, payload, { auth: true });
export const deleteHedgeProxy    = (id) =>
  _del(`/admin/hedge-proxies/${id}`, { auth: true });
// Stage 3 — run a 60-day daily-returns regression for the pair on the
// server and write β + R² back to the row.
export const computeHedgeProxy   = (id) =>
  _post(`/admin/hedge-proxies/${id}/compute`, {}, { auth: true });

// ── Code metrics (admin) ─────────────────────────────────────────────────
// Per-release snapshot history for `/admin/metrics`. Read-only — rows
// are produced by `scripts/capture_metrics.py`, never via HTTP.
export const fetchCodeMetricsList = (limit = 50, offset = 0) =>
  _get(`/admin/code-metrics/?limit=${limit}&offset=${offset}`, { auth: true });
export const fetchCodeMetricsDetail = (releaseTag) =>
  _get(`/admin/code-metrics/${encodeURIComponent(releaseTag)}`, { auth: true });
export const fetchCodeMetricsTrend = (metric, limit = 50) =>
  _get(`/admin/code-metrics/trends?metric=${encodeURIComponent(metric)}&limit=${limit}`, { auth: true });

// ── Perf snapshots (admin) ──────────────────────────────────────────────
/** GET /api/admin/perf/history?page=<name>&days=<N>
 *  Returns { page_or_route, rows: [{captured_at, loc, cc_max, ...}] }
 */
export const fetchPerfHistory = (page, days = 30) =>
  _get(`/admin/perf/history?page=${encodeURIComponent(page)}&days=${days}`, { auth: true });
/** GET /api/admin/perf/latest — one row per (side, page_or_route). */
export const fetchPerfLatest = () =>
  _get('/admin/perf/latest', { auth: true });
/** GET /api/admin/perf/regressions?days=7&threshold_pct=10 */
export const fetchPerfRegressions = (days = 7, threshold_pct = 10) =>
  _get(`/admin/perf/regressions?days=${days}&threshold_pct=${threshold_pct}`, { auth: true });

// ── Exchange schedule (admin) ────────────────────────────────────────────
/** GET /api/admin/exchange-schedule — list all rows (defaults first, then by date). */
export const fetchExchangeSchedule   = (country = '') =>
  _get(`/admin/exchange-schedule${countryQuery(country)}`, { auth: true });
/** POST /api/admin/exchange-schedule — create a row.
 *  @param {object} dto - gate, exchanges, date, weekdays, session_name, times as HH:MM:SS … */
export const createExchangeSchedule  = (dto) =>
  _post('/admin/exchange-schedule', dto, { auth: true });
/** PUT /api/admin/exchange-schedule/{id} — full replace of one row. */
export const updateExchangeSchedule  = (/** @type {number} */ id, /** @type {object} */ dto) =>
  _put(`/admin/exchange-schedule/${id}`, dto, { auth: true });
/** DELETE /api/admin/exchange-schedule/{id} — remove a date-override row.
 *  Default rows (date=null) are protected server-side and return 409. */
export const deleteExchangeSchedule  = (/** @type {number} */ id) =>
  _del(`/admin/exchange-schedule/${id}`, { auth: true });

// ── Settings (admin) ────────────────────────────────────────────────────
export const fetchSettings     = (country = '') =>
  _get(`/admin/settings/${countryQuery(country)}`, { auth: true });
/** polling.* rows only, readable by every books-visible role (#91). */
export const fetchPollingSettings = () => _get('/settings/polling/', { auth: true });
export const fetchSettingCountries = () => _get('/admin/settings/countries', { auth: true });
export const fetchSetting      = (key) => _get(`/admin/settings/${encodeURIComponent(key)}`, { auth: true });
export const updateSetting     = (key, value, country = '') =>
  _patch(`/admin/settings/${encodeURIComponent(key)}${countryQuery(country)}`,
         { value: String(value) },
         { auth: true });
export const resetSetting      = (key, country = '') =>
  _post(`/admin/settings/${encodeURIComponent(key)}/reset${countryQuery(country)}`, {}, { auth: true });
export const fetchRecentAgentEvents = (n = 100) => _get(`/agents/events/recent?n=${n}`, { auth: true });
export const createAgent      = async (payload) => surfaceWarnings(await _post('/agents/', payload, { auth: true }));

// GET /api/agents/renderers — one entry per available event-agent
// renderer: [{key, label, description}, ...]. Never hardcode this
// list in the frontend — it's sourced live from the alert pipeline.
export const fetchAgentRenderers = () => _get('/agents/renderers', { auth: true });

// GET /api/admin/global-switches — current { paper_trading_mode, default_agent_trade_mode }.
export const fetchGlobalSwitches = () => _get('/admin/global-switches', { auth: true });
// PATCH /api/admin/global-switches — master execution switches,
// audit-logged server-side. { paper_trading_mode?: bool,
// default_agent_trade_mode?: string }.
export const updateGlobalSwitches = (payload) =>
  _patch('/admin/global-switches', payload, { auth: true });

// Dry-validate a condition tree against the grammar registry. Returns
// { ok: bool, errors: string[], grammar: 'v2' }.
export const validateAgentCondition = (condTree) =>
  _post('/agents/validate-condition', condTree, { auth: true });

// item 4 (grammar-unification plan) — thin wrapper for the `help(<name>)`
// DSL statement's read-only catalog lookup. Calls the SAME `help_lookup`
// resolver the real `help(...)` agent-action dispatches through (see
// `backend/api/routes/agents.py:help_lookup_route`'s own doc) — Console's
// submit path renders the result inline rather than only logging it.
// Returns { action, status, name, matches: [{grammar_kind, token_kind,
// token, description, signature, docstring}, ...] }.
export const lookupHelpToken = (name) =>
  _post('/agents/help', { name }, { auth: true });

// ── Market simulator control plane (/api/simulator/*) ─────────────────
// Gated by cap_in_<branch>.simulator in backend_config.yaml. Default:
// dev on, prod off. Server returns 400 when the flag is off.
export const fetchSimScenarios    = () => _get('/simulator/scenarios', { auth: true });
export const fetchSimStatus       = () => _get('/simulator/status', { auth: true });
// `opts` may include:
//   seed_mode: 'scripted' | 'live' | 'live+scenario'
//   agent_ids: number[]   (restrict isolation to these agents)
//   positions_every_n_ticks: number | null
//     — positions cadence override; null = fall back to scenario YAML or
//       the DB setting `simulator.positions_every_n_ticks`.
//   market_state_preset: one of pre_open | at_open | mid_session |
//       pre_close | at_close | post_close | expiry_day, or null to use
//       the scenario's YAML value.
//   pct_overrides: array of per-tick decimal pct values (0.05 = 5%).
//       Replaces each pct-typed move's `value` in that tick; null entries
//       keep the scenario YAML default.
//   symbols: array of tradingsymbols to restrict the sim to. After
//       seeding, positions whose symbol isn't in this list are dropped.
//       Empty / null = all positions.
//   force: admin-only takeover of another operator/tab's already-active
//       sim/replay session. Default false — the server returns 409 when
//       another session owns the sandbox; passing true stops it first.
export const startSim             = (scenario, rate_ms = 2000, opts = {}) =>
  _post('/simulator/start',
        { scenario, rate_ms,
          seed_mode:               opts.seed_mode || 'scripted',
          agent_ids:               opts.agent_ids || null,
          positions_every_n_ticks: opts.positions_every_n_ticks ?? null,
          market_state_preset:     opts.market_state_preset || null,
          pct_overrides:           opts.pct_overrides           || null,
          symbols:                 opts.symbols                 || null,
          spread_pct:              opts.spread_pct              ?? null,
          custom_positions:        opts.custom_positions        || null,
          record_mode:             !!opts.record_mode,
          recording_label:         opts.recording_label || null,
          force:                   !!opts.force },
        { auth: true });
export const stopSim              = () => _post('/simulator/stop', {}, { auth: true });
export const stepSim              = () => _post('/simulator/step', {}, { auth: true });
export const runSimCycle          = () => _post('/simulator/run-cycle', {}, { auth: true });
export const clearSimArtefacts    = () => _post('/simulator/clear', {}, { auth: true });
export const seedSimLive          = () => _post('/simulator/seed-live', {}, { auth: true });

// Sim recordings — deterministic event log per run. SimReplayDriver
// (Phase 2c) consumes a recording row and re-emits the events into
// the same SimDriver display buffers so the operator's screen during
// playback is identical to the original run.
export const fetchSimRecordings   = (limit = 50) =>
  _get(`/simulator/recordings?limit=${limit}`, { auth: true });
export const fetchSimRecording    = (id) =>
  _get(`/simulator/recordings/${id}`, { auth: true });
export const deleteSimRecording   = (id) =>
  _del(`/simulator/recordings/${id}`, { auth: true });
// Sim-recording replay controls (distinct from /replay/* below which
// drives the historical-OHLCV Backtest tab).
export const fetchSimReplayStatus = () =>
  _get('/simulator/replay/status', { auth: true });
export const startSimReplay       = (recordingId, speed = 1.0) =>
  _post('/simulator/replay/start', { recording_id: recordingId, speed }, { auth: true });
export const stopSimReplay        = () =>
  _post('/simulator/replay/stop', {}, { auth: true });
export const pauseSimReplay       = () =>
  _post('/simulator/replay/pause', {}, { auth: true });
export const resumeSimReplay      = () =>
  _post('/simulator/replay/resume', {}, { auth: true });
export const stepSimReplay        = () =>
  _post('/simulator/replay/step', {}, { auth: true });

// Sim GTT book — place / list / cancel template-driven triggers inside
// the active sim. The orchestrator path (OrderTicket template fan-out)
// reaches this via the same endpoints used by integration tests.
export const fetchSimGtts         = () => _get('/simulator/gtt', { auth: true });
export const placeSimGtt          = (payload) =>
  _post('/simulator/gtt', payload, { auth: true });
export const cancelSimGtt         = (gttId) =>
  _del(`/simulator/gtt/${encodeURIComponent(gttId)}`, { auth: true });

// Agent-generated orders from the algo_orders table. Returns live + sim
// by default; pass `mode='live'` or `'sim'` to scope. Used by the Order
// tab of the LogPanel on /agents and /admin/simulator.
export const fetchAlgoOrdersRecent = (n = 100, mode = 'all') =>
  _get(`/orders/algo/recent?n=${n}&mode=${mode}`, { auth: true });

/** GET /api/orders/chases/active — every algo_orders row currently in
 *  OPEN state across paper / live / shadow modes. Used by the Chase
 *  card on /orders to surface in-flight chases the operator can kill.
 */
let _chasesInflight = null;
export const fetchActiveChases = () => {
  // ChaseCard's poll and the shared open-orders feed ask in the same burst:
  // concurrent callers share one request (each gets its own copy).
  if (!_chasesInflight) {
    const p = _get('/orders/chases/active', { auth: true });
    _chasesInflight = p;
    const drop = () => { if (_chasesInflight === p) _chasesInflight = null; };
    p.then(drop, drop);
  }
  return _chasesInflight.then((r) => (r && typeof r === 'object' && typeof structuredClone === 'function' ? structuredClone(r) : r));
};

/** POST /api/orders/chases/{id}/kill — best-effort cancel of an
 *  in-flight chase (paper: engine flip; live: broker.cancel_order).
 *  Admin-only. */
export const killChase = (algoOrderId) =>
  _post(`/orders/chases/${algoOrderId}/kill`, {}, { auth: true });

/** POST /api/orders/algo/reconcile — admin sweep that syncs stale
 *  OPEN rows against the broker. Returns {scanned, updated, missing}. */
export const reconcileAlgoOrders = () =>
  _post('/orders/algo/reconcile', {}, { auth: true });
// `retryTemplateAttach` (POST /api/orders/{algo_order_id}/retry-template)
// removed 2026-11 (Track 3, T3.4, Bracket/Template/GTT removal) —
// `apply_template_to_order` is gone server-side.
/** POST /api/orders/{broker_order_id}/reconcile — re-sync ONE order
 *  against the broker. Body `{account}` tells the route which Kite
 *  handle to query. Returns
 *  {broker_order_id, broker_status, algo_status, updated, note}. */
export const reconcileSingleOrder = (brokerOrderId, account) =>
  _post(`/orders/${brokerOrderId}/reconcile`, { account }, { auth: true });

// ── Order drafts (2026-10) — server-persisted "Add to Payoff" rows ───────
// Backs payoffDrafts.svelte.js. mode='draft' AlgoOrder rows; never reach
// a broker. See backend DraftOrderRequest/DraftOrderPatchRequest docstrings
// (backend/api/schemas.py) for the exact field shapes.
/** GET /api/orders/drafts — every draft row, newest first. */
export const fetchDrafts = () => _get('/orders/drafts', { auth: true });
/** POST /api/orders/drafts — create a draft. Returns { id }. */
export async function createDraft(payload) {
  const { fp, key } = beginIntent(payload);  // GAP-68: a double click makes one draft
  try {
    return await _post('/orders/drafts', payload, { auth: true, headers: { [IDEMPOTENCY_HEADER]: key } });
  } finally {
    settleIntent(fp);
  }
}
/** PATCH /api/orders/drafts/{id} — update fields on an existing draft;
 *  omitted fields are left unchanged. Returns the updated AlgoOrderInfo. */
export const updateDraft = (id, payload) => _patch(`/orders/drafts/${id}`, payload, { auth: true });
/** DELETE /api/orders/drafts/{id} — remove a draft. 404 means it's
 *  already gone (e.g. the backend's own post-ticket-success cleanup
 *  raced this call) — callers should treat that as success. */
export const deleteDraft = (id) => _del(`/orders/drafts/${id}`, { auth: true });

// Synthesize-and-start — scenario generated live from the agent's condition
// tree. Preferred over manually picking a scenario when the goal is "test
// this specific agent."
export const startSimForAgent     = (agentId, rate_ms = 2000) =>
  _post(`/simulator/start-for-agent/${agentId}?rate_ms=${rate_ms}`, {}, { auth: true });
export const fetchSimEvents       = (n = 50) => _get(`/simulator/events/recent?limit=${n}`, { auth: true });
export const fetchSimOrders       = (n = 50) => _get(`/simulator/orders/recent?limit=${n}`, { auth: true });
export const fetchSimTicks        = (n = 100) => _get(`/simulator/ticks/recent?limit=${n}`, { auth: true });

// ── Simulator iteration framework (Phase 1 endpoints) ─────────────────
// `/start-run` runs N iterations sequentially with optional regime
// round-robin + seed derivation. Each iteration's slug + summary is
// persisted to `sim_iterations`. The form on /admin/simulator iteration
// tab pre-fills from `/defaults`, validates, and submits to /start-run.
export const fetchSimDefaults     = () =>
  _get('/simulator/defaults', { auth: true });

/**
 * @param {{
 *   iterations:               number,
 *   max_minutes:              number,
 *   regimes:                  string[],
 *   agent_ids?:               number[] | null,
 *   seed?:                    number | null,
 *   force_close_on_timeout?:  boolean,
 *   seed_mode?:               string,
 *   rate_ms?:                 number | null,
 *   spread_pct?:              number | null,
 *   custom_positions?:        any[] | null,
 * }} payload
 */
export const startSimRun          = (payload) =>
  _post('/simulator/start-run', payload, { auth: true });

export const fetchSimIterations   = (run_id, limit = 50) => {
  const q = new URLSearchParams();
  if (run_id != null) q.set('run_id', String(run_id));
  if (limit)          q.set('limit', String(limit));
  const qs = q.toString();
  return _get(`/simulator/iterations${qs ? '?' + qs : ''}`, { auth: true });
};

export const fetchSimIteration    = (slug) =>
  _get(`/simulator/iterations/${encodeURIComponent(slug)}`, { auth: true });

export const replaySimIteration   = (slug) =>
  _post(`/simulator/iterations/${encodeURIComponent(slug)}/replay`, {}, { auth: true });

export const updateAgent     = async (slug, payload) => surfaceWarnings(await _put(`/agents/${slug}`, payload, { auth: true }));
export const activateAgent   = (slug) => _put(`/agents/${slug}/activate`, undefined, { auth: true });
export const deactivateAgent = (slug) => _put(`/agents/${slug}/deactivate`, undefined, { auth: true });
// Sprint C (2026-10, Phase 2 "Automation redesign") — the Agents-tab row
// list's Delete action is this unified endpoint's first frontend caller;
// DELETE /api/agents/{slug} (non-system only) already existed server-side.
export const deleteAgent      = (slug) => _del(`/agents/${slug}`, { auth: true });
export const interpretAgent  = (command) => _post('/agents/interpret', { command }, { auth: true });

// ── Order mutations (protected) ───────────────────────────────────────────────
// Note: `placeOrder` (POST /orders/place) was retired during the Phase 2/4
// unification — every order surface now opens the shared OrderTicket and
// submits via `placeTicketOrder` → /api/orders/ticket. The backend endpoint
// still exists for any external scripts that may be hitting it directly,
// but no frontend code path calls it.
export const modifyOrder = (orderId, payload) => _put(`/orders/${orderId}`, payload, { auth: true });

// ── Admin endpoints (require admin JWT) ──────────────────────────────────────
export const fetchUsers = () => _get('/admin/users', { auth: true });

// ── Watchlist (any logged-in user) ───────────────────────────────────────────
export const fetchWatchlists      = ()      => _get('/watchlist/', { auth: true });
export const fetchWatchlist       = (id)    => _get(`/watchlist/${id}`, { auth: true });
export const createWatchlist      = (name)  => _post('/watchlist/', { name }, { auth: true });
export const renameWatchlist      = (id, payload) =>
  _patch(`/watchlist/${id}`, payload, { auth: true });
export const deleteWatchlist      = (id)    => _del(`/watchlist/${id}`, { auth: true });
export const addWatchlistItem     = (id, tradingsymbol, exchange, alias = null) =>
  _post(`/watchlist/${id}/items`,
        { tradingsymbol, exchange, ...(alias ? { alias } : {}) },
        { auth: true });
export const removeWatchlistItem  = (wlId, itemId) =>
  _del(`/watchlist/${wlId}/items/${itemId}`, { auth: true });
export const reorderWatchlistItem = (wlId, itemId, sortOrder) =>
  _patch(`/watchlist/${wlId}/items/${itemId}`, { sort_order: sortOrder }, { auth: true });
/** Rename / set alias on a watchlist item.
 *  alias='' clears the alias; non-empty sets it. */
export const renameWatchlistItem  = (wlId, itemId, alias) =>
  _patch(`/watchlist/${wlId}/items/${itemId}`, { alias }, { auth: true });
export const fetchWatchlistQuotes = (id)    => _get(`/watchlist/${id}/quotes`, { auth: true });
export const fetchMovers          = ()      => _get('/watchlist/movers', { auth: true });
/** In-flight batch-quote requests keyed by their sorted key set. Two consumers
 *  that ask for the same keys while the first request is still out (e.g.
 *  PositionStrip's cold-start underlying-spot load fired from three effects)
 *  share one POST and one response, instead of each hitting /quote/batch. */
const _batchQuoteInflight = new Map();
/** Same-key batch that settled under this long ago is reused: NavStrip's
 *  post-load and book-tick spot loads land back to back on cold start. */
const BATCH_REUSE_MS = 1000;
/** @type {Map<string, {res: any, t: number}>} */
const _batchQuoteSettled = new Map();

/** POST /api/quote/batch — fetch LTP/bid/ask/day-change for arbitrary keys.
 *  Concurrent calls with an identical key set share one in-flight request. */
export const batchQuote = (keys) => {
  const sig = [...keys].sort().join(',');
  const pending = _batchQuoteInflight.get(sig);
  if (pending) return pending;
  const recent = _batchQuoteSettled.get(sig);
  if (recent && Date.now() - recent.t < BATCH_REUSE_MS) return Promise.resolve(recent.res);
  const req = _post('/quote/batch', { keys }, { auth: _hasToken() })
    .then((res) => { if (res != null) _batchQuoteSettled.set(sig, { res, t: Date.now() }); return res; })
    .finally(() => _batchQuoteInflight.delete(sig));
  _batchQuoteInflight.set(sig, req);
  return req;
};

/** POST /api/quotes/sparkline
 *  symbols: [{tradingsymbol, exchange}, …]
 *  days: number of daily closes to return (default 5) */
export const fetchSparklines = (symbols, days = 5) =>
  _post('/quotes/sparkline', { symbols, days }, { auth: _hasToken() });
export const createUser = (payload) => _post('/admin/users', payload, { auth: true });

export const approveUser    = (username) => _put(`/admin/users/${username}/approve`,   undefined, { auth: true });
export const rejectUser     = (username) => _put(`/admin/users/${username}/reject`,    undefined, { auth: true });
export const updateUser     = (username, payload) => _put(`/admin/users/${username}`, payload, { auth: true });
export const suspendUser    = (username) => _put(`/admin/users/${username}/suspend`,   undefined,           { auth: true });
export const reinstateUser  = (username) => _put(`/admin/users/${username}/reinstate`, undefined,           { auth: true });
export const terminateUser  = (username) => _put(`/admin/users/${username}/terminate`, undefined,           { auth: true });
export const toggleDesignated = (username, makeDesignated) =>
  _put(`/admin/users/${username}/toggle-designated`, { designated: !!makeDesignated }, { auth: true });
export const adminResetPassword = (username, password) =>
  _put(`/admin/users/${username}/reset-password`,  { password },                        { auth: true });
export const resendVerification = (username) =>
  _post(`/admin/users/${username}/resend-verification`, {},                              { auth: true });
export const markVerified      = (username) =>
  _put(`/admin/users/${username}`, { email_verified: true },                              { auth: true });

export const cancelOrder = (orderId, account, variety = 'regular') => {
  const params = new URLSearchParams({ account, variety });
  return _del(`/orders/${orderId}?${params}`, { auth: true });
};

/** GET /api/orders/gtts/ — standalone broker GTT orders (not the per-filled-
 *  order attached-exit-GTT concept in `attached_gtts_json`/OrderCard — this
 *  is independently-resting GTTs at the broker, regardless of how they got
 *  there). Returns `{gtts: GttRow[], count}` — see `backend/api/schemas.py:GttRow`.
 *  `accounts` (optional array) scopes the response server-side via
 *  `?accounts=` (comma-separated), the same convention as `history.py`'s
 *  account filter. */
export const fetchGtts = (accounts = /** @type {string[]} */ ([])) => {
  const qs = accounts && accounts.length
    ? `?accounts=${encodeURIComponent(accounts.join(','))}`
    : '';
  return _get(`/orders/gtts/${qs}`, { auth: true });
};

/** POST /api/orders/gtts/{gttId}/cancel — cancel a standalone broker GTT.
 *  `exchange` is optional but required by Groww to resolve its segment;
 *  Kite/Dhan ignore it. Admin-only route (guards=[admin_guard] server-side). */
export const cancelGtt = (gttId, account, exchange = '') => {
  const params = new URLSearchParams({ account });
  if (exchange) params.set('exchange', exchange);
  return _post(`/orders/gtts/${encodeURIComponent(gttId)}/cancel?${params}`, {}, { auth: true });
};

// ── Charts (admin-guarded) ────────────────────────────────────────────────────

/** GET /api/charts/symbols?mode=… — list symbols with captured ticks. */
export async function fetchChartSymbols(mode) {
  return _get(`/charts/symbols?mode=${encodeURIComponent(mode)}`, { auth: true });
}

/** GET /api/charts/price-history — ticks + AlgoOrder lifecycle markers. */
export async function fetchChartPriceHistory(mode, symbol, since = null, limit = 600) {
  const p = new URLSearchParams({ mode, symbol, limit: String(limit) });
  if (since) p.set('since', since);
  return _get(`/charts/price-history?${p}`, { auth: true });
}

/** GET /api/charts/paper-status — prod paper engine snapshot for /admin/paper. */
export async function fetchPaperStatus() {
  return _get('/charts/paper-status', { auth: true });
}

/** GET /api/instruments/ — Kite master instrument dump.
 *  Returns { cycle_date, count, items }. Called by instruments.js on a
 *  cache miss; result is persisted to IndexedDB so this fires at most
 *  once per trading day per browser. Token is optional — the endpoint
 *  is accessible to anonymous demo sessions. */
export async function fetchInstruments() {
  return _get('/instruments/', { auth: _hasToken() });
}

/** GET /api/quote — single-symbol quote with top-5 depth. Used by
 *  OrderTicket / OrderDepth to render the bid/ask ladder while the
 *  ticket is open. Polls every ~1 s for live depth. */
export async function fetchQuote(exchange, tradingsymbol) {
  const p = new URLSearchParams({ exchange, tradingsymbol });
  return _get(`/quote/?${p}`, { auth: true });
}

/** POST /api/orders/ticket — operator-initiated order from the
 *  reusable <OrderTicket>. Phase 2: only mode='paper' is wired —
 *  routes through the prod paper engine. mode='live' returns 501
 *  until phase 3. mode='draft' is client-side, never reaches here.
 *
 *  `throwOnTimeout: true` (D3 fix, 2026-09) — a hung/slow submit must
 *  throw a distinct `TimeoutError` rather than silently resolve `null`,
 *  which OrderTicket used to render as a false "order placed" success
 *  with the order id shown as `#?`. */
export function placeTicketOrder(payload) {
  return confirmedSend((flags) => _placeTicketOnce({ ...payload, ...flags }));
}

async function _placeTicketOnce(payload) {
  // GAP-23/75: one key per intent so a double click places once server-side.
  const { fp, key } = beginIntent(payload);
  let resp;
  try {
    resp = await _post('/orders/ticket', payload,
      { auth: true, throwOnTimeout: true, headers: { [IDEMPOTENCY_HEADER]: key } });
  } finally {
    settleIntent(fp);
  }
  // 2026-11-06 live fix (operator: "chase info display gets delayed
  // after placing the order") — the 2026-11-05 kickChasePoll fix only
  // covered OrderTicket.svelte's own submit() and SymbolPanel's
  // submitBasket(). OptionChainTab's per-leg Chain submit,
  // consoleDispatch's CLI order statement, and the derivatives page's
  // own quick-order action all call this function DIRECTLY, bypassing
  // both of those wrapper success handlers — none of them ever force a
  // poll, so a chase placed through any of those paths still waited
  // out ChaseCard's own 15-30s idle cadence. Moved here (the one
  // function every caller funnels through) so every current and future
  // caller gets it for free, instead of each call site needing its own
  // copy — same gate OrderTicket.svelte used: live mode, a real limit
  // price (chase requires a resting order to re-quote), chase armed.
  if (
    String(payload?.mode).toLowerCase() === 'live'
    && payload?.chase === true
    && String(payload?.order_type).toUpperCase() === 'LIMIT'
  ) {
    kickChasePoll();
  }
  return resp;
}

/** POST /api/orders/preflight — pre-submit cost/margin estimate. Reuses
 *  the live-order safety preflight to compute basket_margin (required)
 *  + available_margin via Kite. OrderTicket calls this on field change
 *  (debounced) to show "MARGIN ₹X" / "AVAILABLE ₹Y" inline above Submit.
 *
 *  Returns `{ok, blocked[], diagnostics:{basket_margin_used,
 *  available_margin, margin_shortfall}}`. Never throws on Kite errors —
 *  returns the structured response and the caller handles empty fields. */
export async function previewOrderMargin(payload) {
  return _post('/orders/preflight', payload, { auth: true });
}

/** GET /api/orders/spread-check — reusable bid/ask spread-threshold
 *  check for a single tradingsymbol+exchange. Backs the Chain tab's
 *  pre-submission spread gate (original leg + offset/wing leg); kept
 *  template-agnostic on the backend (`backend.api.algo.spread_check`)
 *  so a future declarative-agent-grammar metric can reuse it too.
 *
 *  Always 200 — a quote-fetch failure degrades to
 *  `{ok: false, status: 'error', reason: '...'}` rather than a 5xx.
 *  `max_spread_pct` is optional — when omitted the backend falls back
 *  to the per-template `wing_max_spread_pct` / global
 *  `templates.wing_max_spread_pct` setting (default 0.5) and echoes
 *  whichever value it actually used back as `threshold_pct` +
 *  `threshold_source` ("override" | "template" | "setting").
 *
 *  Response: `{ ok, tradingsymbol, exchange, threshold_pct,
 *    threshold_source, status: 'ok'|'wide'|'no_quote'|'error',
 *    spread_pct, bid, ask, basis: 'ltp'|'mid'|null, reason }`.
 *  `basis` — the backend prefers `ltp` as the spread% denominator
 *  (matches the wing-scan's own liquidity filter), falling back to
 *  the bid/ask midpoint only when `ltp` isn't available yet.
 *
 *  @param {{tradingsymbol: string, exchange: string, maxSpreadPct?: number|string|null, signal?: AbortSignal}} args
 */
export async function checkOrderSpread({ tradingsymbol, exchange, maxSpreadPct, signal }) {
  const p = new URLSearchParams({
    tradingsymbol: String(tradingsymbol || '').toUpperCase(),
    exchange:      String(exchange || ''),
  });
  if (maxSpreadPct != null && maxSpreadPct !== '') p.set('max_spread_pct', String(maxSpreadPct));
  return _get(`/orders/spread-check?${p}`, { auth: true, signal });
}

/** POST /api/orders/cancel-all — fleet/account-wide cancel-all, optionally
 *  narrowed by symbol/side (Sprint [cancel-all-cli], 2026-10). Live-only —
 *  the backend route has no `mode` param and never routes through
 *  PaperTradeEngine (`backend/api/algo/actions_live.py:cancel_all_orders_scoped`).
 *  Request:  { scope?, account?, symbol?, side? }
 *  Response: { cancelled, errors, scope, account?, symbol?, side?, detail } */
export async function cancelAllOrders(payload) {
  return _post('/orders/cancel-all', payload, { auth: true });
}

/** POST /api/orders/basket — place all legs in one atomic backend call.
 *  Request:  { groups: [{ account, legs: [...] }] }
 *  Response: { groups: [{ account, basket_id, results: [...], margin_required, margin_available }] } */
/**
 * `mode` (2026-11-05 fix, CRITICAL money-safety audit finding) — the
 * caller's own resolved execution mode. Before this param existed,
 * `BasketOrderRequest` had no field to carry it at all, so a Chain
 * basket submitted while the navbar showed SIM/REPLAY placed real LIVE
 * broker orders on prod (the server computed its own `eff_mode`
 * entirely from server-side settings, with zero visibility into the
 * client's navbar state). Any value other than the literal string
 * "live" is treated server-side as "please don't go live" — see
 * `basket_order_handler`'s own comment in orders_basket.py.
 * @param {any[]} groups
 * @param {string} [mode]
 */
export async function placeBasket(groups, mode) {
  // `throwOnTimeout: true` (2026-11-05 fix, HIGH-severity audit
  // finding, same D3 bug class placeTicketOrder was fixed for in
  // 2026-09) — without this, a client-side 15s timeout silently
  // resolved `null`. The caller (SymbolPanel's submitBasket) then read
  // every leg's result as undefined and reported "all legs rejected —
  // no orders placed", even though the server had often already placed
  // them (each live leg pays for preflight + a broker margin call +
  // _start_live_chase's own confirm window, which alone can run up to
  // 15s). A resubmit after that false "all rejected" banner could
  // duplicate every already-placed live order. A timeout now throws a
  // distinctly-named TimeoutError instead, so the caller can render
  // "still processing" and refuse to treat it as a known rejection.
  const body = { groups, ...(mode ? { mode } : {}), ...(takeSpreadAck() ? { confirm_spread: true } : {}),
    ...(recentSpreadMax() ? { max_spread_pct: recentSpreadMax() } : {}) };
  return confirmedSend((flags) => _post('/orders/basket', { ...body, ...flags }, { auth: true, throwOnTimeout: true }));
}

/** POST /api/orders/basket/margin — per-account margin check without placing.
 *  Same shape as placeBasket request.
 *  Response: { groups: [{ account, required, available, shortfall, error }] }
 *
 *  In-memory 1.5 s cache keyed by JSON-stringified payload so rapid
 *  picker changes don't fire redundant round-trips. */
const _basketMarginCache = new Map();
export async function fetchBasketMargin(groups) {
  const key = JSON.stringify(groups);
  const cached = _basketMarginCache.get(key);
  if (cached && Date.now() - cached.ts < 1500) return cached.data;
  const data = await _post('/orders/basket/margin', { groups }, { auth: true });
  _basketMarginCache.set(key, { ts: Date.now(), data });
  return data;
}

/** GET /api/charts/intraday-equity?n=… — rolling intraday P&L buffer.
 *  Returns `{points: [{ts, day_pnl, cum_pnl}]}`. One point per ~5 min
 *  tick during market hours; wiped on IST date rollover. Admin-guarded. */
export const fetchIntradayEquity = (n = 200) =>
  _get(`/charts/intraday-equity?n=${n}`, { auth: true });

/** GET /api/charts/batch — N charts in one round-trip. Returns
 *  `{mode, charts: [ChartResponse, …]}` in the order of `symbols`. */
export async function fetchChartBatch(mode, symbols, since = null, limit = 600) {
  if (!symbols?.length) return { mode, charts: [] };
  const p = new URLSearchParams({
    mode,
    symbols: symbols.join(','),
    limit: String(limit),
  });
  if (since) p.set('since', since);
  return _get(`/charts/batch?${p}`, { auth: true });
}

// ── Broker accounts (admin CRUD) ─────────────────────────────────────

/** GET /api/admin/broker-health — per-account auth/freshness state for the
 *  broker health badge in the navbar. Returns green/amber/red per account
 *  derived from _FETCH_HEALTH / fetch_health_snapshot() tracking. */
export const fetchBrokerHealth = () => _get('/admin/broker-health', { auth: true });

/** GET /api/admin/broker-connection-events — paginated broker connection audit log.
 *  @param {{ account?: string, event_type?: string, since?: string, limit?: number }} params */
export const fetchBrokerConnectionEvents = (params = {}) => {
  const qs = new URLSearchParams();
  if (params.account)    qs.set('account',    params.account);
  if (params.event_type) qs.set('event_type', params.event_type);
  if (params.since)      qs.set('since',      params.since);
  qs.set('limit', String(params.limit ?? 200));
  return _get(`/admin/broker-connection-events?${qs}`, { auth: true });
};

/** GET /api/admin/brokers/order — {account_id: display_order} map for
 *  canonical UI ordering (accountSort.js / accountDisplayOrder store). */
export const fetchBrokerOrder = () => _get('/admin/brokers/order', { auth: true });

/** GET /api/admin/brokers — list every broker account (no secrets). */
export const fetchBrokerAccounts = () => _get('/admin/brokers', { auth: true });

/** GET /api/admin/brokers/{account}/capabilities — Sprint C: broker
 *  capability matrix (gtt_single / gtt_oco / gtt_modify / display_name
 *  / etc) so OrderTicket can render inline warnings on attach. Pure
 *  read of a dataclass; no broker round-trip. */
export const fetchBrokerCapabilities = (acct) =>
  _get(`/admin/brokers/${encodeURIComponent(acct)}/capabilities`, { auth: true });

/** POST /api/admin/brokers — create a new account. */
export async function createBrokerAccount(payload) {
  return _post('/admin/brokers', payload, { auth: true });
}

/** PATCH /api/admin/brokers/{account} — partial update. Empty secrets
 *  fields mean "leave unchanged" so the operator can edit one credential
 *  without re-typing the rest. */
export const updateBrokerAccount = (acct, payload) =>
  _patch(`/admin/brokers/${encodeURIComponent(acct)}`, payload, { auth: true });

/** DELETE /api/admin/brokers/{account}. */
export const deleteBrokerAccount = (acct) =>
  _del(`/admin/brokers/${encodeURIComponent(acct)}`, { auth: true });

/** POST /api/admin/brokers/{account}/test — try profile() and report. */
export async function testBrokerAccount(acct) {
  return _post(`/admin/brokers/${encodeURIComponent(acct)}/test`, {}, { auth: true });
}

/** POST /api/admin/brokers/{account}/restore-priority — reset poll_priority
 *  to 'hot', clear auto-downgrade stamps, bump next_poll to now. */
export async function restoreBrokerPriority(acct) {
  return _post(`/admin/brokers/${encodeURIComponent(acct)}/restore-priority`, {}, { auth: true });
}


// ── Admin outbound email (admin/designated) ─────────────────────────────────

/** POST /api/admin/email-partners — blast a plain-text message to selected partners.
 *  Body: { recipients: string[] | 'all-partners' | 'all-designated' | 'all',
 *           subject: string, body: string }
 *  Returns: { sent_count, failed_count, total, event_id, failures[] } */
export const sendPartnerEmail = (body) =>
  _post('/admin/email-partners', body, { auth: true });

/** GET /api/admin/email-events?n=25 — recent outbound-email audit rows. */
export const fetchEmailEvents = (n = 25) =>
  _get(`/admin/email-events?n=${n}`, { auth: true });

/** POST /api/options/strategy-analytics — multi-leg aggregate analytics. */
// Identical concurrent strategy-analytics requests (effects + the 5s poll
// overlapping a slow server) share ONE network call; settled entries drop.
const _stratInflight = createInflight();
export async function fetchStrategyAnalytics(legs, opts = {}) {
  const body = _strategyBody(legs, opts);
  const r = await _stratInflight.run(JSON.stringify(body), () => _post('/options/strategy-analytics', body, { auth: true, throwOnTimeout: true }));
  return r && typeof r === 'object' && typeof structuredClone === 'function' ? structuredClone(r) : r;
}
function _strategyBody(legs, opts = {}) {
  return {
      legs: (legs || []).map(l => ({
        symbol:   String(l.symbol || '').trim().toUpperCase(),
        qty:      Number(l.qty),
        avg_cost: l.avg_cost == null || l.avg_cost === '' ? null : Number(l.avg_cost),
        ltp:      l.ltp      == null || l.ltp      === '' ? null : Number(l.ltp),
        fallback_ltp: l.fallback_ltp == null || l.fallback_ltp === '' ? null : Number(l.fallback_ltp),
        iv:       l.iv       == null || l.iv       === '' ? null : Number(l.iv),
        // ISO expiry override from the instruments cache — wins over
        // the parser's last-Thursday inference. Critical for MCX
        // commodities (GOLDM expires on the 5th, CRUDEOIL on 19-20).
        expiry:   l.expiry   == null || l.expiry === '' ? null : String(l.expiry),
      })),
      spot:        opts.spot        ?? null,
      span_pct:    opts.span_pct    ?? null,
      points:      opts.points      ?? 51,
      // Default 0 slices — operator removed the T-33% / T-67%
      // intermediate curves from the payoff chart. The backend
      // helpers + IntermediateCurve schema stay in place; flip
      // this to 1-5 to re-enable the overlay.
      time_slices: opts.time_slices ?? 0,
      // What-if DTE slider (OptionsPayoff.svelte's `.payoff-dte-shell`
      // control, 2026-12) — when set, the backend reprices the returned
      // `today_value` curve as if this many days remained to expiry
      // instead of the real current DTE. `null` (default — every other
      // caller) is a byte-identical no-op; the backend bypasses its own
      // leg-curve cache whenever this is non-null so a what-if request
      // never poisons the cached "today" curve for the next default
      // request. See docs/reference/frontend-ui.md "Payoff chart what-if DTE slider".
      as_of_days:  opts.as_of_days  ?? null,
  };
}

/** GET /api/options/spot — lightweight underlying spot for the chain
 *  picker's ATM highlight + auto-scroll. Returns spot, source tag,
 *  and yesterday's close. Falls through to a 502 when the broker is
 *  unreachable; callers swallow and skip the highlight. */
export async function fetchOptionsSpot(underlying, expiry = null) {
  const u = encodeURIComponent(String(underlying || '').toUpperCase());
  const e = expiry ? `&expiry=${encodeURIComponent(expiry)}` : '';
  return _get(`/options/spot?underlying=${u}${e}`, { auth: true });
}

/** GET /api/options/chain-quotes — per-strike CE + PE bid/ask for the
 *  chain picker's grid. One round-trip drives every quote cell on the
 *  page. Returns `{underlying, expiry, rows: [{k: string,
 *  ce_bid: number, ce_ask: number, pe_bid: number, pe_ask: number,
 *  ce_depth_available: boolean, pe_depth_available: boolean}]}`.
 *  `depth_available: false` means the broker returned no real market
 *  depth for that side; bid/ask reflects the last traded price instead.
 *  Empty rows when the broker is unreachable so callers render the
 *  grid without quotes rather than failing. */
export async function fetchChainQuotes(underlying, expiry) {
  const u = encodeURIComponent(String(underlying || '').toUpperCase());
  const e = encodeURIComponent(String(expiry || ''));
  return _get(`/options/chain-quotes?underlying=${u}&expiry=${e}`,
              { auth: true });
}

/** GET /api/options/chain-quotes?prices=1 — same as fetchChainQuotes but
 *  includes the broker quote call (bid/ask populated). Used for the second
 *  phase of the two-phase chain load: instruments arrive first (fast), then
 *  prices overlay once the broker call returns (10–30 s).
 *  Pass an AbortSignal via `signal` to cancel when the expiry changes.
 *  @param {string} underlying
 *  @param {string} expiry
 *  @param {{ signal?: AbortSignal }} [opts]
 */
export async function fetchChainQuotesPrices(underlying, expiry, opts = {}) {
  const u = encodeURIComponent(String(underlying || '').toUpperCase());
  const e = encodeURIComponent(String(expiry || ''));
  return _get(`/options/chain-quotes?underlying=${u}&expiry=${e}&prices=1`,
              { auth: true, signal: opts.signal });
}

/** GET /api/options/chain-quotes (no expiry) — returns the list of
 *  available expiries for the given underlying without any strike rows.
 *  Used by OptionChainTab to populate the expiry dropdown without
 *  blocking on the 156K-row instruments cache.
 *  Returns `{underlying, expiry: "", expiries: string[], rows: []}`. */
/**
 * @param {string} underlying
 * @param {AbortSignal} [signal]
 */
export async function fetchChainExpiries(underlying, signal = undefined) {
  const params = new URLSearchParams({ underlying });
  return _get(`/options/chain-quotes?${params}`, { auth: true, signal });
}

/** GET /api/options/historical — Kite OHLCV candles for any symbol.
 *  Backs the SymbolChartModal so the operator can chart any symbol
 *  from any list. Returns `{symbol, instrument_token, interval,
 *  bars: [{ts, open, high, low, close, volume}]}`. Empty bars[] on
 *  cache miss / broker unreachable; never 5xx. */
/**
 * @param {string} symbol
 * @param {{days?: number, interval?: string, exchange?: string, fresh?: boolean}} [opts]
 */
export async function fetchOptionsHistorical(symbol,
                                              { days = 30,
                                                interval = 'day',
                                                exchange = undefined,
                                                fresh = false } = {}) {
  const p = new URLSearchParams({
    symbol:   String(symbol),
    days:     String(days),
    interval: String(interval),
  });
  if (exchange) p.set('exchange', String(exchange));
  if (fresh)    p.set('fresh', '1');
  return _get(`/options/historical?${p}`, { auth: true });
}

// ── Replay / Backtest ─────────────────────────────────────────────────
export const fetchReplayStatus  = () => _get('/replay/status', { auth: true });
export const startReplay        = (payload) => _post('/replay/start', payload, { auth: true });
export const stopReplay         = () => _post('/replay/stop', {}, { auth: true });
export const fetchReplayResults = () => _get('/replay/results', { auth: true });
export const fetchReplayOrders  = (n = 50) => _get(`/replay/orders/recent?limit=${n}`, { auth: true });
export const clearReplayData    = () => _post('/replay/clear', {}, { auth: true });

// ── Live ──────────────────────────────────────────────────────────────
// Returns: { branch, enabled, paper_trading_mode, effective_mode, shadow_mode }
// paper_trading_mode: true = PAPER (safe default), false = LIVE (real orders).
// effective_mode: 'dev_paper' | 'paper' | 'shadow' | 'live' | 'mixed'
export const fetchLiveStatus    = () => _get('/live/status', { auth: true });

// ── Admin logs ────────────────────────────────────────────────────────
/** GET /api/admin/logs?n=… — tail the API log file. */
export const fetchAdminLogs = (n = 100) =>
  _get(`/admin/logs?n=${n}&_t=${Date.now()}`, { auth: true });

/** GET /api/admin/logs/conn?n=… — tail conn_service's log file
 * (KiteTicker, watchdog, broker rebuild events).
 *
 * Appends a per-call cache-buster (_t=Date.now()) so browser caches
 * NEVER hold a stale response. Operator: "conn log is not updated".
 * Same pattern is now applied to fetchAdminLogs for parity. */
export const fetchAdminConnLogs = (n = 100) =>
  _get(`/admin/logs/conn?n=${n}&_t=${Date.now()}`, { auth: true });

// ── Contact (public) ──────────────────────────────────────────────────
/** POST /api/contact/ — public contact form submission. */
export const submitContact = (payload) => _post('/contact/', payload);

// ── Admin: Alerts history ─────────────────────────────────────────────
/**
 * GET /api/admin/alerts/history — paginated agent-event history.
 * Params: { limit, agent_slug, since_minutes, event_type, sim_mode }
 * Returns { events: AgentEvent[] } or AgentEvent[] directly.
 */
export async function fetchAlertsHistory(params = {}) {
  const p = new URLSearchParams();
  if (params.limit)         p.set('limit',        String(params.limit));
  if (params.agent_slug)    p.set('agent_slug',   String(params.agent_slug));
  // since_minutes=0 must pass through (means "no time filter") — only
  // skip when the caller didn't supply the param at all.
  if (params.since_minutes != null) p.set('since_minutes', String(params.since_minutes));
  if (params.event_type)    p.set('event_type',   String(params.event_type));
  if (params.sim_mode != null) p.set('sim_mode',  String(params.sim_mode));
  // `mode` (live/paper/shadow/sim/replay/halt/all) supersedes the legacy
  // boolean `sim_mode` for callers that pass it — the backend keeps
  // `sim_mode` as a back-compat alias for callers that don't. Additive:
  // both params may be set, never one replacing the other at this layer.
  if (params.mode != null)  p.set('mode',         String(params.mode));
  return _get(`/admin/alerts/history?${p}`, { auth: true });
}

// ── Admin: System health ──────────────────────────────────────────────
/**
 * GET /api/admin/health — system diagnostics snapshot.
 * Returns { branch, git_hash, git_subject, uptime, brokers,
 *           db, cache, sim, paper }.
 */
export const fetchSystemHealth = () => _get('/admin/health', { auth: true });

// Market cycle card (issue 137). A timeout throws, so it never reads as "no runs".
export const fetchMarketCycle = () =>
  _get('/admin/market-cycle?days=2', { auth: true, throwOnTimeout: true });
export const reconcileMarketCycle = () =>
  _post('/admin/market-cycle/reconcile', null, { auth: true, throwOnTimeout: true });

// Persistence refresh-cycle mode (slice Z). Three states:
//   off  — normal cache → DB → broker hierarchy
//   soft — non-ticker stores bypass cache+DB; broker fetch + write-back
//   hard — soft + ticker recycle on transition (in-memory _tick_map rebuild)
export const fetchPersistenceMode = () =>
  _get('/admin/persistence/mode', { auth: true });
export const setPersistenceMode = (mode) =>
  _post(`/admin/persistence/mode/${mode}`, undefined, { auth: true });
export const invalidatePersistence = (store, opts = {}) => {
  const qs = new URLSearchParams({ store });
  if (opts.symbol)   qs.set('symbol',   opts.symbol);
  if (opts.exchange) qs.set('exchange', opts.exchange);
  return _post(`/admin/persistence/invalidate?${qs}`, undefined, { auth: true });
};

// ── Execution mode (admin) ────────────────────────────────────────────
/** GET /api/admin/execution/mode — returns { mode, branch, allowed_modes }. */
export const fetchExecutionMode = () => _get('/admin/execution/mode', { auth: true });

/** POST /api/admin/execution/mode — body { mode, force }. Returns 200,
 *  403, or 409 (Sprint 15 — another operator's paper/shadow/sim/replay
 *  session already owns the system-wide non-live slot; see
 *  `ExecutionModeRequest.force` in execution.py). `force` is admin-only;
 *  sent on every call (false = normal behaviour, identical to omitting
 *  the field) so there is exactly one place that builds this payload —
 *  same convention as `startSim()`/`startReplay()`'s own `force` wiring. */
export const setExecutionMode = (mode, opts = {}) =>
  _post('/admin/execution/mode', { mode, force: !!opts.force }, { auth: true });

/** GET /api/admin/execution/sessions?limit=N — Sprint 22a: history list
 *  of every past AND current paper/shadow/sim/replay session (who ran
 *  it, when, duration, order/event counts). Newest-first, paginated.
 *  Returns `{ sessions: [...] }`.
 *
 *  PATH GUESS — the backend half of this sprint is being built in
 *  parallel and may land this endpoint at a slightly different final
 *  path (e.g. under `/simulator/` instead of `/admin/execution/`). If
 *  so, this is the ONE line to change to reconcile; the response SHAPE
 *  (`{ sessions: [{ id, mode, owner, started_at, ended_at, end_reason,
 *  order_count, event_count }] }`) is fixed per the agreed contract and
 *  does not need to change. */
export const fetchModeSessions = (opts = {}) =>
  _get(`/admin/execution/sessions?limit=${opts.limit ?? 50}`, { auth: true });

/** POST /api/admin/execution/sessions/{id}/replay — Sprint 22b: re-run a
 *  past sim/replay session from its own stored `start_params`, under
 *  the CURRENT caller's identity. Body `{ force }` — admin-only
 *  takeover of another operator's currently-active session, same
 *  one-shot-override convention as `setExecutionMode()`/`startSim()`/
 *  `startReplay()`. Returns the driver's own start() response on
 *  success; throws (with `.status`/`.detail`/`.fullMessage`) on
 *  404/400/409 — see `ExecutionController.replay_session()` in
 *  execution.py for the exact mapping. */
export const replayModeSession = (sessionId, opts = {}) =>
  _post(`/admin/execution/sessions/${sessionId}/replay`, { force: !!opts.force }, { auth: true });

// ── Order events (open orders for chase chip) ─────────────────────────
/** GET /api/orders/events/recent?limit=N&status=open — recent order events. */
export const fetchOrderEvents = (limit = 50, status = null) => {
  const p = new URLSearchParams({ limit: String(limit) });
  if (status) p.set('status', status);
  return _get(`/orders/events/recent?${p}`, { auth: true });
};

/** GET /api/orders/{order_id}/events — full oldest-first event timeline
 *  for ONE order (not the aggregate open-chase feed above). Powers
 *  OrderBook's per-order timeline drawer. */
export const fetchOrderEventsById = (orderId) => _get(`/orders/${orderId}/events`, { auth: true });


// ── Unified log feed ──────────────────────────────────────────────────
/**
 * GET /api/logs/unified — merged order-event + agent-event stream.
 * filter: {
 *   kinds?:    string[],
 *   accounts?: string[],
 *   since?:    string,
 *   simMode?:  true | false | null   — true = sim-only, false = real-only,
 *                                       null/undefined = both (default)
 * }
 */
export const fetchUnifiedLog = (filter = {}, limit = 50) => {
  const p = new URLSearchParams({ limit: String(limit) });
  if (filter.kinds?.length)    p.set('kinds',    filter.kinds.join(','));
  if (filter.accounts?.length) p.set('accounts', filter.accounts.join(','));
  if (filter.since)            p.set('since',    filter.since);
  if (filter.simMode === true)  p.set('sim_mode', 'true');
  if (filter.simMode === false) p.set('sim_mode', 'false');
  return _get(`/logs/unified?${p}`, { auth: true });
};

// ── Admin: P&L benchmarks ────────────────────────────────────────────
/**
 * GET /api/admin/pnl/benchmarks
 * Params: { from_date, to_date, symbols }
 * symbols is a comma-separated list, e.g. "NIFTY 50,SENSEX"
 * Returns PnlBenchmarkResponse: { from_date, to_date, series: [...] }
 */
export function fetchPnlBenchmarks(params = {}) {
  const p = new URLSearchParams();
  if (params.from_date) p.set('from_date', String(params.from_date));
  if (params.to_date)   p.set('to_date',   String(params.to_date));
  if (params.symbols)   p.set('symbols',   String(params.symbols));
  return _get(`/admin/pnl/benchmarks?${p}`, { auth: true });
}

// ── Admin: Per-agent P&L attribution ─────────────────────────────────
/**
 * GET /api/admin/pnl/by-agent — P&L attribution grouped by agent.
 * Params: { period: 'today'|'week'|'month'|'all', mode: 'all'|'live'|'paper' }
 * Returns { agents: [{ agent_slug, agent_name, orders, filled,
 *                      gross_pnl, win_pct, avg_slippage }] }
 */
export async function fetchAgentPnL(params = {}) {
  const p = new URLSearchParams();
  if (params.period) p.set('period', String(params.period));
  if (params.mode)   p.set('mode',   String(params.mode));
  return _get(`/admin/pnl/by-agent?${p}`, { auth: true });
}

// ── Research threads (MCP page) ──────────────────────────────────────
/** GET /api/research/threads — list summaries. */
export const fetchResearchThreads = (symbol = null, limit = 100) => {
  const p = new URLSearchParams();
  if (symbol) p.set('symbol', String(symbol).toUpperCase());
  if (limit)  p.set('limit', String(limit));
  return _get(`/research/threads?${p}`, { auth: true });
};
/** GET /api/research/threads/{id} — full transcript + thesis. */
export const fetchResearchThread = (id) =>
  _get(`/research/threads/${id}`, { auth: true });
/** DELETE /api/research/threads/{id} — remove. */
export const deleteResearchThread = (id) =>
  _del(`/research/threads/${id}`, { auth: true });
/** GET /api/research/drafts — threads with linked inactive agents (joined view). */
export const fetchResearchDrafts = (limit = 200) =>
  _get(`/research/drafts?limit=${limit}`, { auth: true });
/** POST /api/mcp/confirm-token — mint a 60s single-use token for one specific order. */
export const mintConfirmToken = (payload) =>
  _post('/mcp/confirm-token', payload, { auth: true });

/** POST /api/research/chat — one-shot Claude reply to a Lab request box message.
 *  Body `{message}`; response `{reply, duration_ms}`. Caller-supplied signal
 *  with a 120 s client ceiling: the helper's default 15 s timeout would
 *  swallow the call as null, and a Claude round-trip routinely exceeds it. */
export const postResearchChat = (message) => {
  const ac = new AbortController();
  const timer = setTimeout(() => ac.abort(), 120_000);
  return _post('/research/chat', { message }, { auth: true, signal: ac.signal })
    .finally(() => clearTimeout(timer));
};

/** POST /api/mcp/draft-token — Wave 3 of the DSL token-unification plan.
 *  Confirmed against the landed route (`McpController.draft_token`,
 *  backend/api/routes/lab.py, gated on `manage_grammar_tokens`) and
 *  `agent_ai.draft_token_from_prompt`/`TokenDraft`. Drafts a candidate
 *  grammar-token bundle (resolver source + test source + params_schema +
 *  description) from a natural-language prompt. READ-ONLY: the response
 *  is a reviewable draft only — this endpoint never writes a file, never
 *  imports/execs the drafted source, and never calls the Wave 2
 *  registration endpoint (POST /api/admin/grammar/tokens). Body
 *  `{prompt}` (the route also accepts optional grammar_kind/token_kind/
 *  token identity-override hints, not sent by this page); response
 *  `{draft: {grammar_kind, token_kind, token, description, params_schema,
 *  resolver_source, resolver_function_name, resolver_module_path,
 *  resolver_file_path, test_source, test_file_path} | null,
 *  errors: string[], warnings: string[], why_summary: string}` — draft
 *  is null only on an early hard failure (see errors). Always HTTP 200;
 *  errors carries the failure signal. Same 120s AbortController pattern
 *  as postResearchChat — this is an LLM round-trip and the default 15s
 *  _post timeout would swallow it as null. */
export const draftTokenFromPrompt = (prompt) => {
  const ac = new AbortController();
  const timer = setTimeout(() => ac.abort(), 120_000);
  return _post('/mcp/draft-token', { prompt }, { auth: true, signal: ac.signal })
    .finally(() => clearTimeout(timer));
};

/** GET /api/mcp/audit — forensic trail of MCP-initiated mutations. */
export const fetchResearchAudit = (filters = {}) => {
  const p = new URLSearchParams();
  if (filters.tool)       p.set('tool',       String(filters.tool));
  if (filters.status)     p.set('status',     String(filters.status));
  if (filters.since)      p.set('since',      String(filters.since));
  if (filters.request_id) p.set('request_id', String(filters.request_id));
  if (filters.limit)      p.set('limit',      String(filters.limit));
  return _get(`/mcp/audit?${p}`, { auth: true });
};

/** GET /api/orders/held — held automated orders and template exits awaiting release. */
export const fetchHeldOrders = () => _get('/orders/held/', { auth: true });

/** POST /api/orders/held/{id}/release — release one held order or its template exits. */
export const releaseHeldOrder = (orderId) =>
  confirmedSend((flags) => _post(
    `/orders/held/${Number(orderId)}/release${flags.confirm_repeat ? '?confirm_repeat=true' : ''}`,
    {}, { auth: true }));

/** POST /api/orders/held/{id}/cancel — cancel one held order outright (DB state change only). */
export const cancelHeldOrder = (orderId) =>
  _post(`/orders/held/${Number(orderId)}/cancel`, {}, { auth: true });

/** GET /api/expiry/close-plan — backend close plan (issue 126). With `underlying`
 *  it is the preview of that selection as if its expiry were today (issue 146). */
export const fetchExpiryClosePlan = (exchange = 'ALL', selection = {}) =>
  _get(`/expiry/close-plan?${new URLSearchParams(
    Object.entries({ exchange, ...selection }).filter(([, v]) => v))}`, { auth: true });
