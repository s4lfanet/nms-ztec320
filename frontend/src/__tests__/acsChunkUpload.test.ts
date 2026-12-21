import { describe, it, expect, vi, afterEach } from 'vitest';
import { api } from '../lib/api';

const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

afterEach(() => vi.unstubAllGlobals());

describe('acsFileUpload bertahap', () => {
  it('memecah berkas per potongan, melapor progres, lalu finish', async () => {
    const calls: string[] = [];
    let got = 0;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
      calls.push(`${init.method} ${url.replace(/^.*\/api/, '/api')}`);
      if (url.endsWith('/chunked')) return json(201, { success: true, upload_id: 'a'.repeat(24), chunk_bytes: 4 });
      if (init.method === 'PUT') { got += (init.body as Blob).size; return json(200, { success: true, received: got }); }
      return json(201, { success: true, file: { id: 1, filename: 'f.bin' } });
    }));
    const seen: number[] = [];
    const file = new File([new Uint8Array(10)], 'f.bin');
    const r = await api.acsFileUpload(file, '1 Firmware Upgrade Image', '', p => seen.push(p));
    expect(r.file.id).toBe(1);
    expect(calls.filter(c => c.startsWith('PUT'))).toHaveLength(3);
    expect(seen).toEqual([40, 80, 100]);
    expect(calls[calls.length - 1]).toMatch(/POST .*\/finish$/);
  });

  it('galat server membatalkan unggahan (DELETE) dan melempar', async () => {
    const calls: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
      calls.push(init.method as string);
      if (url.endsWith('/chunked')) return json(201, { success: true, upload_id: 'b'.repeat(24), chunk_bytes: 4 });
      if (init.method === 'PUT') return json(400, { success: false, message: 'ditolak' });
      return json(200, { success: true });
    }));
    await expect(api.acsFileUpload(new File([new Uint8Array(8)], 'f.bin'), '1 Firmware Upgrade Image', '')).rejects.toThrow('ditolak');
    expect(calls).toContain('DELETE');
  });
});
