import { describe, it, expect } from 'vitest';
import orderBookSrc from '$lib/OrderBook.svelte?raw';
import logPanelSrc from '$lib/LogPanel.svelte?raw';
import storesSrc from '$lib/data/marketDataStores.svelte.js?raw';
import noticeSrc from '$lib/data/ordersNotice.js?raw';
import detectorSrc from '$lib/data/orderFillDetector.js?raw';
import registry from '../../generated/exchanges.json';
import {
  FO_FAT_FINGER_LOT_CAP, MCX_MAX_LOTS, ORDER_TERMINAL_STATUSES, ORDER_FINAL_STATUSES,
  isTerminalStatus, terminalNeedsPositionRefresh, lotCapMessage,
  ORDER_OPEN_STATUSES, ORDER_FILLED_STATUSES, ORDER_ATTENTION_STATUSES,
  ORDER_UNSETTLED_STATUSES, ORDER_RECONCILABLE_STATUSES,
  isOpenStatus, isFilledStatus, isAttentionStatus, isUnsettledStatus, isReconcilableStatus,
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

describe('screen-side order status sets (#73)', () => {
  it('pins each set, the different ones stay different', () => {
    const open = ['OPEN', 'TRIGGER PENDING', 'TRIGGER_PENDING'];
    expect([...ORDER_OPEN_STATUSES]).toEqual(open);
    expect([...ORDER_FILLED_STATUSES]).toEqual(['COMPLETE', 'FILLED']);
    expect([...ORDER_ATTENTION_STATUSES]).toEqual(['HELD', 'CANCEL_FAILED']);
    expect([...ORDER_UNSETTLED_STATUSES]).toEqual([...open, 'CANCEL_FAILED']);
    expect([...ORDER_RECONCILABLE_STATUSES]).toEqual([...open, 'CANCEL_FAILED', 'PARTIAL']);
  });
  it('matches any case and rejects empty', () => {
    for (const f of [isOpenStatus, isFilledStatus, isAttentionStatus, isUnsettledStatus, isReconcilableStatus]) {
      expect(f(undefined)).toBe(false);
    }
    expect(isOpenStatus('trigger_pending')).toBe(true);
    expect(isFilledStatus('filled')).toBe(true);
    expect(isAttentionStatus('held')).toBe(true);
    expect(isUnsettledStatus('HELD')).toBe(false);
    expect(isReconcilableStatus('partial')).toBe(true);
    expect(isOpenStatus('PARTIAL')).toBe(false);
  });
  it('no screen file keeps its own copy of the sets', () => {
    for (const src of [orderBookSrc, logPanelSrc, storesSrc, noticeSrc, detectorSrc]) {
      expect(src).toMatch(/orderLimits\.js/);
      expect(src).not.toMatch(/=== 'TRIGGER PENDING' \|\||\['COMPLETE', 'FILLED'\]|\['OPEN', 'TRIGGER PENDING'/);
    }
  });
});
