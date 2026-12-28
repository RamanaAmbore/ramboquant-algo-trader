/** #91: layout cadence comes from the all-roles polling endpoint, not the admin list. */
import { describe, it, expect, vi, afterEach } from 'vitest';
// @ts-ignore
import layout from '../../../routes/(algo)/+layout.svelte?raw';

// api.js pulls in a runes store; pass `$state` through, as vitest has no compiler for it.
const { fetchPollingSettings } = await (vi.stubGlobal('$state', (v) => v), import('$lib/api'));

afterEach(() => vi.unstubAllGlobals());

describe('fetchPollingSettings (#91)', () => {
  it('GETs /api/settings/polling/', async () => {
    const seen = [];
    vi.stubGlobal('fetch', async (url) => {
      seen.push(String(url));
      return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
    });
    expect(await fetchPollingSettings()).toEqual([]);
    expect(seen).toHaveLength(1);
    expect(seen[0]).toContain('/api/settings/polling/');
  });
  it('the layout uses it and no longer reads the admin settings list', () => {
    expect(layout).toContain('await fetchPollingSettings()');
    expect(layout).not.toMatch(/\bfetchSettings\b/);
  });
});
