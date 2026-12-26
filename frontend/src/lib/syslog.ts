/** Rentang waktu (detik) untuk pencarian Log Router. */
export const RANGES: Record<string, number> = { '1h': 3600, '6h': 21600, '24h': 86400, '7d': 604800, '30d': 2592000 };

export function rangeBounds(range: string, date: string, now = Date.now()): { from?: number; to?: number } {
  if (range === 'date') {
    if (!date) return {};
    // tanpa akhiran zona = waktu lokal browser, sama dengan yang ditampilkan
    const from = Math.floor(new Date(`${date}T00:00:00`).getTime() / 1000);
    return { from, to: from + 86399 };
  }
  return { from: Math.floor(now / 1000) - (RANGES[range] ?? RANGES['24h']) };
}

export function severityTone(severity: number): string {
  if (severity <= 3) return 'border-l-danger';
  if (severity === 4) return 'border-l-warning';
  return 'border-l-transparent';
}

/**
 * Perintah RouterOS. `critical,!error` mencegah pesan "system,error,critical" terkirim dua kali;
 * `!firewall` membuang log firewall yang sangat deras.
 */
export function mikrotikCommands(ip: string, port: number): string {
  const remote = /^[0-9a-fA-F.:]+$/.test(ip) ? ip : 'IP-SERVER-NMS';
  return [
    `/system logging action add name=salfanet target=remote remote=${remote} remote-port=${port}`,
    '/system logging add topics=info,!firewall action=salfanet',
    '/system logging add topics=warning,!firewall action=salfanet',
    '/system logging add topics=error action=salfanet',
    '/system logging add topics=critical,!error action=salfanet',
  ].join('\n');
}
