import { describe, expect, it } from 'vitest';
import { collectOdpGroups, distanceMeters, firstFreePort, formatDistance, viewOdpGroups } from '../lib/ftthTree';
import type { FTTHItem } from '../lib/api';

const port = (id: number, n: number, status = 'available', name = '') =>
  ({ id, odp_id: 0, port_number: n, onu_id: null, status, customer_name: name, customer_phone: '', description: '', onu_name: '' }) as never;
const odp = (id: number, name: string, ports: unknown[], lat: number | null = null, lng: number | null = null) =>
  ({ id, name, latitude: lat, longitude: lng, ports, odps: [] }) as never;

const tree = [{
  name: 'OTB-1', jcs: [],
  odcs: [{ name: 'ODC-A', jcs: [], odps: [
    odp(1, 'ODP-10', [port(11, 2), port(12, 1, 'used', 'Budi')], -6.2, 106.8),
    odp(2, 'ODP-2', [port(21, 1), port(22, 2)], -6.2005, 106.8),
    odp(3, 'ODP-FULL', [port(31, 1, 'used', 'Sari')], -6.2001, 106.8),
  ] }],
}] as unknown as FTTHItem[];

describe('pemilih ODP', () => {
  it('mengelompokkan per ODP dengan jalur, port terurut, dan menyertakan port terisi', () => {
    const g = collectOdpGroups(tree);
    expect(g.map(x => x.name)).toEqual(['ODP-10', 'ODP-2', 'ODP-FULL']);
    expect(g[0].path).toBe('OTB-1 › ODC-A');
    expect(g[0].ports.map(p => p.number)).toEqual([1, 2]);
    expect(g[0].ports[0]).toMatchObject({ free: false, who: 'Budi' });
    expect(g[0].freeCount).toBe(1);
    expect(g[2].freeCount).toBe(0);
  });

  it('port milik ONU ini tetap bisa dipilih saat edit', () => {
    const g = collectOdpGroups(tree, 12);
    expect(g[0].ports.find(p => p.id === 12)).toMatchObject({ current: true });
    expect(g[0].freeCount).toBe(2);
  });

  it('urut alami (ODP-2 sebelum ODP-10), ODP penuh di bawah atau disembunyikan', () => {
    const g = collectOdpGroups(tree);
    expect(viewOdpGroups(g).map(v => v.group.name)).toEqual(['ODP-2', 'ODP-10', 'ODP-FULL']);
    expect(viewOdpGroups(g, { hideFull: true }).map(v => v.group.name)).toEqual(['ODP-2', 'ODP-10']);
  });

  it('mengurutkan dari yang terdekat bila lokasi pelanggan diketahui', () => {
    const g = collectOdpGroups(tree);
    const v = viewOdpGroups(g, { origin: { lat: -6.2, lng: 106.8 } });
    expect(v[0].group.name).toBe('ODP-10');              // jarak 0
    expect(v[0].distance).toBe(0);
    expect(v.at(-1)!.group.name).toBe('ODP-FULL');       // penuh tetap terakhir
  });

  it('mencari berdasarkan nama ODP atau jalur', () => {
    const g = collectOdpGroups(tree);
    expect(viewOdpGroups(g, { query: 'full' }).map(v => v.group.name)).toEqual(['ODP-FULL']);
    expect(viewOdpGroups(g, { query: 'odc-a' })).toHaveLength(3);
  });

  it('port kosong pertama dan format jarak', () => {
    const g = collectOdpGroups(tree);
    expect(firstFreePort(g[0])?.number).toBe(2);
    expect(firstFreePort(g[2])).toBeUndefined();
    expect(formatDistance(84)).toBe('80 m');
    expect(formatDistance(1520)).toBe('1.5 km');
    expect(Math.round(distanceMeters({ lat: 0, lng: 0 }, { lat: 0, lng: 0.01 }))).toBe(1112);
  });
});
