import type { FTTHItem, FTTHOdcTree, FTTHJcTree, FTTHOdpTree } from './api';

export interface FlatOdpPortOption {
  id: number;
  label: string;
}

/** Walk a /api/ftth/tree response — including any JC (joint closure) hops
 * between OTB/ODC/ODP — and collect every ODP port that's available (or
 * matches `keepPortId`, so an already-assigned port stays selectable when
 * editing that same ONU/ODP). */
export function collectOdpPortOptions(tree: FTTHItem[] | undefined | null, keepPortId?: number | null): FlatOdpPortOption[] {
  const options: FlatOdpPortOption[] = [];

  function visitOdp(odp: FTTHOdpTree) {
    for (const port of odp.ports || []) {
      if (port.status === 'available' || port.id === keepPortId) {
        options.push({ id: port.id, label: `${odp.name} — Port ${port.port_number}` });
      }
    }
  }

  function visitOdc(odc: FTTHOdcTree) {
    for (const odp of odc.odps || []) visitOdp(odp);
    for (const jc of odc.jcs || []) visitJc(jc);
  }

  function visitJc(jc: FTTHJcTree) {
    for (const odc of jc.odcs || []) visitOdc(odc);
    for (const odp of jc.odps || []) visitOdp(odp);
    for (const child of jc.jcs || []) visitJc(child);
  }

  for (const otb of tree || []) {
    for (const odc of otb.odcs || []) visitOdc(odc);
    for (const jc of otb.jcs || []) visitJc(jc);
  }

  return options;
}

// ── Pemilih ODP/port (dikelompokkan per ODP) ────────────────────────────────

export interface OdpPortInfo {
  id: number;
  number: number;
  free: boolean;      // status 'available'
  current: boolean;   // port yang sedang dipakai ONU ini (tetap bisa dipilih saat edit)
  who: string;        // pelanggan/ONU yang memakai port (bila terisi)
}

export interface OdpGroup {
  id: number;
  name: string;
  path: string;       // 'OTB › JC › ODC' — konteks lokasi ODP di jaringan
  lat: number | null;
  lng: number | null;
  ports: OdpPortInfo[];
  freeCount: number;  // port kosong (+ port milik ONU ini)
  total: number;
}

/** Sama seperti collectOdpPortOptions, tetapi dikelompokkan per ODP dan MENYERTAKAN port terisi
 * (tampil nonaktif + siapa pemakainya) supaya orang melihat ODP mana yang masih punya slot. */
export function collectOdpGroups(tree: FTTHItem[] | undefined | null, keepPortId?: number | null): OdpGroup[] {
  const groups: OdpGroup[] = [];

  function visitOdp(odp: FTTHOdpTree, path: string[]) {
    const ports: OdpPortInfo[] = (odp.ports || []).map(p => ({
      id: p.id,
      number: p.port_number,
      free: p.status === 'available',
      current: p.id === keepPortId,
      who: p.status === 'available' ? '' : (p.customer_name || p.onu_name || p.description || ''),
    })).sort((a, b) => a.number - b.number);
    groups.push({
      id: odp.id, name: odp.name, path: path.filter(Boolean).join(' › '),
      lat: odp.latitude ?? null, lng: odp.longitude ?? null,
      ports, freeCount: ports.filter(p => p.free || p.current).length, total: ports.length,
    });
  }
  function visitOdc(odc: FTTHOdcTree, path: string[]) {
    const p = [...path, odc.name];
    for (const odp of odc.odps || []) visitOdp(odp, p);
    for (const jc of odc.jcs || []) visitJc(jc, p);
  }
  function visitJc(jc: FTTHJcTree, path: string[]) {
    const p = [...path, jc.name];
    for (const odc of jc.odcs || []) visitOdc(odc, p);
    for (const odp of jc.odps || []) visitOdp(odp, p);
    for (const child of jc.jcs || []) visitJc(child, p);
  }
  for (const otb of tree || []) {
    for (const odc of otb.odcs || []) visitOdc(odc, [otb.name]);
    for (const jc of otb.jcs || []) visitJc(jc, [otb.name]);
  }
  return groups;
}

/** Jarak (meter) antara dua koordinat — rumus haversine. */
export function distanceMeters(a: { lat: number; lng: number }, b: { lat: number; lng: number }): number {
  const R = 6371000, rad = Math.PI / 180;
  const dLat = (b.lat - a.lat) * rad, dLng = (b.lng - a.lng) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(h)));
}

export interface OdpGroupView { group: OdpGroup; distance: number | null }

/** Saring (cari nama ODP / jalur) lalu urutkan: terdekat dari `origin` bila ada, kalau tidak urut nama
 * (alami: ODP-2 sebelum ODP-10). ODP yang tak punya slot kosong selalu di bawah (atau disembunyikan). */
export function viewOdpGroups(
  groups: OdpGroup[],
  opts: { query?: string; hideFull?: boolean; origin?: { lat: number; lng: number } | null } = {},
): OdpGroupView[] {
  const q = (opts.query || '').trim().toLowerCase();
  const views = groups
    .filter(g => !q || g.name.toLowerCase().includes(q) || g.path.toLowerCase().includes(q))
    .filter(g => !opts.hideFull || g.freeCount > 0)
    .map(g => ({
      group: g,
      distance: opts.origin && g.lat != null && g.lng != null ? distanceMeters(opts.origin, { lat: g.lat, lng: g.lng }) : null,
    }));
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
  return views.sort((a, b) => {
    const fa = a.group.freeCount > 0 ? 0 : 1, fb = b.group.freeCount > 0 ? 0 : 1;
    if (fa !== fb) return fa - fb;
    if (a.distance != null && b.distance != null && a.distance !== b.distance) return a.distance - b.distance;
    if (a.distance != null && b.distance == null) return -1;
    if (a.distance == null && b.distance != null) return 1;
    return collator.compare(a.group.name, b.group.name);
  });
}

/** Port kosong pertama (nomor terkecil) di satu ODP, atau undefined bila penuh. */
export function firstFreePort(group: OdpGroup): OdpPortInfo | undefined {
  return group.ports.find(p => p.free);
}

export function formatDistance(m: number): string {
  return m < 1000 ? `${Math.round(m / 10) * 10} m` : `${(m / 1000).toFixed(1)} km`;
}
