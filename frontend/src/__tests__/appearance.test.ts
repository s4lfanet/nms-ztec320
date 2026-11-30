import { describe, it, expect, beforeEach } from 'vitest';
import { useAppearance, initAppearance } from '../stores/appearance';

describe('appearance store', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.classList.remove('aurora');
  });

  it('default Aurora bila belum ada pilihan tersimpan', () => {
    initAppearance();
    expect(useAppearance.getState().style).toBe('aurora');
    expect(document.documentElement.classList.contains('aurora')).toBe(true);
  });

  it('toggle ke Klasik melepas class dan menyimpannya', () => {
    initAppearance();
    useAppearance.getState().toggle();
    expect(useAppearance.getState().style).toBe('classic');
    expect(document.documentElement.classList.contains('aurora')).toBe(false);
    expect(localStorage.getItem('ui-style')).toBe('classic');
  });

  it('pilihan Klasik tersimpan dipulihkan saat start', () => {
    localStorage.setItem('ui-style', 'classic');
    initAppearance();
    expect(useAppearance.getState().style).toBe('classic');
    expect(document.documentElement.classList.contains('aurora')).toBe(false);
  });

  it('nilai tidak valid diabaikan', () => {
    localStorage.setItem('ui-style', 'neon');
    initAppearance();
    expect(useAppearance.getState().style).toBe('aurora');
  });
});
