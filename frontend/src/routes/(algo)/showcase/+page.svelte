<script>
  import { goto, invalidateAll } from '$app/navigation';
  import { onMount } from 'svelte';
  import AlgoTimestamp from '$lib/AlgoTimestamp.svelte';
  import RefreshButton from '$lib/RefreshButton.svelte';
  import PageHeaderActions from '$lib/PageHeaderActions.svelte';
  import TourModal from '$lib/TourModal.svelte';
  import { WHATS_NEW } from '$lib/data/whatsNew.js';
  import { SAFETY_RULES } from '$lib/data/safetyRules.js';
  import platformFacts from '$lib/generated/platformFacts.json';
  import { AUTHOR_NAME, AUTHOR_ROLES, credentialsFullText } from '$lib/data/authorProfile.js';

  // Tour open-state. Triggered by the "Take the tour" CTA in the hero right column.
  // TourModal handles its own teardown (escape, overlay click, finish).
  let _tourOpen = $state(false);

  // Refresh on a narrative tour page just re-runs load functions so the
  // hero + section cards re-flow with fresh layout. No data is
  // fetched, so this is effectively a UI reset.
  let _refreshing = $state(false);
  async function _refresh() {
    _refreshing = true;
    await invalidateAll();
    _refreshing = false;
  }

  // FOUC gate. The page lives under (algo)/ which is ssr=false +
  // prerender=false; on a first-paint navigation the HTML shell + JS
  // bundle race the scoped CSS chunk, so visitors momentarily saw the
  // raw text (default browser styling) before the cards snapped into
  // their decorated form. onMount only fires once both the component
  // JS and its scoped CSS have arrived, so the gate releases at the
  // first frame where decoration is guaranteed.
  let _mounted = $state(false);
  // The jump-list sticks just under the fixed header stack (navbar + strip +
  // page-header), whose height varies by viewport; measure it instead of
  // hard-coding rem guesses.
  let _jumpTop = $state(113);
  function _measureHeader() {
    const h = document.querySelector('.page-header');
    if (h) _jumpTop = Math.ceil(h.getBoundingClientRect().bottom);
  }
  onMount(() => {
    _mounted = true;
    _measureHeader();
    // PositionStrip (layout chrome) shifts the page-header after first paint on
    // some loads; re-measure once the frame settles.
    requestAnimationFrame(_measureHeader);
    window.addEventListener('resize', _measureHeader);
    return () => window.removeEventListener('resize', _measureHeader);
  });

  // Counts come from the generated registry mirror (scripts/generate_platform_facts.py);
  // a pytest fails when the JSON is stale, so the page can never drift from the code.
  const mcp = platformFacts.mcpTools;
  const _creds = credentialsFullText();
  const { dayJob, platform } = AUTHOR_ROLES;
  const _credsHead = _creds.split(' · ').slice(0, 3).join(' · ');

  // Contact channels.
  const CONTACT = {
    github:    'https://github.com/RamanaAmbore/algo-trader',
    linkedin:  'https://www.linkedin.com/in/ambore/',
    email:     'mailto:ramana.ambore@gmail.com?subject=RamboQuant%20-%20Engineering%20Conversation',
    resume:    'https://ramanaambore.me/resume.pdf',
    portfolio: 'https://ramanaambore.me',
  };

  /** @type {Array<{
   *   title: string,
   *   tag: string,
   *   short: string,
   *   body: string,
   *   bullets: string[],
   *   link?: { href: string, label: string },
   *   color: string,
   * }>} */
  const sections = [
    {
      title: 'Execution ladder, mode pill and HALT',
      tag: 'Execution',
      short: 'Execution',
      color: 'var(--c-action)',
      body: 'Every agent and order passes through one execution mode, set from the navbar mode pill. Production runs LIVE or HALT only; the safe-testing modes (paper, shadow, sim, replay) are dev-only, so a test can never reach a real broker. The same engine and tick loop run in every mode.',
      bullets: [
        'LIVE — real broker orders. HALT — the production kill switch: nothing places or resumes a broker order while it is on',
        'Paper — real broker quotes, margin validated, no execution. Shadow — logs the exact broker payload without sending it',
        'Sim — fabricated price moves drive the same agent engine; Run-in-Simulator on any agent for a dry-fire',
        'Replay — historical candles through the paper engine for backtesting, with session history to replay a past session',
        'Owned sessions — a simulator or replay run belongs to one operator; a second start gets a clear refusal, not a silent takeover',
        'A privileged production login always lands in LIVE; the non-live banner shows whenever a page is not on live data',
      ],
      link: { href: '/admin/execution', label: 'Open Execution' },
    },
    {
      title: 'Market Pulse, NavStrip and closed-hours snapshots',
      tag: 'Live book',
      short: 'Live book',
      color: 'var(--c-long)',
      body: 'Market Pulse shows the whole book on two side-by-side grids: watchlists and movers on the left, positions and holdings on the right, with directional tints, a Day P&L mini-bar and a TOTAL row. The header NavStrip carries P&L, Margin, Cash and Holdings as compact slash-joined pills that stay consistent with every other page.',
      bullets: [
        'One shared symbol store arbitrates each price, day change and previous close, so the same number reads the same on Market Pulse, Dashboard, Derivatives and the order ticket',
        'Day P&L is measured against the prior session settlement price; sold holdings move to positions so nothing is counted twice',
        'Market P&L and Model P&L (a frozen-vol Greeks reprice) sit side by side; Expiry P&L is computed on the Derivatives TOTAL basis',
        'Outside market hours the broker is not called: every surface shows the last in-session snapshot with its own captured-at stamp, never blanks',
        'Currency selector (₹, $, £, €, AED) converts money columns only, and a country selector filters accounts and exchanges; both are display choices',
      ],
      link: { href: '/pulse', label: 'Open Market Pulse' },
    },
    {
      title: 'Dashboard, NAV and performance',
      tag: 'Reporting',
      short: 'Reporting',
      color: 'var(--c-sky)',
      body: 'The Dashboard pairs a P&L analysis chart with a tabbed NAV / Capital / Equity sidebar, a MarketPulse summary and the activity feed. The NAV breakdown uses the same formula as the backend firm NAV, on real broker cash, and option premium on its own never moves NAV; only mark-to-market does.',
      bullets: [
        'Day P&L breakup modal: click the P slot in the NavStrip for overnight, intraday and holdings parts',
        'Monthly statements are emailed to each partner automatically, once per partner and month, with an admin audit page; a revocable private link shows a partner their own NAV slice',
        'A public Performance page shows firm results to visitors, with the same store totals as the admin views',
        'Frozen snapshot data is always labelled with when it was actually captured',
      ],
      link: { href: '/dashboard', label: 'Open Dashboard' },
    },
    {
      title: 'Derivatives analytics and payoff chart',
      tag: 'Quant math',
      short: 'Derivatives',
      color: '#a5b4fc',
      body: 'Black-Scholes pricer, calibrated IV per leg and a multi-leg payoff chart (hand-rolled SVG) with shaded P&L zones, breakevens, POP integrated against the lognormal pdf, expected value and R:R. A what-if DTE slider shows the curve as time passes, and draft legs let you try a trade before it exists.',
      bullets: [
        'Greeks (Δ Γ Θ V ρ) per leg and position-summed; one underlying move re-prices every contract coherently',
        'Draft (hypothetical) positions and a Holdings toggle layer onto the payoff; the DTE slider never persists across underlyings or reloads',
        'Legs, Positions and Close views; Close splits ITM-on-expiry, netted pairs and OTM so action items stand apart from monitor-only legs',
        'MCX options resolve to their real underlying future, and commodity roots show the live contract month with an expiry-proximity chip',
        'Closed positions show the lots actually closed',
      ],
      link: { href: '/admin/derivatives', label: 'Open Derivatives' },
    },
    {
      title: 'Proxy hedges',
      tag: 'Quant math',
      short: 'Hedges',
      color: 'var(--algo-violet)',
      body: 'A held instrument can stand in as a hedge for a different underlying: GOLDBEES units surface as a gram-equivalent leg against GOLDM options, and a stock with a beta regression on file shows as a beta-scaled hedge against NIFTY, with its R² as confidence. The conversion is derived live from broker prices, with no stored factor.',
      bullets: [
        'Proxy pairs live in a database table edited from Settings; default pairs cover the gold, silver, Nifty and Bank Nifty ETFs',
        'Beta comes from a regression of daily returns, recomputed by a nightly background task when a row is more than 7 days old',
        'A stale-beta chip turns amber after 2 days and red after 7 days or a failed regression, with the error in its tooltip',
        'Implausible betas (|β| > 5) are rejected with a log line; GOLD, GOLDM and GOLDPETAL resolve as distinct roots',
      ],
      link: { href: '/admin/derivatives', label: 'See it on Derivatives' },
    },
    {
      title: 'Order ticket, baskets, chase, draft and hedge',
      tag: 'Trading',
      short: 'Orders',
      color: 'var(--algo-orange)',
      body: 'One unified order ticket serves single orders, multi-leg baskets and multi-account execution. F&O quantity is entered in lots and converted to contracts at the request boundary. A spread-aware chase loop works LIMIT orders to a fill, and every order is margin-checked before it reaches the broker.',
      bullets: [
        'Basket: legs across several accounts submit in parallel, one broker call per account, with a shared basket tag',
        'Target profit auto-attaches on fill (default +30%, tunable in Settings), sized to the filled quantity',
        'Chase aggressiveness Low / Med / High; a rejected order aborts the chase instead of looping, and a kill never reports success for an unconfirmed cancel',
        'Draft mode stages a position on the payoff chart without sending it; Hedge stages a protective leg that never blocks its parent',
        'The ticket header shows contract LTP, underlying spot, days to expiry, OI, volume, spread, and position P&L for a close',
        'Lot-multiple and per-order lot-cap guards, a held-orders review step for automated expiry closes, and per-order Reconcile against the broker book',
      ],
      link: { href: '/orders', label: 'Open Orders' },
    },
    {
      title: 'Chart workspace',
      tag: 'Charts',
      short: 'Charts',
      color: '#38bdf8',
      body: 'One chart for underlyings, futures, options and equities, shared by a modal (key k) and the /charts page. OHLCV bars, a live tick overlay, underlying spot and option Greeks, all hand-rolled SVG with no chart library.',
      bullets: [
        'Overlays: SMA 20/50, EMA 20/50, VWAP and Bollinger Bands; sub-panels for RSI 14 and MACD 12/26/9',
        'Buy / sell signal markers can be toggled; overlay and signal choices persist across symbols and reloads',
        'One chart store means the modal and the page always agree on symbol, range and indicators',
      ],
      link: { href: '/charts', label: 'Open Charts' },
    },
    {
      title: 'Declarative agents, event agents and alert routing',
      tag: 'Risk engine',
      short: 'Agents',
      color: 'var(--c-sky)',
      body: 'One small DSL (WHEN / DO, a preamble and a shared statement vocabulary of order, alert, log, debug and help) compiles to a metric / scope / operator / value tree stored in the database. Build a rule with the form or type it in the Console; both compile to the identical rule. A new condition type is a database row plus a resolver, not an engine change.',
      bullets: [
        'Built-in agents cover loss guardrails, expiry-day risk and auto-close per exchange, and market-schedule notices',
        'Event agents turn tagged log records into alerts; every alert leads with its origin, mode and trailing agent tags',
        'A routing tree picks delivery channels (Telegram, ntfy push, email, in-app, WebSocket, log) by rule, then by tier, then a catch-all',
        'Cooldowns, suppression gates and market-hours awareness prevent alert storms; a side-effecting preamble fires once per activation, not every poll',
        'Automated expiry closes are staged as held orders for review unless auto-release is turned on',
      ],
      link: { href: '/automation', label: 'Browse agents' },
    },
    {
      title: 'Unified activity log and in-app alerting',
      tag: 'Operator UX',
      short: 'Activity',
      color: 'var(--algo-ai)',
      body: 'One log surface backs the navbar Log modal, the Activity card, the Dashboard feed and the /activity page, all sharing the same tab and filter state, so the tab you were on is the tab you return to. Bell dropdowns and toasts add tier-aware audio for critical events.',
      bullets: [
        'Tabs for Orders, Agents, Terminal, Ticks, System, Conn and News, in a two-column layout on wide screens',
        'Deep links, such as the broker-health badge opening the Conn tab',
        'Web Audio chirps generated in the browser: no audio file ships; a mute toggle persists per browser',
        'Keyboard-first: Bloomberg-style g + letter navigation, t order ticket, h log, k chart, / symbol search, ? for the cheatsheet',
        'Every card uses one button group: search, expand, fullscreen, default size, download',
      ],
      link: { href: '/activity', label: 'Open Activity' },
    },
    {
      title: 'Chat-driven research and agent building (MCP)',
      tag: 'GenAI',
      short: 'MCP',
      color: '#5eead4',
      body: 'Ask Claude Code, in plain English, to research a symbol, read history or draft an agent, and the platform turns the conversation into a draft rule you review before saving. It runs in your own Claude Code subscription.',
      bullets: [
        `${mcp.total} MCP tools: ${mcp.read} read, ${mcp.persist} persist (agent drafts always land inactive and in paper mode) and ${mcp.gated} gated writes`,
        'Every gated write (orders and agent state changes) needs an explicit per-call confirm token minted by the operator; nothing executes from a suggestion alone',
        'History tools read the audited orders, trades, funds, realized P&L, tradebook and ledger tables',
        'Draft agents compile through the same grammar as the form and the Console, so there is no second code path to drift',
      ],
      link: { href: '/admin/mcp', label: 'Open MCP' },
    },
    {
      title: 'Multi-broker layer and two-process isolation',
      tag: 'Infra',
      short: 'Brokers',
      color: 'var(--algo-green-text-bright)',
      body: 'One Broker interface hides Zerodha Kite, Dhan and Groww. Broker sessions live in a separate connection service reached over a Unix socket, so the API restarts on every deploy without re-authenticating any broker; ticks cross processes through shared memory.',
      bullets: [
        'Per-account failures degrade only that account, and a blocked login shows red with its cause instead of looking healthy',
        'Price-broker failover: an empty quote from one broker falls through to the next',
        'Login failures carry a cross-call cooldown so a bad credential is never hammered',
        'Closed-window calls are skipped by a clock-and-calendar gate, with exchange-aware holidays and special sessions',
        'Credentials are encrypted at rest; account identifiers are masked in logs, alerts and this page',
      ],
      link: { href: '/admin/brokers', label: 'Brokers (admin)' },
    },
    {
      title: 'History, statements and broker back-fill',
      tag: 'Records',
      short: 'History',
      color: 'var(--algo-amber)',
      body: 'The History page browses audited orders, trades, funds, realized P&L, tradebook and ledger across accounts. Scheduled jobs back-fill realized P&L, tradebook and ledger from the Kite Console and Dhan so lifetime and expiry figures rest on broker records.',
      bullets: [
        'Read-only routes: nothing on this page writes',
        'Console back-fill retries same-day on failure and reports a clear reason, and never changes the trading login state',
        'Entry baselines are captured for live F&O fills to power model P&L',
        'An admin audit log records who changed what',
      ],
      link: { href: '/admin/history', label: 'Open History' },
    },
    {
      title: 'Market Update and Outlook',
      tag: 'GenAI',
      short: 'Market',
      color: '#f472b6',
      body: 'A daily Market Update and a Market Outlook are written with Gemini from accumulated news headlines. If Gemini is unavailable both retry once on a backup Gemini model. The Market Update then tries an optional backup provider and finally publishes a plain deterministic digest, so it is never blank; the Outlook, which depends on portfolio impact, shows a temporarily-unavailable notice with the days since its last update instead.',
      bullets: [
        'The backup provider handles the Market Update only and never sees portfolio or account text',
        'The Market Update API reports status, age in days and which generator (AI or digest) produced the text',
        'A give-up raises one actionable alert per day, and a quota failure costs at most one Gemini call a day',
      ],
      link: { href: '/market', label: 'Open Market' },
    },
    {
      title: 'Production deployment',
      tag: 'Ops',
      short: 'Deploy',
      color: '#c4b5fd',
      body: 'GitHub push, webhook, branch-routed deploy, service restart. Two environments on one server (production on main, dev on other branches) with separate databases, logs and broker accounts. Changes land on a workshop branch, then dev, then main.',
      bullets: [
        'PostgreSQL 17 with async SQLAlchemy 2.x',
        'Litestar API with msgspec; SvelteKit 5 with ag-Grid and hand-rolled SVG charts (no chart library)',
        'Gated by pytest, Vitest, svelte-check and a Playwright smoke suite before any push',
        'Ntfy push and Telegram alerts, with ntfy sent over IPv4 so delivery is reliable',
      ],
      link: { href: '/dashboard', label: 'Open Dashboard' },
    },
  ];

  // Section jump-list (narrow screens). `scrollIntoView` + scroll-margin-top on
  // the targets clears the fixed page-header and the sticky list itself.
  const jumpItems = [
    ...sections.map((s, i) => ({ id: `sec-${i + 1}`, label: s.short })),
    { id: 'sec-safe', label: 'Safety' },
  ];
  /** @param {string} id */
  function jumpTo(id) {
    _measureHeader();
    document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  /** Test-file basename for the evidence line of a safety rule. */
  const _base = (/** @type {string} */ p) => p.split('/').pop();

  // 'processes' and 'architect' have no registry to derive from, so they stay literal.
  const facts = [
    { val: String(platformFacts.brokerAdapters.count),   lbl: 'broker adapters' },
    { val: String(platformFacts.executionModes.count),   lbl: 'execution modes + HALT' },
    { val: String(mcp.total),                            lbl: 'MCP tools' },
    { val: '2',                                          lbl: 'processes: API + broker service' },
    { val: String(platformFacts.chartLibraries.count),   lbl: 'chart libraries (hand-rolled SVG)' },
    { val: '1',                                          lbl: 'architect, AI-augmented' },
  ];
</script>

<svelte:head>
  <title>{AUTHOR_NAME} · RamboQuant | About</title>
  <meta name="description" content="{AUTHOR_NAME} — {dayJob.title} at {dayJob.org}, {platform.title} at RamboQuant. {_credsHead}." />
</svelte:head>

<div class="show" class:show-ready={_mounted} style="--show-jump-top: {_jumpTop}px">
  <!-- Canonical page-header — Refresh + Order + Chart + Log icons -->
  <div class="page-header">
    <span class="algo-title-group">
      <h1 class="page-title-chip">About</h1>
    </span>
    <AlgoTimestamp />
    <span class="ml-auto"></span>
    <span class="page-header-actions">
      <RefreshButton onClick={_refresh} loading={_refreshing} label="about" />
      <PageHeaderActions />
    </span>
  </div>

  <!-- Zone 1 — Two-column hero -->
  <header class="show-hero">
    <div class="show-hero-grid">

      <!-- Left column — product pitch leads; personal attribution muted at bottom -->
      <div class="show-hero-left">
        <!-- Product pitch — leads the card -->
        <p class="show-tag">A production quant trading terminal that runs a real strategy: hold high-conviction stocks long, then use them (and cash) as margin for a toolkit of derivative strategies — covered calls, cash-secured puts, vertical / calendar spreads, collars, wheels, futures, hedges — letting the algo pick the right tool for the market and handle execution + risk. Designed and built end-to-end by its platform architect, AI-augmented with Claude Code, for RamboQuant LLP — you're looking at the live system, accounts masked.</p>

        <!-- Attribution — visually muted "built by" block -->
        <div class="show-attribution">
          <span class="show-attr-name">{AUTHOR_NAME}</span>
          <span class="show-attr-sep">·</span>
          <span class="show-attr-creds">{_creds}</span>
          <div class="show-attr-roles">
            <span>{dayJob.title} · {dayJob.org} ({dayJob.years} yrs)</span>
            <span class="show-attr-sep">·</span>
            <span>{platform.title} · {platform.org} (the brain behind the site)</span>
          </div>

          <!-- Contact buttons — compact, muted, icon+label -->
          <div class="show-contact-row">
            <a class="show-contact-btn" href={CONTACT.email}>
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                   stroke-width="2" aria-hidden="true">
                <path d="M4 4h16v16H4z"/><path d="m4 4 8 8 8-8"/>
              </svg>
              Email
            </a>
            <a class="show-contact-btn" href={CONTACT.github} target="_blank" rel="noopener">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                <path d="M12 .5C5.65.5.5 5.65.5 12c0 5.08 3.29 9.39 7.86 10.91.58.1.79-.25.79-.55v-1.94c-3.2.7-3.87-1.54-3.87-1.54-.52-1.33-1.27-1.69-1.27-1.69-1.04-.71.08-.7.08-.7 1.15.08 1.76 1.18 1.76 1.18 1.02 1.75 2.69 1.24 3.34.95.1-.74.4-1.24.72-1.53-2.55-.29-5.24-1.28-5.24-5.7 0-1.26.45-2.29 1.18-3.1-.12-.29-.51-1.46.11-3.04 0 0 .97-.31 3.17 1.18.92-.26 1.9-.39 2.88-.39.98 0 1.96.13 2.88.39 2.2-1.49 3.17-1.18 3.17-1.18.63 1.58.23 2.75.12 3.04.73.81 1.18 1.84 1.18 3.1 0 4.43-2.69 5.4-5.25 5.69.41.36.78 1.05.78 2.12v3.14c0 .3.21.66.8.55 4.56-1.53 7.85-5.83 7.85-10.91C23.5 5.65 18.35.5 12 .5Z"/>
              </svg>
              GitHub
            </a>
            <a class="show-contact-btn" href={CONTACT.linkedin} target="_blank" rel="noopener">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                <path d="M19 0H5C2.24 0 0 2.24 0 5v14c0 2.76 2.24 5 5 5h14c2.76 0 5-2.24 5-5V5c0-2.76-2.24-5-5-5ZM8 19H5V8h3v11ZM6.5 6.73c-.97 0-1.75-.79-1.75-1.76 0-.97.78-1.75 1.75-1.75s1.75.79 1.75 1.75-.78 1.76-1.75 1.76ZM20 19h-3v-5.6c0-3.37-4-3.11-4 0V19h-3V8h3v1.77c1.4-2.58 7-2.77 7 2.46V19Z"/>
              </svg>
              LinkedIn
            </a>
            <a class="show-contact-btn" href={CONTACT.portfolio} target="_blank" rel="noopener">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                   stroke-width="2" aria-hidden="true">
                <circle cx="12" cy="12" r="10"/>
                <path d="M2 12h20"/>
                <path d="M12 2a15 15 0 0 1 0 20"/>
                <path d="M12 2a15 15 0 0 0 0 20"/>
              </svg>
              Portfolio
            </a>
            <a class="show-contact-btn" href={CONTACT.resume} target="_blank" rel="noopener">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                   stroke-width="2" aria-hidden="true">
                <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
                <path d="M14 2v6h6"/>
              </svg>
              Resume ↓
            </a>
          </div>
        </div>
      </div>

      <!-- Right column — facts grid + tour CTA -->
      <div class="show-hero-right">
        <div class="show-facts">
          {#each facts as f}
            <div class="show-fact">
              <div class="show-fact-val">{f.val}</div>
              <div class="show-fact-lbl">{f.lbl}</div>
            </div>
          {/each}
        </div>

        <div class="show-cta-row">
          <button type="button" class="show-cta-tour" onclick={() => _tourOpen = true}>
            ▶  Take the 60-second tour
          </button>
          <span class="show-cta-hint">←/→ Space Esc</span>
        </div>
      </div>

    </div>
  </header>

  <!-- What's new — dated, each entry tied to a commit (data/whatsNew.js). -->
  <section class="show-new" aria-labelledby="show-new-h">
    <h2 id="show-new-h" class="show-new-title">What's new</h2>
    <ul class="show-new-list">
      {#each WHATS_NEW as n}
        <li class="show-new-item">
          <span class="show-new-date">{n.date}</span>
          <span class="show-new-head">{n.title}</span>
          <span class="show-new-body">{n.body}</span>
          <span class="show-new-ref">commit {n.ref}</span>
        </li>
      {/each}
    </ul>
  </section>

  <!-- Section jump-list — sticky chip row, narrow screens only. -->
  <nav class="show-jump" aria-label="Jump to a section">
    {#each jumpItems as j}
      <button type="button" class="show-jump-chip" onclick={() => jumpTo(j.id)}>{j.label}</button>
    {/each}
  </nav>

  <!-- Zone 2 — Section cards. Each one teaches a concept and links to the live
       surface where the viewer can poke at it. -->
  <section class="show-grid">
    {#each sections as s, i}
      <article class="show-card" id={`sec-${i + 1}`} style="--accent: {s.color}">
        <div class="show-card-head">
          <span class="show-card-tag" style="--accent: {s.color}">{s.tag}</span>
          <span class="show-card-num">{String(i + 1).padStart(2, '0')}</span>
        </div>
        <h2 class="show-card-title">{s.title}</h2>
        <p class="show-card-body">{s.body}</p>
        <ul class="show-card-bullets">
          {#each s.bullets as b}
            <li>{b}</li>
          {/each}
        </ul>
        {#if s.link}
          <!-- Use <a href> instead of <button onclick=goto> so screen
               readers, right-click "open in new tab", and crawlers
               all work. -->
          <a class="show-card-link" href={s.link.href}
             aria-label={`Open ${s.link.label}`}>
            {s.link.label} →
          </a>
        {/if}
      </article>
    {/each}

    <!-- Built to be safe — every rule names the test (or source file) that enforces it. -->
    <article class="show-card show-safe" id="sec-safe" style="--accent: var(--c-long)">
      <div class="show-card-head">
        <span class="show-card-tag">Safety</span>
        <span class="show-card-num">{String(sections.length + 1).padStart(2, '0')}</span>
      </div>
      <h2 class="show-card-title">Built to be safe</h2>
      <p class="show-card-body">Each rule below is enforced by a named test or a documented invariant in the code, not just a promise.</p>
      <ul class="show-card-bullets">
        {#each SAFETY_RULES as r}
          <li>
            <strong class="show-safe-title">{r.title}.</strong> {r.rule}
            <span class="show-safe-evidence">{r.pointers.some((p) => p.kind === 'test') ? 'tests' : 'code'}: {r.pointers.map((p) => _base(p.path)).join(', ')}</span>
          </li>
        {/each}
      </ul>
    </article>
  </section>

  <!-- Zone 3 — Simplified footer -->
  <footer class="show-footer">
    <p class="show-footer-line">
      Merrimack, NH · ramana.ambore@gmail.com · ramanaambore.me
    </p>
  </footer>
</div>

{#if _tourOpen}
  <TourModal onClose={() => _tourOpen = false} />
{/if}

<style>
  .show {
    max-width: 1180px;
    margin: 0 auto;
    /* flex-column parent (.algo-content): without these the page grows to the
       widest scroller inside it (jump-list, What's new row) instead of clipping. */
    width: 100%;
    min-width: 0;
    padding: 0.25rem 0.5rem 2rem;
    color: var(--algo-slate);
    /* FOUC gate — hidden until onMount sets .show-ready. */
    opacity: 0;
    transition: opacity 0.18s ease-out;
  }
  .show.show-ready {
    opacity: 1;
  }

  /* ── Hero ─────────────────────────────────────────────────────────── */
  .show-hero {
    padding: 0.5rem 0 1.75rem;
    border-bottom: 1px solid var(--slate-18);
    margin-bottom: 1.5rem;
  }

  /* Two-column hero grid: 58/42 split, stacks to 1fr on mobile */
  .show-hero-grid {
    display: grid;
    grid-template-columns: 58fr 42fr;
    gap: 1.25rem;
    align-items: stretch;
  }
  @media (max-width: 760px) {
    .show-hero-grid {
      grid-template-columns: 1fr;
    }
  }

  /* Left column card — neutral border; product pitch leads */
  .show-hero-left {
    background: rgba(15, 23, 42, 0.7);
    border: 1px solid rgba(126, 151, 184, 0.20);
    border-radius: 0.5rem;
    padding: 1.5rem;
    display: flex;
    flex-direction: column;
  }

  /* Product pitch — leads the card */
  .show-tag {
    font-size: clamp(0.85rem, 2vw, 1rem);
    color: #9bb0d0;
    line-height: 1.6;
    margin: 0 0 1.1rem;
  }

  /* Attribution block — amber panel at bottom of left card, matches tour CTA palette */
  .show-attribution {
    margin-top: auto;
    padding: 0.75rem 0.85rem;
    border-radius: 0.375rem;
    background: color-mix(in srgb, var(--c-sky) 14%, transparent);
    border: 1px solid color-mix(in srgb, var(--c-sky) 45%, transparent);
    font-size: var(--fs-lg);
    color: var(--c-sky);
    line-height: 1.5;
  }
  .show-attr-name {
    font-weight: 600;
    color: #f1f5f9;
  }
  .show-attr-sep {
    margin: 0 0.25rem;
    opacity: 0.5;
  }
  .show-attr-creds {
    letter-spacing: 0.03em;
  }
  .show-attr-roles {
    margin-top: 0.2rem;
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 0 0.1rem;
    font-size: var(--fs-lg);
    color: rgba(203, 213, 225, 0.80);
  }

  /* Contact row — compact, muted, no filled backgrounds */
  .show-contact-row {
    display: flex;
    flex-wrap: wrap;
    gap: 0.3rem;
    margin-top: 0.55rem;
  }
  .show-contact-btn {
    display: inline-flex;
    align-items: center;
    gap: 0.25rem;
    padding: 0.3rem 0.6rem;
    background: color-mix(in srgb, var(--c-sky) 8%, transparent);
    border: 1px solid color-mix(in srgb, var(--c-sky) 35%, transparent);
    border-radius: 4px;
    /* A3 (2026-09 audit) — was flat hex #cbd5e1; now var(--algo-slate).
       Verified this page is a narrative "tour" page, not a colour-
       swatch/documentation sample — safe to convert like real UI. */
    color: var(--algo-slate);
    font-size: var(--fs-lg);
    font-weight: 500;
    letter-spacing: 0.02em;
    text-decoration: none;
    transition: background 0.12s, border-color 0.12s, color 0.12s;
  }
  .show-contact-btn:hover {
    background: color-mix(in srgb, var(--c-sky) 14%, transparent);
    border-color: color-mix(in srgb, var(--c-sky) 55%, transparent);
    /* A3 (2026-09 audit) — was flat hex #e2e8f0; now var(--algo-slate). */
    color: var(--algo-slate);
  }

  /* Right column card */
  .show-hero-right {
    background: rgba(15, 23, 42, 0.55);
    border: 1px solid rgba(126, 151, 184, 0.20);
    border-radius: 0.5rem;
    padding: 1.25rem 1rem;
    display: flex;
    flex-direction: column;
    gap: 1rem;
  }

  /* Facts grid — 2 columns */
  .show-facts {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 0.4rem;
  }
  .show-fact {
    background: var(--algo-muted-bg-soft);
    border: 1px solid rgba(126, 151, 184, 0.20);
    border-radius: 0.3rem;
    padding: 0.45rem 0.7rem;
    text-align: center;
  }
  .show-fact-val {
    font-size: 1.05rem;
    font-weight: 800;
    color: var(--c-action);
    line-height: 1.1;
    font-variant-numeric: tabular-nums;
  }
  .show-fact-lbl {
    font-size: var(--fs-md);
    font-weight: 700;
    color: var(--algo-muted);
    text-transform: uppercase;
    letter-spacing: 0.07em;
    margin-top: 0.2rem;
  }

  /* Tour CTA row inside right column */
  .show-cta-row {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 0.5rem;
  }
  .show-cta-tour {
    width: 100%;
    padding: 0.55rem 1.1rem;
    background: var(--algo-amber-20);
    border: 1px solid var(--algo-amber-65);
    border-radius: 5px;
    color: var(--c-action);
    font-size: var(--fs-xl);
    font-weight: 800;
    letter-spacing: 0.03em;
    cursor: pointer;
    transition: background 0.12s, border-color 0.12s, color 0.12s, transform 0.08s;
    font-family: inherit;
    animation: cta-pulse 3.6s ease-in-out infinite;
  }
  .show-cta-tour:hover {
    background: var(--algo-amber-35);
    border-color: var(--algo-amber-90);
    color: #fcd34d;
    animation: none;
    transform: translateY(-1px);
  }
  @keyframes cta-pulse {
    0%, 100% { box-shadow: 0 0 0 0 rgba(251, 191, 36, 0); }
    50%      { box-shadow: 0 0 0 6px var(--algo-amber-10); }
  }
  @media (prefers-reduced-motion: reduce) {
    .show-cta-tour { animation: none; }
  }
  .show-cta-hint {
    font-size: var(--fs-sm);
    color: rgba(155, 176, 208, 0.75);
    font-family: var(--font-numeric);
    letter-spacing: 0.04em;
  }
  @media (max-width: 540px) {
    .show-cta-hint { display: none; }
  }

  /* ── Section grid ──────────────────────────────────────────────────── */
  .show-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(20rem, 1fr));
    gap: 1rem;
  }
  .show-card {
    background: rgba(15, 25, 45, 0.55);
    border: 1px solid var(--slate-18);
    border-top: 3px solid var(--accent);
    border-radius: 0.5rem;
    padding: 1rem 1.1rem 0.9rem;
    display: flex;
    flex-direction: column;
  }
  .show-card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 0.5rem;
  }
  .show-card-tag {
    font-size: var(--fs-md);
    font-weight: 700;
    color: var(--accent);
    text-transform: uppercase;
    letter-spacing: 0.1em;
    padding: 0.15rem 0.5rem;
    background: rgba(212, 146, 12, 0.12);
    background: color-mix(in srgb, var(--accent) 12%, transparent);
    border: 1px solid rgba(212, 146, 12, 0.35);
    border: 1px solid color-mix(in srgb, var(--accent) 35%, transparent);
    border-radius: 999px;
  }
  .show-card-num {
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    color: var(--algo-muted);
    letter-spacing: 0.05em;
  }
  .show-card-title {
    font-size: 1.05rem;
    font-weight: 800;
    color: #e8efff;
    margin: 0 0 0.45rem;
    line-height: 1.2;
  }
  .show-card-body {
    font-size: var(--fs-xl);
    color: #9bb0d0;
    line-height: 1.55;
    margin: 0 0 0.6rem;
  }
  .show-card-bullets {
    list-style: none;
    padding: 0;
    margin: 0 0 0.85rem;
    flex: 1;
  }
  .show-card-bullets li {
    font-size: var(--fs-xl);
    color: var(--algo-slate);
    line-height: 1.45;
    padding: 0.18rem 0 0.18rem 1rem;
    position: relative;
  }
  @media (max-width: 600px) {
    .show-card-body     { font-size: var(--fs-xl); }
    .show-card-bullets li { font-size: var(--fs-xl); }
    .show-card-tag      { font-size: var(--fs-md); }
  }
  .show-card-bullets li::before {
    content: '▸';
    position: absolute;
    left: 0;
    color: var(--accent);
    font-size: var(--fs-md);
    top: 0.28rem;
  }
  .show-card-link {
    background: transparent;
    border: 1px solid rgba(212, 146, 12, 0.45);
    border: 1px solid color-mix(in srgb, var(--accent) 45%, transparent);
    color: var(--accent);
    font-size: var(--fs-lg);
    font-weight: 700;
    letter-spacing: 0.02em;
    padding: 0.35rem 0.75rem;
    border-radius: 0.3rem;
    cursor: pointer;
    align-self: flex-start;
    transition: background-color 0.1s, border-color 0.1s;
    font-family: inherit;
    text-decoration: none;
  }
  .show-card-link:hover {
    background: rgba(212, 146, 12, 0.14);
    background: color-mix(in srgb, var(--accent) 14%, transparent);
    border-color: var(--accent);
  }


  /* ── What's new strip ─────────────────────────────────────────────── */
  .show-new {
    margin: 0 0 1.25rem;
    padding: 0.7rem 0.85rem;
    background: color-mix(in srgb, var(--c-action) 6%, transparent);
    border: 1px solid color-mix(in srgb, var(--c-action) 30%, transparent);
    border-radius: 0.5rem;
  }
  .show-new-title {
    margin: 0 0 0.5rem;
    font-size: var(--fs-xl);
    font-weight: 800;
    color: var(--c-action);
    text-transform: uppercase;
    letter-spacing: 0.08em;
  }
  .show-new-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 15rem), 1fr));
    gap: 0.6rem;
  }
  .show-new-item {
    display: flex;
    flex-direction: column;
    gap: 0.15rem;
    min-width: 0;
  }
  .show-new-date {
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    color: var(--algo-muted);
    font-variant-numeric: tabular-nums;
  }
  .show-new-head { font-size: var(--fs-xl); font-weight: 700; color: var(--algo-slate); }
  .show-new-body { font-size: var(--fs-lg); color: #9bb0d0; line-height: 1.4; overflow-wrap: anywhere; }
  .show-new-ref { font-family: var(--font-numeric); font-size: var(--fs-sm); color: var(--algo-muted); }
  @media (max-width: 600px) {
    /* One swipeable row instead of six stacked blocks. */
    .show-new-list {
      display: flex;
      overflow-x: auto;
      scroll-snap-type: x proximity;
      padding-bottom: 0.3rem;
    }
    .show-new-item { flex: 0 0 15rem; scroll-snap-align: start; }
  }

  /* ── Section jump-list (narrow screens only) ──────────────────────── */
  .show-jump { display: none; }
  @media (max-width: 899px) {
    .show-jump {
      display: flex;
      gap: 0.35rem;
      overflow-x: auto;
      position: sticky;
      /* just below the fixed navbar + strip + page-header (measured) */
      top: var(--show-jump-top);
      z-index: 5;
      margin: 0 0 0.75rem;
      padding: 0.4rem 0.25rem;
      background: var(--algo-bg-elev2);
      border-bottom: 1px solid var(--slate-18);
      scrollbar-width: none;
    }
    .show-jump::-webkit-scrollbar { display: none; }
    .show-jump-chip {
      flex: 0 0 auto;
      padding: 0.25rem 0.6rem;
      font-family: inherit;
      font-size: var(--fs-lg);
      font-weight: 700;
      color: var(--algo-slate);
      background: color-mix(in srgb, var(--c-sky) 10%, transparent);
      border: 1px solid color-mix(in srgb, var(--c-sky) 35%, transparent);
      border-radius: 999px;
      cursor: pointer;
    }
    .show-card { scroll-margin-top: calc(var(--show-jump-top) + 3rem); }
  }

  /* ── Built to be safe card ────────────────────────────────────────── */
  .show-safe-title { color: #e8efff; font-weight: 700; }
  .show-safe-evidence {
    display: block;
    margin-top: 0.1rem;
    font-family: var(--font-numeric);
    font-size: var(--fs-sm);
    color: var(--algo-muted);
    overflow-wrap: anywhere;
  }

  /* ── Footer ───────────────────────────────────────────────────────── */
  .show-footer {
    text-align: center;
    padding: 1.25rem 1rem 0.5rem;
    margin-top: 1.5rem;
    border-top: 1px solid var(--slate-18);
  }
  .show-footer-line {
    font-size: var(--fs-xl);
    color: #9bb0d0;
    margin: 0;
  }
</style>
