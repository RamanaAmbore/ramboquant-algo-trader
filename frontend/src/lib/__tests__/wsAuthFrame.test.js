import { describe, it, expect, vi, beforeEach } from 'vitest';

// The performance socket identifies a signed-in session with an `auth <jwt>` frame so the
// server sends real account ids (anonymous sockets get masked ones). Issue #33.
class FakeSocket {
  static instances = [];
  static OPEN = 1;
  constructor() { this.readyState = 1; this.sent = []; this.l = {}; FakeSocket.instances.push(this); }
  addEventListener(t, fn) { this.l[t] = fn; }
  send(m) { this.sent.push(m); }
  close() { this.readyState = 3; }
}

describe('ws auth frame', () => {
  beforeEach(() => {
    FakeSocket.instances = [];
    vi.resetModules();
    vi.stubGlobal('WebSocket', FakeSocket);
    vi.stubGlobal('location', { protocol: 'https:', host: 'x.test' });
    const store = new Map();
    vi.stubGlobal('sessionStorage', { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) });
  });

  it('sends auth on open when signed in, nothing when anonymous', async () => {
    sessionStorage.setItem('ramboq_token', 'tok1');
    const ws = await import('$lib/ws.js');
    ws.createPerformanceSocket(() => {});
    FakeSocket.instances[0].l.open();
    expect(FakeSocket.instances[0].sent).toContain('auth tok1');

    vi.resetModules();
    FakeSocket.instances = [];
    sessionStorage.setItem('ramboq_token', '');
    const ws2 = await import('$lib/ws.js');
    ws2.createPerformanceSocket(() => {});
    FakeSocket.instances[0].l.open();
    expect(FakeSocket.instances[0].sent.some((m) => String(m).startsWith('auth '))).toBe(false);
  });

  it('login re-sends auth on a live socket; logout closes it', async () => {
    const ws = await import('$lib/ws.js');
    ws.createPerformanceSocket(() => {});
    const sock = FakeSocket.instances[0];
    sessionStorage.setItem('ramboq_token', 'tok2');
    ws.reidentifySockets();
    expect(sock.sent).toContain('auth tok2');
    sessionStorage.setItem('ramboq_token', '');
    ws.reidentifySockets();
    expect(sock.readyState).toBe(3);
  });
});
