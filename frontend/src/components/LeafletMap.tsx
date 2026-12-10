import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Maximize2, Minimize2 } from 'lucide-react';
import { api } from '../lib/api';
import { toast } from './Toast';
import { useTranslation } from 'react-i18next';
import i18n from '../i18n';
import { cn } from '../lib/utils';
import { escapeHtml as esc } from '../lib/html';

// Standard OpenStreetMap tiles — free, no API key. CartoDB's free dark basemap
// (formerly used here) started requiring a registered API key; this avoids that
// dependency entirely. Dark look comes from a CSS invert filter (.map-tiles-dark
// in index.css) applied only to this tile layer's own pane, not to markers/popups.
const TILE_URL = 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png';
// Citra satelit Esri World Imagery — gratis tanpa API key; dipakai tanpa filter gelap.
const SAT_URL = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
const SAT_ATTR = 'Tiles © Esri — Maxar, Earthstar Geographics';
type BaseMap = 'osm' | 'sat' | 'hybrid' | 'gmap' | 'gsat' | 'ghybrid';
const GOOGLE_BASES: BaseMap[] = ['gmap', 'gsat', 'ghybrid'];
const isGoogle = (b: BaseMap) => GOOGLE_BASES.includes(b);
const BASE_KEYS: BaseMap[] = ['osm', 'sat', 'hybrid', 'gmap', 'gsat', 'ghybrid'];
function readBaseMap(): BaseMap { try { const v = localStorage.getItem('ftth-basemap') as BaseMap | null; return v && BASE_KEYS.includes(v) ? v : 'osm'; } catch { return 'osm'; } }
const BASE_LABEL: Record<BaseMap, string> = { osm: 'cmp_map.baseStreet', sat: 'cmp_map.baseSatellite', hybrid: 'cmp_map.baseHybrid', gmap: 'cmp_map.baseGMap', gsat: 'cmp_map.baseGSat', ghybrid: 'cmp_map.baseGHybrid' };

/** Google Map Tiles API (resmi, butuh API key + penagihan): buat sesi lalu pakai ubin 2D. */
/* eslint-disable-next-line @typescript-eslint/no-explicit-any */
async function makeGoogleBase(L: any, b: BaseMap, key: string) {
  const body: Record<string, unknown> = { mapType: b === 'gmap' ? 'roadmap' : 'satellite', language: 'id-ID', region: 'ID' };
  if (b === 'ghybrid') body.layerTypes = ['layerRoadmap'];
  const res = await fetch(`https://tile.googleapis.com/v1/createSession?key=${encodeURIComponent(key)}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.session) throw new Error(data?.error?.message || `Google Maps HTTP ${res.status}`);
  return L.layerGroup([L.tileLayer(`https://tile.googleapis.com/v1/2dtiles/{z}/{x}/{y}?session=${data.session}&key=${encodeURIComponent(key)}`,
    { maxZoom: 22, tileSize: 256, attribution: 'Map data © Google' })]);
}
// Hybrid: citra satelit + jalan + nama tempat (Esri Reference), mirip Google Earth/Hybrid; tanpa API key.
const ROADS_URL = 'https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Transportation/MapServer/tile/{z}/{y}/{x}';
const PLACES_URL = 'https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}';
/* eslint-disable @typescript-eslint/no-explicit-any */
function makeBase(L: any, b: BaseMap) {
  if (isGoogle(b)) b = 'osm';   // placeholder sampai sesi Google siap
  const sat = () => L.tileLayer(SAT_URL, { attribution: SAT_ATTR, maxZoom: 21, maxNativeZoom: 18 });
  if (b === 'osm') return L.layerGroup([L.tileLayer(TILE_URL, { attribution: '© OpenStreetMap contributors', maxZoom: 21, maxNativeZoom: 19, className: 'map-tiles-dark' })]);
  if (b === 'sat') return L.layerGroup([sat()]);
  return L.layerGroup([sat(),
    L.tileLayer(ROADS_URL, { maxZoom: 21, maxNativeZoom: 18, opacity: 0.9 }),
    L.tileLayer(PLACES_URL, { maxZoom: 21, maxNativeZoom: 18 })]);
}
/* eslint-enable @typescript-eslint/no-explicit-any */

/**
 * LeafletMap — reusable interactive Leaflet map component.
 * Dynamically loads Leaflet CSS + JS from CDN.
 *
 * Props:
 *  - markers: Array<{ type, id, name, lat, lng, status?, ... }>
 *  - lines: Array<{ from_lat, from_lng, to_lat, to_lng, from_type, to_type, label }>
 *  - height: CSS height string (default '500px')
 *  - onMarkerClick?: (marker) => void
 *  - autoFit?: boolean — auto-fit bounds to markers (default true)
 *  - refreshKey?: string — when changed, re-render markers/lines (for realtime updates)
 */
export interface MapMarker {
  type: string;
  id: number;
  name: string;
  lat: number;
  lng: number;
  status?: string;
  serial?: string;
  olt_name?: string;
  onu_id_str?: string;
  rx_power?: number | null;
  tx_power?: number | null;
  onu_rx_power?: number | null;
  // Infrastructure fields (OTB/ODC/ODP/JC)
  subtype?: string;
  model?: string;
  location?: string;
  description?: string;
  splitter_model?: string;
  total_cores?: number;
  used_cores?: number;
  total_ports?: number;
  used_ports?: number;
  feed_source?: string;
  parent_name?: string;
  odc_core_number?: number | null;
  splice_count?: number;
  parent_type?: string;
  pon_port?: string;
  // ONU customer fields
  distance?: number | null;
  pppoe?: string;
  actual_type?: string;
  technician?: string;
  odp_name?: string;
  odp_port?: number;
  customer_name?: string;
  customer_phone?: string;
  // Live link-state (PPPoE session + ping, polled from Mikrotik)
  link_state?: 'ok' | 'slow' | 'down' | 'no_session' | 'unknown';
  pppoe_ip?: string;
  rtt_ms?: number | null;
  loss_pct?: number | null;
  session_uptime?: string;
  link_checked_at?: string | null;
  [key: string]: unknown;
}

export interface MapLine {
  from_lat: number;
  from_lng: number;
  to_lat: number;
  to_lng: number;
  from_type: string;
  to_type: string;
  from_id?: number;
  to_id?: number;
  label: string;
  // Live service link-state (only present on →ONU lines)
  link_state?: 'ok' | 'slow' | 'down' | 'no_session' | 'unknown';
  pppoe_ip?: string;
  rtt_ms?: number | null;
  loss_pct?: number | null;
  session_uptime?: string;
  link_checked_at?: string | null;
}

// ODP→ONU line appearance by live link-state (PPPoE session + ping)
// label = kunci terjemahan; diterjemahkan dengan i18n.t() saat dipakai (popup HTML)
const LINK_LINE_STYLE: Record<string, { color: string; dash?: string; label: string }> = {
  ok: { color: '#10b981', label: 'cmp_map.linkOkFull' },
  slow: { color: '#f59e0b', label: 'cmp_map.linkSlowFull' },
  down: { color: '#ef4444', label: 'cmp_map.linkDownFull' },
  no_session: { color: '#64748b', dash: '4 3', label: 'cmp_map.noPppoe' },
  unknown: { color: '#06b6d4', dash: '4 3', label: 'cmp_map.notChecked' },
};

