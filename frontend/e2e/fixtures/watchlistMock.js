/**
 * Deterministic watchlist API for /pulse specs that create, populate and
 * delete scratch watchlists. The real dev backend keeps every list a failed
 * run leaves behind (the e2e-ssi-* lists pile up on the shared account), so
 * these specs read and write an in-memory list state instead.
 *
 * Usage:
 *   const wl = await mockWatchlistApi(page);
 *   await page.goto('/pulse');
 *   ...
 *   wl.items(listId) // → tradingsymbols added to that list by the UI
 */

export const PINNED_LIST = {
  id: 6, name: 'Pinned', sort_order: 0, is_default: true, is_pinned: true,
  is_global: true, item_count: 0,
  created_at: '2026-06-04T00:00:00+00:00', updated_at: '2026-06-04T00:00:00+00:00',
};

/**
 * @param {import('@playwright/test').Page} page
 * @param {{ lists?: object[] }} [opts] lists may carry an `items` array
 *   ({ tradingsymbol, exchange, ... }) to seed a list's contents
 */
export async function mockWatchlistApi(page, opts = {}) {
  /** @type {Map<number, { list: any, items: any[] }>} */
  const store = new Map();
  for (const l of opts.lists ?? [PINNED_LIST]) {
    const { items = [], ...list } = l;
    store.set(list.id, {
      list: { ...list },
      items: items.map((it, i) => ({
        id: it.id ?? 4000 + i, watchlist_id: list.id, sort_order: i, added_at: '2026-06-04T00:00:00+00:00',
        alias: null, ...it,
      })),
    });
  }
  let nextListId = 900;
  let nextItemId = 5000;

  const summary = (/** @type {{ list: any, items: any[] }} */ e) => ({
    ...e.list, item_count: e.items.length,
  });
  const json = (route, status, body) => route.fulfill({
    status, contentType: 'application/json', body: JSON.stringify(body),
  });

  await page.route('**/api/watchlist**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname.replace(/^.*\/api\/watchlist\/?/, '');
    const method = req.method();

    if (path === '' && method === 'GET') {
      return json(route, 200, [...store.values()].map(summary));
    }
    if (path === '' && method === 'POST') {
      const body = req.postDataJSON() || {};
      const id = nextListId++;
      const now = new Date().toISOString();
      const list = {
        id, name: String(body.name || ''), sort_order: store.size, is_default: false,
        is_pinned: false, is_global: false, created_at: now, updated_at: now,
      };
      store.set(id, { list, items: [] });
      return json(route, 201, summary({ list, items: [] }));
    }
    if (path === 'movers' && method === 'GET') {
      return json(route, 200, { movers: [] });
    }

    const m = path.match(/^(\d+)(?:\/(quotes|items)(?:\/(\d+))?)?$/);
    if (!m) return json(route, 404, { detail: 'not mocked' });
    const id = Number(m[1]);
    const entry = store.get(id);
    if (!entry) return json(route, 404, { detail: 'no such watchlist' });

    if (m[2] === 'quotes' && method === 'GET') {
      return json(route, 200, {
        watchlist_id: id, refreshed_at: new Date().toISOString(), items: [],
      });
    }
    if (m[2] === 'items' && !m[3] && method === 'POST') {
      const body = req.postDataJSON() || {};
      const item = {
        id: nextItemId++, watchlist_id: id, tradingsymbol: String(body.tradingsymbol || '').toUpperCase(),
        exchange: body.exchange || 'NSE', sort_order: entry.items.length,
        added_at: new Date().toISOString(), alias: body.alias ?? null,
      };
      entry.items.push(item);
      return json(route, 201, item);
    }
    if (m[2] === 'items' && m[3] && method === 'DELETE') {
      entry.items = entry.items.filter((it) => it.id !== Number(m[3]));
      return route.fulfill({ status: 204, body: '' });
    }
    if (!m[2] && method === 'GET') {
      return json(route, 200, { ...summary(entry), items: [...entry.items] });
    }
    if (!m[2] && method === 'DELETE') {
      if (entry.list.is_global) return json(route, 400, { detail: 'global list' });
      store.delete(id);
      return route.fulfill({ status: 204, body: '' });
    }
    if (!m[2] && method === 'PATCH') {
      const body = req.postDataJSON() || {};
      if (body.name) entry.list.name = String(body.name);
      return json(route, 200, summary(entry));
    }
    return json(route, 405, { detail: 'not mocked' });
  });

  return {
    /** @param {number} id */
    items: (id) => (store.get(id)?.items ?? []).map((it) => it.tradingsymbol),
  };
}

/**
 * Empty positions + holdings so a symbol pick is never silently de-duplicated
 * against whatever the live account happens to hold.
 * @param {import('@playwright/test').Page} page
 */
export async function mockEmptyBooks(page) {
  const body = {
    rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null,
  };
  await page.route('**/api/positions**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(body),
  }));
  await page.route('**/api/holdings**', (route) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(body),
  }));
}
