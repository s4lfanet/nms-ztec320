import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import i18n from '../i18n';

const m = vi.hoisted(() => ({ acsProvRules: vi.fn(), acsProvSettings: vi.fn(), acsProvSave: vi.fn(), acsProvPreview: vi.fn(), acsProvSeed: vi.fn() }));
vi.mock('../lib/api', async (orig) => {
  const mod = await orig<typeof import('../lib/api')>();
  return { ...mod, api: { ...mod.api, ...Object.fromEntries(Object.entries(m).map(([k, f]) => [k, (...a: unknown[]) => f(...a)])) } };
});
const confirmMock = vi.hoisted(() => vi.fn());
vi.mock('../components/ConfirmDialog', () => ({ confirm: confirmMock }));
vi.mock('../hooks/useHasPerm', () => ({ useHasPerm: () => () => true }));
import { AcsProvisionPanel } from '../components/acs/AcsProvisionPanel';

const rule = (over = {}) => ({
  id: 1, builtin_key: 'acs_core', name: 'ACS & Connection Request', description: 'desc', enabled: false, mode: 'dry_run',
  data_model: '', manufacturers: '', products: '', skip_products: '', vars: {}, params: [], updated_at: null, updated_by: null,
  counts: { dry_run: 3, ok: 5 }, ...over,
});

function renderIt() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}><AcsProvisionPanel /></QueryClientProvider>);
}

describe('Panel provisioning Native ACS', () => {
  beforeEach(() => {
    Object.values(m).forEach(f => f.mockReset()); confirmMock.mockReset(); i18n.changeLanguage('id');
    m.acsProvRules.mockResolvedValue({ success: true, rules: [rule()], builtins_missing: [] });
    m.acsProvSettings.mockResolvedValue({ success: true, acs_url: 'http://a:7547', acs_user: '', has_acs_pass: false, cr_user: '', has_cr_pass: false });
  });

  it('menampilkan aturan dengan ringkasan status', async () => {
    renderIt();
    expect(await screen.findByText('ACS & Connection Request')).toBeTruthy();
    expect(screen.getByText(/Akan diubah 3/)).toBeTruthy();
    expect(screen.getByText(/Sesuai 5/)).toBeTruthy();
  });

  it('mengaktifkan aturan dalam mode simulasi tidak butuh konfirmasi', async () => {
    m.acsProvSave.mockResolvedValue({ success: true, rule: rule() });
    renderIt();
    await screen.findByText('ACS & Connection Request');
    fireEvent.click(screen.getByRole('checkbox'));
    await waitFor(() => expect(m.acsProvSave).toHaveBeenCalledWith(1, { enabled: true }));
    expect(confirmMock).not.toHaveBeenCalled();
  });

  it('mode terapkan pada aturan aktif butuh konfirmasi dan mengirim kata konfirmasi', async () => {
    confirmMock.mockResolvedValue(true);
    m.acsProvRules.mockResolvedValue({ success: true, rules: [rule({ enabled: true })], builtins_missing: [] });
    m.acsProvSave.mockResolvedValue({ success: true, rule: rule() });
    renderIt();
    await screen.findByText('ACS & Connection Request');
    fireEvent.change(screen.getByLabelText('Mode'), { target: { value: 'apply' } });
    await waitFor(() => expect(m.acsProvSave).toHaveBeenCalledWith(1, { mode: 'apply', confirm: 'AKTIFKAN PROVISIONING' }));
  });

  it('batal konfirmasi tidak menyimpan', async () => {
    confirmMock.mockResolvedValue(false);
    m.acsProvRules.mockResolvedValue({ success: true, rules: [rule({ enabled: true })], builtins_missing: [] });
    renderIt();
    await screen.findByText('ACS & Connection Request');
    fireEvent.change(screen.getByLabelText('Mode'), { target: { value: 'apply' } });
    await waitFor(() => expect(confirmMock).toHaveBeenCalled());
    expect(m.acsProvSave).not.toHaveBeenCalled();
  });
});
