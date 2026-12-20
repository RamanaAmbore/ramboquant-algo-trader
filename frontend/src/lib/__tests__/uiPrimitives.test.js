import { describe, it, expect } from 'vitest';
import {
  PILL_TONES, PILL_SIZES, NOTICE_TONES, MODAL_SIZES, MODAL_DEFAULT_Z,
  pick, pillClass, noticeClass, noticeRole, noticeIcon, modalSizeWidth, nextChecked,
} from '../utils/uiPrimitives.js';

describe('uiPrimitives', () => {
  it('pick falls back for unknown values', () => {
    expect(pick('long', PILL_TONES, 'muted')).toBe('long');
    expect(pick('nope', PILL_TONES, 'muted')).toBe('muted');
    expect(pick(undefined, PILL_SIZES, 'sm')).toBe('sm');
  });

  it('pillClass builds tone+size and never emits an unknown class', () => {
    expect(pillClass('short', 'md')).toBe('pill pill-short pill-md');
    expect(pillClass()).toBe('pill pill-muted pill-sm');
    expect(pillClass('bogus', 'xl')).toBe('pill pill-muted pill-sm');
    for (const t of PILL_TONES) expect(pillClass(t)).toContain(`pill-${t}`);
  });

  it('noticeClass / noticeRole / noticeIcon cover every tone', () => {
    for (const t of NOTICE_TONES) {
      expect(noticeClass(t)).toBe(`notice notice-${t}`);
      expect(noticeIcon(t)).toBeTruthy();
    }
    expect(noticeClass('x')).toBe('notice notice-info');
    expect(noticeRole('error')).toBe('alert');
    expect(noticeRole('warn')).toBe('alert');
    expect(noticeRole('info')).toBe('status');
    expect(noticeRole('success')).toBe('status');
  });

  it('modalSizeWidth maps sizes to tokens and is null when unsized', () => {
    for (const s of MODAL_SIZES) expect(modalSizeWidth(s)).toBe(`var(--modal-w-${s})`);
    expect(modalSizeWidth('')).toBeNull();
    expect(modalSizeWidth(undefined)).toBeNull();
    expect(modalSizeWidth('huge')).toBeNull();
  });

  it('ModalShell default tier is the --z-modal token', () => {
    expect(MODAL_DEFAULT_Z).toBe('var(--z-modal)');
  });

  it('nextChecked prefers the event value, else toggles', () => {
    expect(nextChecked(false, true)).toBe(true);
    expect(nextChecked(true, false)).toBe(false);
    expect(nextChecked(true, undefined)).toBe(false);
  });
});
