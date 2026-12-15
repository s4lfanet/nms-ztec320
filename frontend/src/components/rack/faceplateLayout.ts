/** Pemilihan tata letak & tema merek untuk faceplate OLT selain ZTE C320/C300. */

export type FpLayout = 'box' | 'cage-h' | 'cage-v';

export interface BrandTheme {
  name: string;     // teks merek yang ditulis di panel
  body: string;     // warna badan panel depan
  ink: string;      // warna teks di atas badan
  accent: string;   // garis/aksen merek
}

export const BRANDS: Record<string, BrandTheme> = {
  zte:       { name: 'ZTE',       body: '#1b2542', ink: '#e8edf8', accent: '#2f6fe0' },
  hioso:     { name: 'HiOSO',     body: '#2b3138', ink: '#e9edf2', accent: '#f08c00' },
  hsgq:      { name: 'HSGQ',      body: '#1f2328', ink: '#e9edf2', accent: '#2f7de1' },
  vsol:      { name: 'V-SOL',     body: '#23272e', ink: '#eef0f3', accent: '#d9362b' },
  cdata:     { name: 'C-Data',    body: '#d8dde4', ink: '#1d2430', accent: '#1d6fd1' },
  bdcom:     { name: 'BDCOM',     body: '#2d3a4a', ink: '#e8eef5', accent: '#10b3b3' },
  huawei:    { name: 'HUAWEI',    body: '#d6dae1', ink: '#1d2430', accent: '#cf0a2c' },
  fiberhome: { name: 'FiberHome', body: '#cdd3db', ink: '#1d2430', accent: '#1665c1' },
  raisecom:  { name: 'Raisecom',  body: '#dde1e7', ink: '#1d2430', accent: '#0098d8' },
  dasan:     { name: 'Dasan',     body: '#2a2f36', ink: '#e9edf2', accent: '#00a56a' },
};

export function brandOf(vendor?: string | null): BrandTheme {
  const v = (vendor || '').toLowerCase().replace(/[^a-z]/g, '');
  return BRANDS[v] ?? { name: (vendor || 'OLT').toUpperCase(), body: '#2b3138', ink: '#e9edf2', accent: '#64748b' };
}

/**
 * Pilih tata letak dari merek/model dan jumlah slot yang benar-benar dilaporkan perangkat.
 * Perangkat tanpa slot majemuk (kotak 1U) selalu 'box'.
 */
export function pickLayout(vendor: string | null | undefined, model: string | null | undefined, slotCount: number): FpLayout {
  const v = (vendor || 'zte').toLowerCase();
  const m = (model || '').toUpperCase();
  if (v === 'zte') {
    if (m.includes('MINI') || m.includes('C300-M') || m.includes('C300M')) return slotCount >= 2 ? 'cage-h' : 'box';
    if (m.includes('C600') || m.includes('C650')) return slotCount >= 2 ? 'cage-v' : 'box';
    return slotCount >= 2 ? 'cage-v' : 'box';
  }
  if (slotCount < 2) return 'box';
  if (v === 'huawei') return m.includes('MA5683') ? 'cage-v' : 'cage-h';
  if (v === 'fiberhome') return m.includes('-06') || m.includes('AN5516-06') ? 'cage-v' : 'cage-h';
  return 'box';
}