function onuLineStyle(line: MapLine) {
  const st = LINK_LINE_STYLE[line.link_state || 'unknown'] || LINK_LINE_STYLE.unknown;
  return { color: st.color, weight: 2, opacity: 0.85, dashArray: st.dash };
}


// Jarak great-circle (haversine) dalam meter
function haversineM(a: [number, number], b: [number, number]): number {
  const R = 6371008.8;
  const rad = (d: number) => (d * Math.PI) / 180;
  const dLat = rad(b[0] - a[0]);
  const dLng = rad(b[1] - a[1]);
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a[0])) * Math.cos(rad(b[0])) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(h)));
}
function pathLengthM(pts: [number, number][]): number {
  let t = 0;
  for (let i = 1; i < pts.length; i++) t += haversineM(pts[i - 1], pts[i]);
  return t;
}
function fmtDist(m: number): string {
  return m < 1000 ? `${Math.round(m)} m` : `${(m / 1000).toFixed(m < 10000 ? 2 : 1)} km`;
}
const escHtml = (x: string) => x.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
const lineEndName = (ms: MapMarker[], type: string, id?: number) =>
  ms.find(m => m.type === type && m.id === id)?.name || (id ? `${type.toUpperCase()} #${id}` : '—');

let leafletLoaded = false;
let leafletLoading: Promise<void> | null = null;

function loadLeaflet(): Promise<void> {
  if (leafletLoaded) return Promise.resolve();
  if (leafletLoading) return leafletLoading;

  leafletLoading = new Promise<void>((resolve, reject) => {
    // Load CSS
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.css';
    document.head.appendChild(link);

    // Load MarkerCluster CSS
    const link2 = document.createElement('link');
    link2.rel = 'stylesheet';
    link2.href = 'https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.css';
    document.head.appendChild(link2);

    const link3 = document.createElement('link');
    link3.rel = 'stylesheet';
    link3.href = 'https://unpkg.com/leaflet.markercluster@1.5.3/dist/MarkerCluster.Default.css';
    document.head.appendChild(link3);

    // Load JS
    const script = document.createElement('script');
    script.src = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js';
    script.onload = () => {
      // Load MarkerCluster plugin after Leaflet loads
      const script2 = document.createElement('script');
      script2.src = 'https://unpkg.com/leaflet.markercluster@1.5.3/dist/leaflet.markercluster.js';
      script2.onload = () => { leafletLoaded = true; resolve(); };
      script2.onerror = () => { leafletLoaded = true; resolve(); }; // Continue without clustering
      document.head.appendChild(script2);
    };
    script.onerror = () => reject(new Error('Failed to load Leaflet'));
    document.head.appendChild(script);
  });

  return leafletLoading;
}

const MARKER_COLORS: Record<string, string> = {
  otb: '#3b82f6',
  jc: '#a855f7',
  odc: '#f59e0b',
  odp: '#22c55e',
  onu: '#06b6d4',
};

const MARKER_LABELS: Record<string, string> = {
  otb: 'OTB/ODF',
  jc: 'JC',
  odc: 'ODC',
  odp: 'ODP',
  onu: 'ONU',
};

const ONU_STATUS_COLORS: Record<string, string> = {
  online: '#22c55e',
  offline: '#64748b',
  los: '#ef4444',
  dyinggasp: '#f59e0b',
  unregister: '#e2e8f0',
};

function getMarkerColor(marker: MapMarker): string {
  if (marker.type === 'onu') {
    return ONU_STATUS_COLORS[(marker.status || 'offline').toLowerCase()] || '#64748b';
  }
  return MARKER_COLORS[marker.type] || '#64748b';
}

function createDivIcon(color: string, type: string): HTMLElement {
  const div = document.createElement('div');
  div.className = 'custom-map-marker';
  div.style.cssText = `
    width: 14px; height: 14px; border-radius: 50%;
    background: ${color}; border: 2px solid white;
    box-shadow: 0 0 4px rgba(0,0,0,0.4);
    cursor: pointer;
  `;

  if (type === 'onu') {
    div.style.width = '10px';
    div.style.height = '10px';
    div.style.borderRadius = '50';
  }

  return div;
}

// ─── Rich popup builder — type-specific sections for each FTTH element ───
function popupRow(label: string, value: unknown, opts?: { color?: string; bold?: boolean }): string {
  const v = value == null || value === '' ? '' : String(value);
  if (!v) return '';
  const color = opts?.color ? `color:${opts.color};` : '';
  const bold = opts?.bold ? 'font-weight:600;' : '';
  return `<div style="display:flex;justify-content:space-between;gap:8px;padding:1px 0;${color}${bold}"><span style="color:var(--text-3);flex-shrink:0">${label}</span><span style="text-align:right">${esc(v)}</span></div>`;
}

function popupSection(title: string, rows: string[]): string {
  const visible = rows.filter(r => r);
  if (visible.length === 0) return '';
  return `<div style="margin-top:4px;padding-top:4px;border-top:1px solid rgba(128,128,128,0.2)"><div style="font-size:11px;text-transform:uppercase;color:var(--text-3);letter-spacing:0.5px;margin-bottom:2px">${title}</div>${visible.join('')}</div>`;
}

