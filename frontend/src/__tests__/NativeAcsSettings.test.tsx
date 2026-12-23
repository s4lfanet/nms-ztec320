import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../i18n';

const m = vi.hoisted(() => ({ acsSettings: vi.fn(), acsRemote: vi.fn() }));
vi.mock('../lib/api', async (orig) => {
  const mod = await orig<typeof import('../lib/api')>();
  return { ...mod, api: { ...mod.api, ...Object.fromEntries(Object.entries(m).map(([k, f]) => [k, (...a: unknown[]) => f(...a)])) } };
});
vi.mock('../components/ConfirmDialog', () => ({ confirm: () => Promise.resolve(true) }));
vi.mock('../hooks/useHasPerm', () => ({ useHasPerm: () => () => true }));
import { NativeAcsSettings } from '../components/acs/NativeAcsSettings';

function renderIt() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><MemoryRouter><NativeAcsSettings /></MemoryRouter></QueryClientProvider>);
}
const base = { success: true, map_minutes: 10, internal_url: 'http://10.0.0.9:7549', service: { configured: false, reachable: false } };

describe('Server Native ACS di halaman TR069 Profile', () => {
  beforeEach(() => { Object.values(m).forEach(f => f.mockReset()); i18n.changeLanguage('id'); m.acsSettings.mockResolvedValue(base); m.acsRemote.mockResolvedValue({ url: 'http://10.0.0.9:7549', token_set: true, active: true, env_override: false, sync: null }); });

  it('menampilkan tautan ke web Native ACS', async () => {
    renderIt();
    expect((await screen.findByRole('link', { name: 'Buka web Native ACS' })).getAttribute('href')).toBe('http://10.0.0.9:7549');
  });

  it('data lama tanpa server ACS: tampil panduan pindah', async () => {
    m.acsSettings.mockResolvedValue({ ...base, needs_migration: true });
    renderIt();
    expect(await screen.findByText(/ACS bawaan sudah tidak ada/)).toBeTruthy();
  });
});
