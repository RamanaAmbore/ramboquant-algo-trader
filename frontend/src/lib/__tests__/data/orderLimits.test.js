import { describe, it, expect } from 'vitest';
import registry from '../../generated/exchanges.json';
import {
  FO_FAT_FINGER_LOT_CAP, MCX_MAX_LOTS, ORDER_TERMINAL_STATUSES, ORDER_FINAL_STATUSES,
  isTerminalStatus, terminalNeedsPositionRefresh, lotCapMessage,
} from '$lib/data/orderLimits.js';

describe('orderLimits (backend export, #45)', () => {
  it('reads the generated registry, never a literal', () => {
    expect(FO_FAT_FINGER_LOT_CAP).toBe(registry.order_limits.fo_fat_finger_lot_cap);
    expect(MCX_MAX_LOTS).toBe(registry.order_limits.mcx_max_lots);
    expect([...ORDER_TERMINAL_STATUSES].sort()).toEqual(registry.order_status.terminal);
    expect([...ORDER_FINAL_STATUSES].sort()).toEqual(registry.order_status.final);
  });
  it('EXPIRED is terminal so an expired order clears', () => {
    expect(isTerminalStatus('expired')).toBe(true);
    expect(isTerminalStatus('OPEN')).toBe(false);
    expect(isTerminalStatus(null)).toBe(false);
  });
  it('fills do not force a positions refresh, other terminals do', () => {
    expect(terminalNeedsPositionRefresh('COMPLETE')).toBe(false);
    expect(terminalNeedsPositionRefresh('CANCELLED')).toBe(true);
    expect(terminalNeedsPositionRefresh('EXPIRED')).toBe(true);
    expect(terminalNeedsPositionRefresh('OPEN')).toBe(false);
  });
  it('F&O cap and MCX cap differ and are pre-checked in the UI', () => {
    expect(lotCapMessage(FO_FAT_FINGER_LOT_CAP, 50, false)).toBeNull();
    expect(lotCapMessage(FO_FAT_FINGER_LOT_CAP + 1, 50, false)).toMatch(/5-lot safety cap/);
    expect(lotCapMessage(MCX_MAX_LOTS, 100, true)).toBeNull();
    expect(lotCapMessage(MCX_MAX_LOTS + 1, 100, true)).toMatch(/20-lot safety cap/);
    expect(lotCapMessage(99, 1, false)).toBeNull();
  });
});