function buildPopupHtml(m: MapMarker): string {
  const typeLabel = MARKER_LABELS[m.type] || m.type;
  const statusColor = m.status ? (ONU_STATUS_COLORS[m.status.toLowerCase()] || '#64748b') : '';
  let html = `<div style="font-size:12px;min-width:200px;max-width:280px">`;
  // Header
  html += `<div style="display:flex;align-items:center;gap:6px;margin-bottom:4px">`;
  html += `<div style="width:10px;height:10px;border-radius:50%;background:${getMarkerColor(m)};flex-shrink:0"></div>`;
  html += `<strong style="font-size:13px">${esc(m.name)}</strong>`;
  html += `</div>`;
  html += `<div style="font-size:11px;color:var(--text-3);margin-bottom:2px">${typeLabel}`;
  if (m.subtype) html += ` · ${esc(String(m.subtype).toUpperCase())}`;
  if (m.status) html += ` · <span style="color:${statusColor};font-weight:600">● ${esc(m.status)}</span>`;
  html += `</div>`;

  if (m.type === 'onu') {
    // ONU / Customer popup
    const optical: string[] = [
      popupRow('OLT RX', m.rx_power != null ? `${m.rx_power} dBm` : '', { color: 'var(--text-2)' }),
      popupRow('ONU RX', m.onu_rx_power != null ? `${m.onu_rx_power} dBm` : '', { color: 'var(--text-2)' }),
      popupRow('ONU TX', m.tx_power != null ? `${m.tx_power} dBm` : '', { color: 'var(--text-2)' }),
      popupRow('Distance', m.distance != null ? `${m.distance} m` : '', { color: 'var(--text-2)' }),
    ];
    const identity: string[] = [
      popupRow('Serial', m.serial),
      popupRow('OLT', m.olt_name),
      popupRow('Port', m.onu_id_str),
      popupRow('Model', m.actual_type),
    ];
    const customer: string[] = [
      popupRow('Customer', m.customer_name, { bold: true }),
      popupRow('Phone', m.customer_phone),
      popupRow('ODP', m.odp_name),
      popupRow('ODP Port', m.odp_port ? `Port ${m.odp_port}` : ''),
      popupRow('PPPoE', m.pppoe),
      popupRow('Technician', m.technician),
      popupRow('Description', m.description),
    ];
    html += popupSection('Optical', optical);
    html += popupSection('Identity', identity);
    html += popupSection('Customer', customer);
    if (m.link_state) {
      const stMeta = LINK_LINE_STYLE[m.link_state] || LINK_LINE_STYLE.unknown;
      const service: string[] = [
        popupRow('Link', i18n.t(stMeta.label), { color: stMeta.color, bold: true }),
        popupRow('IP', m.pppoe_ip),
        popupRow('Session', m.session_uptime),
        popupRow('RTT', m.rtt_ms != null ? `${m.rtt_ms} ms` : ''),
        popupRow('Loss', m.loss_pct != null ? `${m.loss_pct}%` : ''),
        popupRow('Checked', m.link_checked_at ? new Date(m.link_checked_at).toLocaleTimeString() : ''),
      ];
      html += popupSection('Service (PPPoE)', service);
    }
    if (m.pppoe) {
      html += `<div style="margin-top:6px">`
        + `<button type="button" class="onu-ping-now" data-onu-id="${m.id}" style="width:100%;padding:4px 8px;font-size:11px;font-weight:600;border-radius:6px;border:1px solid rgba(6,182,212,.45);background:rgba(6,182,212,.12);color:#06b6d4;cursor:pointer">Ping client</button>`
        + `<div class="onu-ping-result" style="margin-top:3px;font-size:11px;color:var(--text-3)"></div>`
        + `</div>`;
    }
  } else if (m.type === 'otb') {
    const util = m.total_cores && m.total_cores > 0 ? `${m.used_cores ?? 0}/${m.total_cores} cores` : '';
    const infra: string[] = [
      popupRow('OLT', m.olt_name),
      popupRow('PON Port', m.pon_port),
      popupRow('Model', m.model),
      popupRow('Location', m.location),
      popupRow('Cores', util, { color: 'var(--text-2)', bold: true }),
    ];
    html += popupSection('Details', infra);
    if (m.description) html += popupSection('Notes', [popupRow('', m.description)]);
  } else if (m.type === 'odc') {
    const util = m.total_cores && m.total_cores > 0 ? `${m.used_cores ?? 0}/${m.total_cores} cores` : '';
    const feedLabel = m.feed_source === 'jc' ? 'From JC' : 'From OTB';
    const coreLabel = m.odc_core_number ? `Core ${m.odc_core_number}` : '';
    const infra: string[] = [
      popupRow(feedLabel, m.parent_name),
      popupRow('Core', coreLabel),
      popupRow('Splitter', m.splitter_model),
      popupRow('Model', m.model),
      popupRow('Location', m.location),
      popupRow('Cores', util, { color: 'var(--text-2)', bold: true }),
    ];
    html += popupSection('Details', infra);
    if (m.description) html += popupSection('Notes', [popupRow('', m.description)]);
  } else if (m.type === 'odp') {
    const util = m.total_ports && m.total_ports > 0 ? `${m.used_ports ?? 0}/${m.total_ports} ports` : '';
    const feedLabel = m.feed_source === 'jc' ? 'From JC' : m.feed_source === 'odp' ? 'From ODP' : 'From ODC';
    const infra: string[] = [
      popupRow(feedLabel, m.parent_name),
      popupRow('Splitter', m.splitter_model),
      popupRow('Model', m.model),
      popupRow('Location', m.location),
      popupRow('Ports', util, { color: 'var(--text-2)', bold: true }),
    ];
    html += popupSection('Details', infra);
    if (m.description) html += popupSection('Notes', [popupRow('', m.description)]);
  } else if (m.type === 'jc') {
    const infra: string[] = [
      popupRow('Type', m.subtype ? String(m.subtype).toUpperCase() : ''),
      popupRow('From', m.parent_name ? `${esc(m.parent_type || '').toUpperCase()}: ${m.parent_name}` : ''),
      popupRow('Splices', m.splice_count != null ? m.splice_count : ''),
      popupRow('Cores', m.total_cores),
      popupRow('Location', m.location),
    ];
    html += popupSection('Details', infra);
    if (m.description) html += popupSection('Notes', [popupRow('', m.description)]);
  }

  // Coordinates footer
  html += `<div style="margin-top:4px;padding-top:3px;border-top:1px solid rgba(128,128,128,0.15);font-size:11px;color:var(--text-3)">${m.lat.toFixed(5)}, ${m.lng.toFixed(5)}</div>`;
  html += `</div>`;
  return html;
}

