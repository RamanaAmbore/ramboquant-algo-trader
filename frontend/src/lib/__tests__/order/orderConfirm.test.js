import { describe, it, expect, vi } from 'vitest';
import { pruneGhosts } from '$lib/order/chaseDisplayGrace.js';
import { confirmedSend } from '$lib/order/orderConfirm.js';
import { takeSpreadAck, createSpreadGate } from '$lib/data/spreadGate.js';

const refusal = (needs, lines) => Object.assign(new Error('x'), { extra: { needs_confirmation: needs, lines } });

describe('confirmedSend', () => {
  it('asks once with every warning and resends with both flags', async () => {
    const send = vi.fn().mockRejectedValueOnce(refusal(['repeat', 'spread'], ['a', 'b'])).mockResolvedValue('ok');
    const ask = vi.fn().mockResolvedValue(true);
    expect(await confirmedSend(send, ask)).toBe('ok');
    expect(ask).toHaveBeenCalledOnce();
    expect(ask).toHaveBeenCalledWith(['a', 'b']);
    expect(send.mock.calls[1][0]).toEqual({ confirm_repeat: true, confirm_spread: true });
  });
  it('places nothing when the user declines', async () => {
    const send = vi.fn().mockRejectedValue(refusal(['repeat'], ['a']));
    await expect(confirmedSend(send, async () => false)).rejects.toThrow('not confirmed');
    expect(send).toHaveBeenCalledOnce();
  });
  it('passes other errors through, and never loops on a repeated refusal', async () => {
    await expect(confirmedSend(async () => { throw new Error('margin'); })).rejects.toThrow('margin');
    const send = vi.fn().mockRejectedValue(refusal(['repeat'], ['a']));
    await expect(confirmedSend(send, async () => true)).rejects.toThrow('x');
    expect(send).toHaveBeenCalledTimes(2);
  });
});

describe('chain spread override', () => {
  it('is acknowledged once, only just after "Place anyway"', () => {
    expect(takeSpreadAck()).toBe(false);
    const gate = createSpreadGate({ checkLegs: async () => ({ ok: true, legs: [] }) });
    gate.confirmOverride();
    expect(takeSpreadAck()).toBe(true);
    expect(takeSpreadAck()).toBe(false);
    gate.confirmOverride();
    expect(takeSpreadAck(Date.now() + 60_000)).toBe(false);
  });
});

describe('Pending chase row', () => {
  it('does not time out while it carries Release; other ghosts do', () => {
    const ghosts = [{ id: 1, cls: 'pending', expiresAt: 0 }, { id: 2, cls: 'filled', expiresAt: 0 }];
    expect(pruneGhosts(ghosts, new Set(), 10).map((g) => g.id)).toEqual([1]);
  });
});
