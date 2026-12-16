import { describe, it, expect, vi, beforeEach } from 'vitest';

const m = vi.hoisted(() => ({ acsMapLink: vi.fn(), confirm: vi.fn() }));
vi.mock('../lib/api', async () => {
  class ApiError extends Error { status?: number; constructor(msg: string, _c?: string, status?: number) { super(msg); this.status = status; } }
  return { api: { acsMapLink: m.acsMapLink }, ApiError };
});
vi.mock('../components/ConfirmDialog', () => ({ confirm: m.confirm }));

import { linkAcs } from '../lib/acsLink';
import { ApiError } from '../lib/api';

const t = ((k: string) => k) as never;

describe('linkAcs', () => {
  beforeEach(() => { m.acsMapLink.mockReset(); m.confirm.mockReset(); });

  it('tautan biasa: tanpa konfirmasi', async () => {
    m.acsMapLink.mockResolvedValue({ success: true });
    const r = await linkAcs(5, 9, t);
    expect(r.success).toBe(true);
    expect(m.confirm).not.toHaveBeenCalled();
    expect(m.acsMapLink).toHaveBeenCalledWith(5, 9);
  });

  it('409 lalu setuju: kirim ulang dengan replace', async () => {
    m.acsMapLink.mockRejectedValueOnce(new ApiError('konflik', undefined, 409)).mockResolvedValueOnce({ success: true });
    m.confirm.mockResolvedValue(true);
    const r = await linkAcs(5, 9, t);
    expect(r.success).toBe(true);
    expect(m.acsMapLink).toHaveBeenLastCalledWith(5, 9, true);
  });

  it('409 lalu batal: tidak mengganti', async () => {
    m.acsMapLink.mockRejectedValueOnce(new ApiError('konflik', undefined, 409));
    m.confirm.mockResolvedValue(false);
    const r = await linkAcs(5, 9, t);
    expect(r.success).toBe(false);
    expect(m.acsMapLink).toHaveBeenCalledTimes(1);
  });

  it('galat selain 409 diteruskan', async () => {
    m.acsMapLink.mockRejectedValue(new ApiError('boom', undefined, 500));
    await expect(linkAcs(5, 9, t)).rejects.toThrow('boom');
  });
});