export function LeafletMap({
  markers,
  lines,
  fiberPaths = [],
  height = '500px',
  onMarkerClick,
  onSetupGoogle,
  onPathSave,
  onPathDelete,
  onPathCreate,
  autoFit = true,
  refreshKey,
  drawMode = false,
  onDrawComplete,
  outages = [],
}: {
  markers: MapMarker[];
  lines: MapLine[];
  fiberPaths?: Array<{ id: number; from_type: string; from_id: number; to_type: string; to_id: number; coordinates: [number, number][]; path_type: string }>;
  /** Bila diisi, popup jalur kabel menampilkan tombol Edit jalur (geser/tambah/hapus titik) */
  onPathSave?: (id: number, coords: [number, number][]) => Promise<void> | void;
  onPathDelete?: (id: number) => Promise<void> | void;
  /** Simpan garis lurus yang diedit sebagai jalur kabel baru */
  onPathCreate?: (line: MapLine, coords: [number, number][]) => Promise<void> | void;
  height?: string;
  onMarkerClick?: (marker: MapMarker) => void;
  /** Bila diisi dan belum ada API key Google, tampil tombol pintasan untuk mengaturnya. */
  onSetupGoogle?: () => void;
  autoFit?: boolean;
  refreshKey?: string;
  drawMode?: boolean;
  onDrawComplete?: (coords: [number, number][]) => void;
  /** Fase 5: titik gangguan aktif (insiden) digambar sebagai lingkaran merah/kuning */
  outages?: Array<{ id: number; lat: number; lng: number; label: string; cause: string; affected: number }>;
}) {
  const { t } = useTranslation();
  const outageRef = useRef<any>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<any>(null);
  const tileLayerRef = useRef<any>(null);
  const [hiddenTypes, setHiddenTypes] = useState<Set<string>>(new Set());
  const [fullscreen, setFullscreen] = useState(false);
  const [baseMap, setBaseMap] = useState<BaseMap>(readBaseMap);
  const { data: mapCfg } = useQuery({ queryKey: ['ftth-map-config'], queryFn: api.ftthMapConfig, staleTime: 5 * 60_000 });
  const gKey = mapCfg?.google ? mapCfg.google_key : '';
  const pickBase = (b: BaseMap) => { setBaseMap(b); try { localStorage.setItem('ftth-basemap', b); } catch { /* abaikan */ } };
  const toggleType = (k: string) => setHiddenTypes(prev => { const n = new Set(prev); if (n.has(k)) n.delete(k); else n.add(k); return n; });
  const layerRef = useRef<any>(null);
  const clusterRef = useRef<any>(null);
  const highlightRef = useRef<any>(null);
  const pathLayerRef = useRef<any>(null);
  const drawLayerRef = useRef<any>(null);
  const drawPointsRef = useRef<[number, number][]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedMarker, setSelectedMarker] = useState<MapMarker | null>(null);
  const [drawPoints, setDrawPoints] = useState<[number, number][]>([]);
  // Edit jalur kabel yang sudah ada
  const [editId, setEditId] = useState<number | null>(null);
  const [editInfo, setEditInfo] = useState<{ n: number; m: number; dirty: boolean }>({ n: 0, m: 0, dirty: false });
  const [editSaving, setEditSaving] = useState(false);
  const editPtsRef = useRef<[number, number][]>([]);
  const editOrigRef = useRef<[number, number][]>([]);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const editLayerRef = useRef<any>(null);
  const editRedrawRef = useRef<(() => void) | null>(null);
  const editLineRef = useRef<MapLine | null>(null);
  const cbRef = useRef({ onPathSave, onPathDelete, onPathCreate });
  useEffect(() => { cbRef.current = { onPathSave, onPathDelete, onPathCreate }; });

  // Load Leaflet
  useEffect(() => {
    loadLeaflet().then(() => setLoaded(true)).catch(e => setError(e.message));
  }, []);

  // Initialize map
  useEffect(() => {
    if (!loaded || !containerRef.current || mapRef.current) return;
    const L = (window as any).L;

    mapRef.current = L.map(containerRef.current, {
      center: [-2.5, 118],
      zoom: 5,
      scrollWheelZoom: true,
      maxZoom: 21,          // boleh zoom melewati resolusi ubin (ubin diperbesar, bukan kosong)
      zoomSnap: 0.5,
      zoomDelta: 1,
      wheelPxPerZoomLevel: 90,
    });

    tileLayerRef.current = makeBase(L, baseMap).addTo(mapRef.current);

    // Label jarak garis hanya tampil saat zoom >= 15 agar peta tidak penuh
    const syncDistLabels = () => {
      const el = mapRef.current?.getContainer?.();
      if (!el) return;
      const z = mapRef.current.getZoom();
      el.classList.toggle('show-mk-label', z >= 14);
      el.classList.toggle('show-mk-label-onu', z >= 17);
    };
    mapRef.current.on('zoomend', syncDistLabels);
    syncDistLabels();

    layerRef.current = L.layerGroup().addTo(mapRef.current);
    highlightRef.current = L.layerGroup().addTo(mapRef.current);
    pathLayerRef.current = L.layerGroup().addTo(mapRef.current);
    drawLayerRef.current = L.layerGroup().addTo(mapRef.current);
    editLayerRef.current = L.layerGroup().addTo(mapRef.current);
    outageRef.current = L.layerGroup().addTo(mapRef.current);

    // Initialize marker cluster if plugin is available
    if (L.markerClusterGroup) {
      clusterRef.current = L.markerClusterGroup({
        maxClusterRadius: 50,
        spiderfyOnMaxZoom: true,
        showCoverageOnHover: false,
      });
      mapRef.current.addLayer(clusterRef.current);
    }

    return () => {
      if (mapRef.current) {
        mapRef.current.remove();
        mapRef.current = null;
        layerRef.current = null;
        clusterRef.current = null;
        highlightRef.current = null;
        pathLayerRef.current = null;
        drawLayerRef.current = null;
        editLayerRef.current = null;
        outageRef.current = null;
      }
    };
  }, [loaded]);

  // Fase 5: lapisan gangguan aktif
  const outageKey = JSON.stringify(outages.map(o => [o.id, o.affected, o.cause]));
  useEffect(() => {
    if (!loaded || !outageRef.current) return;
    const L = (window as any).L;
    outageRef.current.clearLayers();
    for (const o of outages) {
      if (o.lat == null || o.lng == null) continue;
      const color = o.cause === 'power' ? '#f59e0b' : '#ef4444';
      L.circle([o.lat, o.lng], { radius: 120, color, weight: 2, fillColor: color, fillOpacity: 0.18, className: 'outage-pulse' })
        .addTo(outageRef.current);
      const esc = (x: string) => x.replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c] as string));
      L.circleMarker([o.lat, o.lng], { radius: 9, color: '#fff', weight: 2, fillColor: color, fillOpacity: 1 })
        .bindPopup(`<b>${esc(o.label)}</b><br/>${esc(i18n.t('cmp_map.outageAffected', { n: o.affected }))}<br/><a href="/dashboard/incidents/${o.id}">${esc(i18n.t('cmp_map.outageOpen'))}</a>`)
        .addTo(outageRef.current);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, outageKey]);

  // Highlight full path for a marker (BFS along connected lines)
  function highlightPath(marker: MapMarker, lines: MapLine[]) {
    if (!highlightRef.current || !layerRef.current) return;
    const L = (window as any).L;
    highlightRef.current.clearLayers();

    const startKey = `${marker.type}:${marker.id}`;
    const visited = new Set<string>([startKey]);
    const queue = [startKey];
    const highlightedLines: MapLine[] = [];

    while (queue.length > 0) {
      const key = queue.shift()!;
      for (const line of lines) {
        const fromKey = line.from_id != null ? `${line.from_type}:${line.from_id}` : '';
        const toKey = line.to_id != null ? `${line.to_type}:${line.to_id}` : '';
        if (fromKey === key && !visited.has(toKey)) {
          visited.add(toKey);
          queue.push(toKey);
          highlightedLines.push(line);
        } else if (toKey === key && !visited.has(fromKey)) {
          visited.add(fromKey);
          queue.push(fromKey);
          highlightedLines.push(line);
        } else if (fromKey === key || toKey === key) {
          // Already visited neighbor but this line is part of the path
          if (!highlightedLines.includes(line)) highlightedLines.push(line);
        }
      }
    }

    // Draw highlighted lines on top
    for (const line of highlightedLines) {
      L.polyline(
        [[line.from_lat, line.from_lng], [line.to_lat, line.to_lng]],
        { color: '#fbbf24', weight: 4, opacity: 0.9 }
      ).addTo(highlightRef.current);
    }
  }

  // Update markers + lines when data changes
  useEffect(() => {
    if (!loaded || !mapRef.current || !layerRef.current) return;
    const L = (window as any).L;
    const layer = layerRef.current;
    layer.clearLayers();
    if (clusterRef.current) clusterRef.current.clearLayers();
    if (highlightRef.current) highlightRef.current.clearLayers();

    // Draw lines (base layer, dimmed) — ONU-facing lines get live link-state colours
    for (const line of lines) {
      const isOnuLine = line.to_type === 'onu';
      const style = isOnuLine
        ? onuLineStyle(line)
        : { color: '#64748b', weight: 2, opacity: 0.5, dashArray: '4 3' };
      const pl = L.polyline(
        [[line.from_lat, line.from_lng], [line.to_lat, line.to_lng]],
        style
      );
      const distM = haversineM([line.from_lat, line.from_lng], [line.to_lat, line.to_lng]);
      const rows: string[] = [
        `<div class="ln-row"><span>${esc(i18n.t('cmp_map.lineFrom'))}</span><b>${esc(lineEndName(markers, line.from_type, line.from_id))}</b></div>`,
        `<div class="ln-row"><span>${esc(i18n.t('cmp_map.lineTo'))}</span><b>${esc(lineEndName(markers, line.to_type, line.to_id))}</b></div>`,
        `<div class="ln-row"><span>${esc(i18n.t('cmp_map.lineDistance'))}</span><b>${esc(fmtDist(distM))}</b></div>`,
      ];
      if (line.label) rows.push(`<div class="ln-row"><span>${esc(i18n.t('cmp_map.lineInfo'))}</span><b>${esc(line.label)}</b></div>`);
      if (isOnuLine) {
        const st = LINK_LINE_STYLE[line.link_state || 'unknown'] || LINK_LINE_STYLE.unknown;
        rows.push(`<div class="ln-row"><span>${esc(i18n.t('cmp_map.lineStatus'))}</span><b>${esc(i18n.t(st.label))}</b></div>`);
        const extra: [string, string][] = [
          ['IP', line.pppoe_ip || ''],
          ['RTT', line.rtt_ms != null ? `${line.rtt_ms} ms` : ''],
          ['Loss', line.loss_pct != null ? `${line.loss_pct}%` : ''],
          ['Uptime', line.session_uptime || ''],
        ];
        for (const [k, v] of extra) if (v) rows.push(`<div class="ln-row"><span>${k}</span><b>${esc(v)}</b></div>`);
      }
      const canBend = !isOnuLine && !!cbRef.current.onPathCreate;
      pl.bindPopup(
        `<div class="ln-pop"><div class="ln-title">${esc(i18n.t('cmp_map.lineTitle'))}</div>${rows.join('')}` +
        (canBend ? `<div class="ln-actions"><button type="button" data-act="bend">${esc(i18n.t('cmp_map.lineBend'))}</button></div>` : '') +
        `</div>`,
        { maxWidth: 280 }
      );
      if (canBend) {
        pl.on('popupopen', () => {
          const root: HTMLElement | undefined = pl.getPopup()?.getElement?.();
          root?.querySelector('[data-act="bend"]')?.addEventListener('click', () => {
            pl.closePopup();
            const a: [number, number] = [line.from_lat, line.from_lng];
            const b: [number, number] = [line.to_lat, line.to_lng];
            const n = 5; // 4 titik antara agar langsung bisa dibelokkan
            const pts: [number, number][] = [];
            for (let i = 0; i <= n; i++) pts.push([a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n]);
            editLineRef.current = line;
            editOrigRef.current = pts.map(c => [c[0], c[1]] as [number, number]);
            editPtsRef.current = pts;
            setEditId(-1);
          });
        });
      }
      pl.addTo(layer);
    }

    // Draw markers — use cluster for ONUs, direct layer for infrastructure
    const validMarkers: MapMarker[] = [];
    for (const m of markers) {
      if (m.lat == null || m.lng == null) continue;
      if (hiddenTypes.has(m.type)) continue;
      validMarkers.push(m);

      const color = getMarkerColor(m);
      const icon = L.divIcon({
        html: createDivIcon(color, m.type).outerHTML,
        className: '',
        iconSize: m.type === 'onu' ? [10, 10] : [14, 14],
        iconAnchor: m.type === 'onu' ? [5, 5] : [7, 7],
      });

      const marker = L.marker([m.lat, m.lng], { icon });
      if (m.name) {
        marker.bindTooltip(escHtml(m.name), {
          permanent: true,
          direction: 'top',
          offset: [0, m.type === 'onu' ? -6 : -8],
          className: m.type === 'onu' ? 'mk-label mk-label-onu' : 'mk-label',
        });
      }

      // Build detailed popup HTML — type-specific sections
      const popupHtml = buildPopupHtml(m);
      marker.bindPopup(popupHtml, { minWidth: 200, maxWidth: 270, keepInView: true, autoPanPadding: [16, 16] });

      // Click: highlight path + notify parent
      marker.on('click', () => {
        setSelectedMarker(m);
        highlightPath(m, lines);
        if (onMarkerClick) onMarkerClick(m);
      });

      // On-demand "Ping client" inside ONU popups — runs a live ping via the
      // Mikrotik (or NMS fallback) so clicking a marker shows actual state now,
      // not the last poller sample. State changes are broadcast over WS and the
      // page refetches, so the line colour updates on its own.
      const wirePingButton = () => {
        const root: HTMLElement | undefined = marker.getPopup()?.getElement?.();
        const btn = root?.querySelector('.onu-ping-now') as HTMLButtonElement | null;
        const out = root?.querySelector('.onu-ping-result') as HTMLElement | null;
        if (!btn || !out || (btn as any).__wired) return;
        (btn as any).__wired = true;
        btn.addEventListener('click', async () => {
          const id = btn.getAttribute('data-onu-id');
          btn.disabled = true;
          btn.textContent = 'Pinging…';
          try {
            const res = await fetch(`/api/onu/${id}/ping`, { method: 'POST', credentials: 'include' });
            const d = await res.json();
            if (d.success && d.ping) {
              const st = LINK_LINE_STYLE[d.state?.link_state || 'unknown'] || LINK_LINE_STYLE.unknown;
              const parts = [
                d.ip ? `IP ${d.ip}` : '',
                d.ping.avg_rtt_ms != null ? `${d.ping.avg_rtt_ms} ms` : '',
                d.ping.loss_pct != null ? `loss ${d.ping.loss_pct}%` : '',
                d.source ? `via ${d.source}` : '',
              ].filter(Boolean).join(' · ');
              out.innerHTML = `<span style="color:${st.color};font-weight:600">${esc(i18n.t(st.label))}</span><br/>${esc(parts)}`;
              if (d.state) {
                m.link_state = d.state.link_state;
                m.rtt_ms = d.state.rtt_ms;
                m.loss_pct = d.state.loss_pct;
                m.link_checked_at = d.state.ping_checked_at || d.state.checked_at;
              }
              window.dispatchEvent(new CustomEvent('onu-link-refresh'));
            } else {
              out.textContent = d.message || 'Ping gagal';
            }
          } catch {
            out.textContent = 'Ping gagal (network error)';
          }
          btn.disabled = false;
          btn.textContent = 'Ping client';
        });
      };
      marker.on('popupopen', wirePingButton);

      // Add ONUs to cluster, infrastructure directly to layer
      if (clusterRef.current && m.type === 'onu') {
        clusterRef.current.addLayer(marker);
      } else {
        marker.addTo(layer);
      }
    }

    // Auto-fit bounds
    if (autoFit && validMarkers.length > 0) {
      const bounds = L.latLngBounds(validMarkers.map(m => [m.lat, m.lng] as [number, number]));
      mapRef.current.fitBounds(bounds, { padding: [40, 40], maxZoom: 16 });
    }
  }, [loaded, markers, lines, refreshKey, onMarkerClick, autoFit, hiddenTypes]);

  // Ganti peta dasar (jalan / satelit)
  const baseSeq = useRef(0);
  const appliedBase = useRef<string>('');
  useEffect(() => {
    if (!loaded || !mapRef.current) return;
    const L = (window as any).L;
    const want = isGoogle(baseMap) && !gKey ? 'osm' : baseMap;
    const id = `${want}|${gKey}`;
    if (appliedBase.current === id) return;
    const seq = ++baseSeq.current;
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const swap = (layer: any) => {
      if (seq !== baseSeq.current || !mapRef.current) return;
      if (tileLayerRef.current) mapRef.current.removeLayer(tileLayerRef.current);
      tileLayerRef.current = layer;
      layer.addTo(mapRef.current);
      layer.eachLayer((l: { bringToBack?: () => void }) => l.bringToBack?.());
      appliedBase.current = id;
    };
    if (isGoogle(want)) {
      makeGoogleBase(L, want, gKey).then(swap).catch((e: Error) => {
        if (seq !== baseSeq.current) return;
        toast.error(`Google Maps: ${e.message}`);
        setBaseMap('osm'); try { localStorage.setItem('ftth-basemap', 'osm'); } catch { /* abaikan */ }
      });
    } else swap(makeBase(L, want));
  }, [loaded, baseMap, gKey]);

  // Layar penuh: ukur ulang peta, Esc untuk keluar
  useEffect(() => {
    const t = setTimeout(() => mapRef.current?.invalidateSize(), 50);
    if (!fullscreen) return () => clearTimeout(t);
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setFullscreen(false); };
    window.addEventListener('keydown', onKey);
    return () => { clearTimeout(t); window.removeEventListener('keydown', onKey); };
  }, [fullscreen]);

  // Render saved fiber paths
  useEffect(() => {
    if (!loaded || !pathLayerRef.current) return;
    const L = (window as any).L;
    pathLayerRef.current.clearLayers();
    for (const path of fiberPaths) {
      if (!path.coordinates || path.coordinates.length < 2) continue;
      if (path.id === editId) continue; // sedang diedit: digambar oleh lapisan edit
      const pl = L.polyline(path.coordinates, {
        color: path.path_type === 'auto' ? '#3b82f6' : '#fbbf24',
        weight: 3,
        opacity: 0.8,
      });
      const len = pathLengthM(path.coordinates);
      const canEditPath = !!cbRef.current.onPathSave;
      pl.bindPopup(
        `<div class="ln-pop"><div class="ln-title">${escHtml(i18n.t('cmp_map.pathTitle'))}</div>` +
        `<div class="ln-row"><span>${escHtml(i18n.t('cmp_map.lineFrom'))}</span><b>${escHtml(lineEndName(markers, path.from_type, path.from_id))}</b></div>` +
        `<div class="ln-row"><span>${escHtml(i18n.t('cmp_map.lineTo'))}</span><b>${escHtml(lineEndName(markers, path.to_type, path.to_id))}</b></div>` +
        `<div class="ln-row"><span>${escHtml(i18n.t('cmp_map.lineDistance'))}</span><b>${escHtml(fmtDist(len))}</b></div>` +
        `<div class="ln-row"><span>${escHtml(i18n.t('cmp_map.pathPoints'))}</span><b>${path.coordinates.length}</b></div>` +
        `<div class="ln-row"><span>${escHtml(i18n.t('cmp_map.pathType'))}</span><b>${escHtml(path.path_type === 'auto' ? i18n.t('cmp_map.pathAuto') : i18n.t('cmp_map.pathManual'))}</b></div>` +
        (canEditPath
          ? `<div class="ln-actions"><button type="button" data-act="edit">${escHtml(i18n.t('cmp_map.pathEdit'))}</button>` +
            (cbRef.current.onPathDelete ? `<button type="button" data-act="del" class="ln-danger">${escHtml(i18n.t('cmp_map.pathDelete'))}</button>` : '') + `</div>`
          : '') +
        `</div>`,
        { maxWidth: 280 }
      );
      if (canEditPath) {
        pl.on('popupopen', () => {
          const root: HTMLElement | undefined = pl.getPopup()?.getElement?.();
          root?.querySelector('[data-act="edit"]')?.addEventListener('click', () => {
            pl.closePopup();
            editOrigRef.current = path.coordinates.map(c => [c[0], c[1]] as [number, number]);
            editPtsRef.current = editOrigRef.current.map(c => [c[0], c[1]] as [number, number]);
            setEditId(path.id);
          });
          root?.querySelector('[data-act="del"]')?.addEventListener('click', () => {
            pl.closePopup();
            void cbRef.current.onPathDelete?.(path.id);
          });
        });
      }
      pl.addTo(pathLayerRef.current);
    }
  }, [loaded, fiberPaths, markers, editId]);

  // Edit jalur kabel: geser titik, klik titik tengah untuk menambah, klik ganda / tekan lama titik untuk menghapus
  useEffect(() => {
    if (!loaded || !mapRef.current || !editLayerRef.current) return;
    const layer = editLayerRef.current;
    layer.clearLayers();
    editRedrawRef.current = null;
    if (editId == null) return;
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const L = (window as any).L;
    const pts = editPtsRef.current;
    const preview = L.polyline(pts, { color: '#f97316', weight: 4, opacity: 0.9 }).addTo(layer);
    const sync = () => {
      const changed = JSON.stringify(pts) !== JSON.stringify(editOrigRef.current);
      setEditInfo({ n: pts.length, m: pathLengthM(pts), dirty: changed });
    };
    const vIcon = L.divIcon({ className: '', html: '<div class="path-vtx"></div>', iconSize: [18, 18], iconAnchor: [9, 9] });
    const mIcon = L.divIcon({ className: '', html: '<div class="path-mid"></div>', iconSize: [14, 14], iconAnchor: [7, 7] });
    const handles = L.layerGroup().addTo(layer);
    const redraw = () => {
      handles.clearLayers();
      preview.setLatLngs(pts);
      pts.forEach((pt, i) => {
        const mk = L.marker(pt, { icon: vIcon, draggable: true, keyboard: false, zIndexOffset: 1000 }).addTo(handles);
        mk.on('drag', (e: { latlng: { lat: number; lng: number } }) => { pts[i] = [e.latlng.lat, e.latlng.lng]; preview.setLatLngs(pts); });
        mk.on('dragend', () => { sync(); redraw(); });
        const remove = () => {
          if (pts.length <= 2) { toast.error(i18n.t('cmp_map.pathMinPoints')); return; }
          pts.splice(i, 1); sync(); redraw();
        };
        mk.on('dblclick', (e: { originalEvent?: Event }) => { L.DomEvent.stop(e.originalEvent as Event); remove(); });
        mk.on('contextmenu', remove);
      });
      for (let i = 0; i < pts.length - 1; i++) {
        const mid: [number, number] = [(pts[i][0] + pts[i + 1][0]) / 2, (pts[i][1] + pts[i + 1][1]) / 2];
        L.marker(mid, { icon: mIcon, keyboard: false }).addTo(handles).on('click', () => { pts.splice(i + 1, 0, mid); sync(); redraw(); });
      }
    };
    editRedrawRef.current = redraw;
    redraw();
    sync();
    // Pastikan seluruh jalur terlihat saat mulai mengedit
    const b = L.latLngBounds(pts);
    if (!mapRef.current.getBounds().contains(b)) mapRef.current.fitBounds(b.pad(0.2), { maxZoom: 19 });
    return () => { layer.clearLayers(); editRedrawRef.current = null; };
  }, [loaded, editId]);

  function cancelEdit() { editPtsRef.current = []; editLineRef.current = null; setEditId(null); }
  // Sisipkan titik di tengah semua segmen sekaligus
  function addMorePoints() {
    const pts = editPtsRef.current;
    const out: [number, number][] = [];
    for (let i = 0; i < pts.length; i++) {
      out.push(pts[i]);
      if (i < pts.length - 1) out.push([(pts[i][0] + pts[i + 1][0]) / 2, (pts[i][1] + pts[i + 1][1]) / 2]);
    }
    pts.splice(0, pts.length, ...out);
    editRedrawRef.current?.();
    setEditInfo({ n: pts.length, m: pathLengthM(pts), dirty: JSON.stringify(pts) !== JSON.stringify(editOrigRef.current) });
  }
  function resetEdit() {
    editPtsRef.current.splice(0, editPtsRef.current.length, ...editOrigRef.current.map(c => [c[0], c[1]] as [number, number]));
    editRedrawRef.current?.();
    setEditInfo({ n: editPtsRef.current.length, m: pathLengthM(editPtsRef.current), dirty: false });
  }
  async function saveEdit() {
    if (editId == null) return;
    const coords = editPtsRef.current.map(c => [c[0], c[1]] as [number, number]);
    setEditSaving(true);
    try {
      if (editLineRef.current) await cbRef.current.onPathCreate?.(editLineRef.current, coords);
      else await cbRef.current.onPathSave?.(editId, coords);
      editLineRef.current = null;
      setEditId(null);
    } catch (e) {
      toast.error((e as Error).message);
    } finally { setEditSaving(false); }
  }

  // Draw mode: click to add waypoints
  useEffect(() => {
    if (!loaded || !mapRef.current || !drawLayerRef.current) return;
    const L = (window as any).L;
    const map = mapRef.current;
    const drawLayer = drawLayerRef.current;

    if (!drawMode) {
      drawLayer.clearLayers();
      drawPointsRef.current = [];
      setDrawPoints([]);
      map.off('click');
      return;
    }

    const handleClick = (e: any) => {
      const latlng = e.latlng;
      drawPointsRef.current.push([latlng.lat, latlng.lng]);
      setDrawPoints([...drawPointsRef.current]);
      drawLayer.clearLayers();
      // Draw polyline so far
      if (drawPointsRef.current.length >= 2) {
        L.polyline(drawPointsRef.current, { color: '#fbbf24', weight: 3, opacity: 0.7, dashArray: '5 5' }).addTo(drawLayer);
      }
      // Draw markers at each point
      for (const [lat, lng] of drawPointsRef.current) {
        L.circleMarker([lat, lng], { radius: 5, color: '#fbbf24', fillColor: '#fbbf24', fillOpacity: 1 }).addTo(drawLayer);
      }
    };

    map.on('click', handleClick);

    return () => {
      map.off('click', handleClick);
    };
  }, [loaded, drawMode]);

  // Save drawn path
  function saveDrawnPath() {
    if (onDrawComplete && drawPointsRef.current.length >= 2) {
      onDrawComplete(drawPointsRef.current);
    }
    drawPointsRef.current = [];
    setDrawPoints([]);
    if (drawLayerRef.current) drawLayerRef.current.clearLayers();
  }

  // Clear drawn path
  function clearDrawnPath() {
    drawPointsRef.current = [];
    setDrawPoints([]);
    if (drawLayerRef.current) drawLayerRef.current.clearLayers();
  }

  if (error) {
    return (
      <div className="surface-card p-8 text-center">
        <p className="text-danger text-sm">Failed to load map: {error}</p>
      </div>
    );
  }

  if (!loaded) {
    return (
      <div className="surface-card p-8 text-center">
        <div className="animate-pulse text-tx3 text-sm">{t('cmp_map.loadingMap')}</div>
      </div>
    );
  }

  return (
    <div className={cn('surface-card p-4', fullscreen && '!fixed inset-0 z-50 !rounded-none overflow-auto bg-bg')}>
      {/* Legend */}
      <div className="flex items-center gap-x-3 gap-y-1 mb-3 flex-wrap">
        {Object.entries(MARKER_LABELS).map(([k, v]) => (
          <button key={k} type="button" aria-pressed={!hiddenTypes.has(k)} onClick={() => toggleType(k)}
            title={hiddenTypes.has(k) ? t('cmp_map.showLayer') : t('cmp_map.hideLayer')}
            className={cn('flex items-center gap-1.5 text-xs rounded px-1 py-0.5 hover:bg-glass', hiddenTypes.has(k) && 'opacity-40')}>
            <div className="w-3 h-3 rounded-full" style={{ background: MARKER_COLORS[k] }} />
            <span className="text-tx3">{v}</span>
          </button>
        ))}
        {/* ONU status legend */}
        <div className="flex items-center gap-1.5 text-xs">
          <div className="w-2.5 h-2.5 rounded-full bg-success" />
          <span className="text-tx3">Online</span>
        </div>
        <div className="flex items-center gap-1.5 text-xs">
          <div className="w-2.5 h-2.5 rounded-full bg-tx3" />
          <span className="text-tx3">Offline</span>
        </div>
        <div className="flex items-center gap-1.5 text-xs">
          <div className="w-2.5 h-2.5 rounded-full bg-danger" />
          <span className="text-tx3">LOS</span>
        </div>
        <div className="flex items-center gap-1.5 text-xs">
          <div className="w-2.5 h-2.5 rounded-full bg-warning" />
          <span className="text-tx3">Dying Gasp</span>
        </div>
        <div className="flex items-center gap-1.5 text-xs">
          <div className="w-2.5 h-2.5 rounded-full" style={{ background: 'var(--color-offline)', border: '1px solid var(--text-3)' }} />
          <span className="text-tx3">{t('cmp_map.unregistered')}</span>
        </div>
        {/* ODP→ONU live link-state legend */}
        <div className="flex items-center gap-1.5 text-xs">
          <div className="w-6 h-0.5 rounded" style={{ background: '#10b981' }} />
          <span className="text-tx3">Link OK</span>
        </div>
        <div className="flex items-center gap-1.5 text-xs">
          <div className="w-6 h-0.5 rounded" style={{ background: '#f59e0b' }} />
          <span className="text-tx3">{t('cmp_map.linkSlow')}</span>
        </div>
        <div className="flex items-center gap-1.5 text-xs">
          <div className="w-6 h-0.5 rounded" style={{ background: '#ef4444' }} />
          <span className="text-tx3">Link Down</span>
        </div>
        <div className="flex items-center gap-1.5 text-xs">
          <div className="w-6 h-0.5 rounded" style={{ background: 'repeating-linear-gradient(90deg,#64748b 0 4px,transparent 4px 7px)' }} />
          <span className="text-tx3">{t('cmp_map.noSession')}</span>
        </div>
        {selectedMarker && (
          <div className="flex items-center gap-1.5 text-xs ml-auto">
            <div className="w-3 h-1 rounded-full bg-warning" />
            <span className="text-tx3">{t('cmp_map.highlightedPath')}</span>
            <button onClick={() => { setSelectedMarker(null); if (highlightRef.current) highlightRef.current.clearLayers(); }} className="text-tx3 hover:text-tx1 ml-1">✕</button>
          </div>
        )}
        <div role="group" aria-label={t('cmp_map.baseMap')} className="ml-auto flex rounded border border-brd overflow-hidden text-xs">
          {(['osm', 'sat', 'hybrid', ...(gKey ? GOOGLE_BASES : [])] as BaseMap[]).map(b => (
            <button key={b} type="button" aria-pressed={baseMap === b} onClick={() => pickBase(b)}
              className={cn('px-2.5 py-1.5', baseMap === b ? 'bg-accent text-white' : 'bg-surface text-tx2 hover:text-tx1')}>
              {t(BASE_LABEL[b])}
            </button>
          ))}
        </div>
        {!gKey && onSetupGoogle && (
          <button type="button" onClick={onSetupGoogle} title={t('cmp_map.setupGoogleHint')}
            className="px-2.5 py-1.5 rounded border border-dashed border-brd bg-surface text-xs text-tx2 hover:text-tx1">
            + {t('cmp_map.setupGoogle')}
          </button>
        )}
        <button type="button" onClick={() => setFullscreen(f => !f)} aria-label={fullscreen ? t('cmp_map.exitFullscreen') : t('cmp_map.fullscreen')}
          title={fullscreen ? t('cmp_map.exitFullscreen') : t('cmp_map.fullscreen')}
          className="p-1.5 rounded border border-brd bg-surface text-tx2 hover:text-tx1">
          {fullscreen ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
        </button>
      </div>

      {/* Map container */}
      <div
        ref={containerRef}
        // className statis: React menimpa atribut class bila berubah dan menghapus
        // kelas yang dipasang Leaflet (leaflet-container, dst) -> peta blank/hitam.
        style={{ height: fullscreen ? 'calc(100vh - 120px)' : height, width: '100%', cursor: drawMode ? 'crosshair' : undefined }}
        className="rounded-lg border border-brd overflow-hidden"
      />

      {/* Draw mode controls */}
      {drawMode && (
        <div className="mt-2 flex items-center gap-2 flex-wrap">
          <span className="text-xs text-warning font-medium">{t('cmp_map.drawModeClickThe')}</span>
          <span className="text-xs text-tx3">{drawPoints.length} points</span>
          <button onClick={saveDrawnPath} disabled={drawPoints.length < 2} className="px-2 py-1 rounded bg-success text-tx1 text-xs font-medium disabled:opacity-50">{t('cmp_map.savePath')}</button>
          <button onClick={clearDrawnPath} disabled={drawPoints.length === 0} className="px-2 py-1 rounded bg-glass text-tx2 text-xs font-medium disabled:opacity-50">{t('cmp_map.clear')}</button>
        </div>
      )}

      {/* Edit jalur kabel */}
      {editId != null && (
        <div className="mt-2 flex items-center gap-2 flex-wrap">
          <span className="text-xs text-warning font-medium">{t('cmp_map.pathEditing')}</span>
          <span className="text-xs text-tx3">{editInfo.n} {t('cmp_map.pathPointsShort')} · {fmtDist(editInfo.m)}</span>
          <button onClick={saveEdit} disabled={!editInfo.dirty || editSaving} className="px-2 py-1 rounded bg-success text-tx1 text-xs font-medium disabled:opacity-50">{t('cmp_map.pathSave')}</button>
          <button onClick={addMorePoints} disabled={editSaving} className="px-2 py-1 rounded bg-glass text-tx2 text-xs font-medium">{t('cmp_map.pathAddPoints')}</button>
          <button onClick={resetEdit} disabled={!editInfo.dirty || editSaving} className="px-2 py-1 rounded bg-glass text-tx2 text-xs font-medium disabled:opacity-50">{t('cmp_map.pathReset')}</button>
          <button onClick={cancelEdit} disabled={editSaving} className="px-2 py-1 rounded bg-glass text-tx2 text-xs font-medium">{t('cmp_map.pathCancel')}</button>
          <span className="text-[11px] text-tx3 basis-full">{t('cmp_map.pathEditHint')}</span>
        </div>
      )}

      {/* Marker list */}
      {markers.length > 0 && (
        <div className="mt-3 grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2 max-h-64 overflow-y-auto">
          {markers.map((m, i) => {
            const sub: string[] = [];
            if (m.type === 'onu') {
              if (m.status) sub.push(m.status);
              if (m.olt_name) sub.push(m.olt_name);
              if (m.odp_name) sub.push(`ODP: ${m.odp_name}${m.odp_port ? `/${m.odp_port}` : ''}`);
            } else if (m.type === 'otb') {
              if (m.olt_name) sub.push(m.olt_name);
              if (m.pon_port) sub.push(m.pon_port);
              if (m.total_cores) sub.push(`${m.used_cores ?? 0}/${m.total_cores} cores`);
            } else if (m.type === 'odc') {
              if (m.parent_name) sub.push(`← ${m.parent_name}`);
              if (m.splitter_model) sub.push(m.splitter_model);
              if (m.total_cores) sub.push(`${m.used_cores ?? 0}/${m.total_cores} cores`);
            } else if (m.type === 'odp') {
              if (m.parent_name) sub.push(`← ${m.parent_name}`);
              if (m.splitter_model) sub.push(m.splitter_model);
              if (m.total_ports) sub.push(`${m.used_ports ?? 0}/${m.total_ports} ports`);
            } else if (m.type === 'jc') {
              if (m.subtype) sub.push(m.subtype);
              if (m.splice_count != null) sub.push(`${m.splice_count} splices`);
              if (m.parent_name) sub.push(`← ${m.parent_name}`);
            }
            return (
              <div key={i} className="p-2 rounded bg-glass text-xs flex items-center gap-2">
                <div className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ background: getMarkerColor(m) }} />
                <div className="min-w-0 flex-1">
                  <div className="font-medium truncate">{m.name}</div>
                  <div className="text-tx3 truncate">
                    {MARKER_LABELS[m.type] || m.type}
                    {sub.length > 0 && ` · ${sub.join(' · ')}`}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
