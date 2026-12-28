// Preset per model modem. Hanya MENAMBAH pilihan di Register Wizard — template
// umum (SERVICE_TEMPLATES) tidak diubah. Preset memilih template dasar, tipe ONU
// yang dicocokkan ke daftar tipe di OLT, dan pengaturan WiFi bawaan model itu.
// Nilai VLAN/profil sengaja TIDAK diisi di sini: ikut pilihan teknisi / template dasar.
export interface ModemPreset {
  id: string;
  label: string;
  vendor: 'ZTE' | 'Huawei' | 'Fiberhome' | 'Nokia';
  template: string;           // salah satu SERVICE_TEMPLATES.v
  onuTypeHints: string[];     // nama tipe ONU yang dicari (cocok sebagian, tanpa huruf besar/kecil)
  snPrefix: string;           // awalan serial untuk saran otomatis
  wifi: { port: string; band: string }[];
  note: string;
}

export const MODEM_PRESETS: ModemPreset[] = [
  { id: 'zte_f670l', label: 'ZTE F670L', vendor: 'ZTE', template: 'zte_full', onuTypeHints: ['F670L', 'F670'], snPrefix: 'ZTEG',
    wifi: [{ port: 'wifi_0/1', band: '2.4GHz' }, { port: 'wifi_0/5', band: '5GHz' }], note: 'Dual band, dual VLAN' },
  { id: 'zte_f679d', label: 'ZTE F679D', vendor: 'ZTE', template: 'zte_full', onuTypeHints: ['F679D', 'F679L', 'F679'], snPrefix: 'ZTEG',
    wifi: [{ port: 'wifi_0/1', band: '2.4GHz' }, { port: 'wifi_0/5', band: '5GHz' }], note: 'Dual band, dual VLAN' },
  { id: 'zte_f660', label: 'ZTE F660 / F663N', vendor: 'ZTE', template: 'zte_single', onuTypeHints: ['F660', 'F663'], snPrefix: 'ZTEG',
    wifi: [{ port: 'wifi_0/1', band: '2.4GHz' }], note: 'Single band' },
  { id: 'huawei_hg8145v5', label: 'Huawei HG8145V5', vendor: 'Huawei', template: 'huawei_full', onuTypeHints: ['HG8145V5', 'HG8145'], snPrefix: 'HWTC',
    wifi: [], note: 'Multi VLAN, WAN DHCP (WiFi lewat ACS)' },
  { id: 'huawei_hg8245h5', label: 'Huawei HG8245H5', vendor: 'Huawei', template: 'huawei_full', onuTypeHints: ['HG8245H5', 'HG8245'], snPrefix: 'HWTC',
    wifi: [], note: 'Multi VLAN, WAN DHCP (WiFi lewat ACS)' },
  { id: 'fh_hg6145f', label: 'Fiberhome HG6145F / HG6243C', vendor: 'Fiberhome', template: 'fiberhome_veip', onuTypeHints: ['HG6145', 'HG6243', 'HG6045'], snPrefix: 'FHTT',
    wifi: [], note: 'VEIP + TR069' },
];

export function pickOnuType(preset: ModemPreset, types: string[]): string | null {
  for (const h of preset.onuTypeHints) {
    const m = types.find(x => x.toLowerCase().includes(h.toLowerCase()));
    if (m) return m;
  }
  return null;
}

export function suggestPreset(sns: string[]): ModemPreset[] {
  if (sns.length === 0) return [];
  const up = sns[0].toUpperCase();
  return MODEM_PRESETS.filter(p => up.startsWith(p.snPrefix));
}
