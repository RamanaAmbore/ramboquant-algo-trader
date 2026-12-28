/**
 * bootstrapRBAC follows the signed-in identity (issue #151): a role resolved
 * for an anonymous visit, a previous user or a failed call must not stick.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { get, writable } from 'svelte/store';

const auth = writable({ token: null, user: null });
const fetchWhoami = vi.fn();
// Earlier module instances must not keep listening to the shared store.
const subs = [];
const authStore = { subscribe: (fn) => { const off = auth.subscribe(fn); subs.push(off); return off; } };
vi.mock('$lib/stores', () => ({ authStore }));
vi.mock('$lib/api', () => ({ fetchWhoami }));

const signIn = (token, role) => auth.set({ token, user: { role } });
const answer = (role) => ({ role, caps: [`cap_${role}`] });
const flush = () => vi.advanceTimersByTimeAsync(0);

/** Fresh module per test; hostname decides the anonymous boot role. */
async function load() {
  vi.resetModules();
  vi.stubGlobal('window', { location: { hostname: 'ramboq.com' } });
  const rbac = await import('$lib/rbac.js');
  await rbac.bootstrapRBAC();
  await flush();
  return rbac;
}

beforeEach(() => {
  vi.useFakeTimers();
  auth.set({ token: null, user: null });
  fetchWhoami.mockReset();
});
afterEach(() => {
  subs.splice(0).forEach((off) => off());
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('bootstrapRBAC', () => {
  it('re-resolves on sign-in and sign-out without a second call from the layout', async () => {
    fetchWhoami.mockResolvedValueOnce(answer('demo'))
      .mockResolvedValueOnce(answer('designated'))
      .mockResolvedValueOnce(answer('demo'));
    const rbac = await load();
    expect(get(rbac.userRole)).toBe('demo');

    signIn('t1', 'designated');
    await flush();
    expect(get(rbac.userRole)).toBe('designated');
    expect(get(rbac.userCaps)).toEqual(['cap_designated']);

    auth.set({ token: null, user: null });
    await flush();
    expect(get(rbac.userRole)).toBe('demo');
    expect(fetchWhoami).toHaveBeenCalledTimes(3);
  });

  it('keeps the signed-in role and retries when whoami fails or times out', async () => {
    fetchWhoami.mockRejectedValueOnce(new Error('502'))
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce(answer('designated'));
    signIn('t1', 'designated');
    const rbac = await load();
    expect(get(rbac.userRole)).toBe('designated');
    expect(get(rbac.userCapsReady)).toBe(true);
    expect(rbac.hasCap('use_research_chat', get(rbac.userCaps), get(rbac.userRole))).toBe(true);

    // Stepped: each retry re-imports the api module before arming the next wait.
    for (let i = 0; i < 10; i++) await vi.advanceTimersByTimeAsync(1000);
    expect(get(rbac.userCaps)).toEqual(['cap_designated']);
  });

  it('drops a late answer that belongs to the previous identity', async () => {
    /** @type {(v: any) => void} */
    let late = () => {};
    fetchWhoami.mockReturnValueOnce(new Promise((r) => { late = r; }))
      .mockResolvedValueOnce(answer('designated'));
    const rbac = await load();

    signIn('t1', 'designated');
    await flush();
    late(answer('demo'));
    await flush();
    expect(get(rbac.userRole)).toBe('designated');
  });
});
