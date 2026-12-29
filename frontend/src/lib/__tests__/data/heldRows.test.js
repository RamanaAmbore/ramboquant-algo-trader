import { describe, it, expect } from 'vitest';
import { get } from 'svelte/store';
import { heldRowId, heldChanged, notifyHeldChanged } from '$lib/data/heldRows.js';

describe('heldRowId', () => {
  it('uses the algo row id, or _algoId on a broker row', () => {
    expect(heldRowId({ status: 'HELD', id: 7 })).toBe(7);
    expect(heldRowId({ status: 'held', _algoId: 9, id: 'B1' })).toBe(9);
  });
  it('is null unless the row is HELD with a usable id', () => {
    for (const row of [null, {}, { status: 'OPEN', id: 7 }, { status: 'CANCEL_FAILED', id: 7 }, { status: 'HELD' }, { status: 'HELD', id: 'B1' }]) {
      expect(heldRowId(row)).toBe(null);
    }
  });
});

describe('heldChanged', () => {
  it('bumps on every release or cancel', () => {
    const before = get(heldChanged);
    notifyHeldChanged();
    expect(get(heldChanged)).toBe(before + 1);
  });
});
