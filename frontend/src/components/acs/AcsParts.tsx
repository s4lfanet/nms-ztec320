import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Pin, PinOff, X } from 'lucide-react';
import { api, type AcsDeviceSummary, type AcsEvent, type AcsParam, type AcsStateItem, type AcsTaskInfo, type RxColorRange } from '../../lib/api';
import { cn, timeAgo } from '../../lib/utils';
import { Badge, Button } from '../ui';

/** Potongan tampilan perangkat Native ACS yang dipakai bersama halaman Perangkat, detail perangkat, dan panel di detail ONU. */

export const TASK_VARIANT: Record<string, 'success' | 'warning' | 'danger' | 'info' | 'accent' | 'neutral'> = {
  queued: 'info', running: 'accent', completed: 'success', failed: 'danger', unknown: 'warning', expired: 'neutral', cancelled: 'neutral',
};

const RX_TEXT: Record<string, string> = {
  green: 'text-success', yellow: 'text-warning', red: 'text-danger', blue: 'text-rx-blue',
  purple: 'text-rx-purple', orange: 'text-rx-orange', gray: 'text-rx-gray',
};
const DEFAULT_RX: RxColorRange[] = [
  { min: -25, max: 0, color: 'green', label: 'Good' },
  { min: -28, max: -25, color: 'yellow', label: 'Warning' },
  { min: -99, max: -28, color: 'red', label: 'Critical' },
];

/** Rentang warna RX yang sama dengan halaman Semua ONU (Kustomisasi → Warna RX). */
export function useRxRanges(): RxColorRange[] {
  const { data } = useQuery({ queryKey: ['rx-colors'], queryFn: api.getRxColors, staleTime: 5 * 60_000 });
  return data?.ranges?.length ? data.ranges : DEFAULT_RX;
}

export function rxClass(v: number, ranges: RxColorRange[]): string {
  for (const r of ranges) if (v >= r.min && v < r.max) return RX_TEXT[r.color] ?? RX_TEXT.red;
  return RX_TEXT.red;
}

export function RxValue({ value, ranges, className }: { value: number | null | undefined; ranges: RxColorRange[]; className?: string }) {
  if (value === null || value === undefined || Number.isNaN(value)) return <span className="text-tx3">—</span>;
  return <span className={cn('font-mono font-medium', rxClass(value, ranges), className)}>{value.toFixed(2)} dBm</span>;
}

export function OnlineDot({ online, withLabel }: { online: boolean | undefined; withLabel?: boolean }) {
  const { t } = useTranslation();
  const label = online ? t('acsd.online') : t('acsd.offline');
  return (
    <span className="inline-flex items-center gap-1.5" title={label}>
      <span className={cn('inline-block h-2.5 w-2.5 rounded-full', online ? 'bg-success' : 'bg-tx3/50')} aria-hidden />
      {withLabel ? <span className={cn('text-xs', online ? 'text-success' : 'text-tx3')}>{label}</span> : <span className="sr-only">{label}</span>}
    </span>
  );
}

export function fmtDuration(t: (k: string, o?: Record<string, unknown>) => string, sec: number | null | undefined): string {
  if (sec === null || sec === undefined || Number.isNaN(sec) || sec < 0) return '—';
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d > 0) return t('acsd.durDH', { d, h });
  if (h > 0) return t('acsd.durHM', { h, m });
  return t('acsd.durM', { m });
}

/** Satu angka besar dengan label — gaya kartu ringkasan ala dashboard ACS. */
export function Tile({ label, children, sub }: { label: string; children: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <div className="px-3 py-2 rounded bg-glass min-w-0">
      <div className="text-[11px] text-tx3">{label}</div>
      <div className="text-lg font-semibold truncate">{children}</div>
      {sub && <div className="text-[11px] text-tx3 truncate">{sub}</div>}
    </div>
  );
}

export function SummaryTiles({ s, ranges, oltRx }: { s: AcsDeviceSummary; ranges: RxColorRange[]; oltRx?: number | null }) {
  const { t } = useTranslation();
  const clients = (s.clients_24 ?? 0) + (s.clients_5 ?? 0);
  const hasClients = s.clients_24 != null || s.clients_5 != null;
  const num = (v: number | null | undefined, suffix = '') => (v == null ? '—' : `${v}${suffix}`);
  return (
    <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
      <Tile label={t('acsd.rx')} sub={oltRx != null ? `${t('acsn.oltRx')}: ${oltRx} dBm` : undefined}><RxValue value={s.rx_dbm} ranges={ranges} /></Tile>
      <Tile label={t('acsd.tx')}>{s.tx_dbm == null ? '—' : <span className="font-mono">{s.tx_dbm.toFixed(2)} dBm</span>}</Tile>
      <Tile label={t('acsd.temp')}>{num(s.temp_c, ' °C')}</Tile>
      <Tile label={t('acsd.uptime')}>{fmtDuration(t, s.uptime_s)}</Tile>
      <Tile label={t('acsd.wifiClients')} sub={hasClients ? `2.4G: ${num(s.clients_24)} · 5G: ${num(s.clients_5)}` : undefined}>{hasClients ? clients : '—'}</Tile>
      <Tile label={t('acsd.lanHosts')}>{num(s.lan_hosts)}</Tile>
      <Tile label={t('acsd.wanIp')} sub={s.wan_status}><span className="font-mono text-base">{s.wan_ip || '—'}</span></Tile>
      <Tile label={t('acsd.pppoe')}><span className="text-base">{s.pppoe_user || '—'}</span></Tile>
    </div>
  );
}

export function Rows({ label, rows }: { label: string; rows: [string, string][] }) {
  return (
    <div className="space-y-1.5">
      <div className="text-[11px] font-bold text-tx3">{label}</div>
      {rows.map(([k, v]) => (
        <div key={k} className="flex items-baseline justify-between gap-2 text-xs px-2 py-1 rounded bg-glass">
          <span className="text-tx3 shrink-0">{k}</span>
          <span className="font-medium truncate text-right" title={v}>{v}</span>
        </div>
      ))}
    </div>
  );
}

export function TaskList({ tasks, canCancel, onCancel }: { tasks: AcsTaskInfo[]; canCancel: boolean; onCancel: (id: number) => void }) {
  const { t } = useTranslation();
  if (!tasks.length) return <p className="text-xs text-tx3">{t('acsn.noTasks')}</p>;
  return (
    <div className="space-y-1">
      <div className="text-[11px] font-bold text-tx3">{t('acsn.tasks')}</div>
      {tasks.map(task => (
        <div key={task.id} className="flex items-start justify-between gap-2 text-xs px-2 py-1.5 rounded bg-glass">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5 flex-wrap">
              <span className="font-medium">{t(`acsn.rpc.${task.rpc}`, task.rpc)}</span>
              <Badge variant={TASK_VARIANT[task.status] ?? 'neutral'}>{t(`acsn.st.${task.status}`, task.status)}</Badge>
              {task.attempts > 1 && <span className="text-tx3">{t('acsn.attempts', { n: task.attempts, max: task.max_attempts })}</span>}
            </div>
            <div className="text-tx3">
              {task.created_by || '-'} · {task.created_at ? timeAgo(task.created_at) : ''}
              {task.fault_string ? ` · ${task.fault_code ? `[${task.fault_code}] ` : ''}${task.fault_string}` : ''}
            </div>
            {task.status === 'unknown' && <div className="text-warning">{t('acsn.unknownHint')}</div>}
          </div>
          {canCancel && task.status === 'queued' && (
            <Button variant="icon" aria-label={t('acsn.cancel')} title={t('acsn.cancel')} onClick={() => onCancel(task.id)}><X size={14} /></Button>
          )}
        </div>
      ))}
    </div>
  );
}

export function EventList({ events }: { events: AcsEvent[] }) {
  const { t } = useTranslation();
  if (!events.length) return <p className="text-xs text-tx3">{t('acsd.noEvents')}</p>;
  return (
    <div className="space-y-0.5">
      {events.map((e, i) => (
        <div key={i} className="flex justify-between gap-2 text-xs px-2 py-1 rounded bg-glass">
          <span className="font-mono">{e.code}{e.detail ? ` · ${e.detail}` : ''}</span>
          <span className="text-tx3 shrink-0">{e.at ? timeAgo(e.at) : ''}</span>
        </div>
      ))}
    </div>
  );
}

function fmtValue(t: (k: string, o?: Record<string, unknown>) => string, i: AcsStateItem): string {
  if (!i.valid || i.value === null) return t('acsn.invalid');
  if (i.value === '') return '—';
  if (i.encoding === 'boolean') return t(i.value === 'true' ? 'acsn.on' : 'acsn.off');
  return i.unit ? `${i.value} ${i.unit}` : i.value;
}

/** Nilai ternormalisasi dari ACS. RX dari OLT ditampilkan di sebelahnya dengan label sumber sendiri. */
export function StateList({ items, oltRx }: { items: AcsStateItem[]; oltRx: number | null }) {
  const { t } = useTranslation();
  return (
    <div className="space-y-1">
      <div className="text-[11px] font-bold text-tx3">{t('acsn.readings')}</div>
      {items.map(i => (
        <div key={i.domain} className="text-xs px-2 py-1.5 rounded bg-glass" title={`${i.raw_path} = ${i.raw_value}`}>
          <div className="flex items-baseline justify-between gap-2">
            <span className="text-tx3 shrink-0">{t(`acsn.dom.${i.domain}`, i.domain)}</span>
            <span className={i.valid ? 'font-medium truncate text-right' : 'font-medium text-warning'}>{fmtValue(t, i)}</span>
          </div>
          {i.domain === 'optical.rx_power' && oltRx !== null && (
            <div className="flex justify-between gap-2 text-tx3">
              <span>{t('acsn.oltRx')}</span><span>{oltRx} dBm</span>
            </div>
          )}
          <div className="flex flex-wrap gap-x-2 text-[11px] text-tx3">
            {i.age_seconds !== null && <span className={i.stale ? 'text-warning' : ''}>{i.stale ? t('acsn.staleValue') : t('acsn.readAt')} {i.updated_at ? timeAgo(i.updated_at) : ''}</span>}
            {!i.valid && <span>{t('acsn.raw')}: {i.raw_value || '—'}</span>}
            {i.note && <span className="text-warning">{i.note}</span>}
          </div>
        </div>
      ))}
    </div>
  );
}

const GROUPS: Record<string, RegExp> = {
  wan: /WANDevice|WANConnectionDevice|WANPPPConnection|WANIPConnection|\.PPP\.|\.IP\.Interface/i,
  wlan: /WLANConfiguration|\.WiFi\./i,
  lan: /LANDevice|LANHostConfig|\.Hosts\.|\.Ethernet\./i,
  optical: /Gpon|Epon|Xpon|Optical|Transceiver|WANGponInterface|WANEponInterface/i,
  device: /DeviceInfo|ManagementServer|DeviceSummary|\.Time\./i,
};
export const PARAM_GROUPS = ['all', ...Object.keys(GROUPS)] as const;
const PARAM_SHOWN = 300;

/** Penjelajah parameter TR-069: saring per kelompok (WAN/WLAN/LAN/Optik/Perangkat) + cari. Rahasia selalu disamarkan server. */
export function ParamBrowser({ params, truncated, pins, onPin }: { params: AcsParam[]; truncated?: boolean; pins?: string[]; onPin?: (path: string, pinned: boolean) => void }) {
  const { t } = useTranslation();
  const [group, setGroup] = useState<(typeof PARAM_GROUPS)[number]>('all');
  const [filter, setFilter] = useState('');
  const rows = useMemo(() => {
    const f = filter.trim().toLowerCase();
    const re = group === 'all' ? null : GROUPS[group];
    return params.filter(p => (!re || re.test(p.path)) && (!f || p.path.toLowerCase().includes(f) || (!p.secret && p.value.toLowerCase().includes(f))));
  }, [params, group, filter]);
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1.5">
        {PARAM_GROUPS.map(g => (
          <button key={g} type="button" onClick={() => setGroup(g)} aria-pressed={group === g}
            className={cn('px-2.5 py-1 rounded-full text-xs border', group === g ? 'bg-accent/15 border-accent text-accent' : 'border-line text-tx2')}>
            {t(`acsd.group.${g}`)}
          </button>
        ))}
      </div>
      <input className="input-field" placeholder={t('acsn.paramSearch')} value={filter} onChange={e => setFilter(e.target.value)} />
      {rows.length === 0 ? <p className="text-xs text-tx3">{t('acsn.paramNone')}</p> : (
        <div className="max-h-[32rem] overflow-y-auto divide-y divide-line rounded border border-line">
          {rows.slice(0, PARAM_SHOWN).map(p => (
            <div key={p.path} className="px-2 py-1 text-xs md:grid md:grid-cols-[minmax(0,3fr)_minmax(0,2fr)] md:gap-3">
              <div className="font-mono text-tx3 break-all">
                {onPin && !p.secret && (
                  <button type="button" className="mr-1 align-middle text-tx3 hover:text-accent" title={pins?.includes(p.path) ? t('acsd.unpin') : t('acsd.pin')}
                    aria-label={`${pins?.includes(p.path) ? t('acsd.unpin') : t('acsd.pin')} ${p.path}`} onClick={() => onPin(p.path, !pins?.includes(p.path))}>
                    {pins?.includes(p.path) ? <PinOff size={12} /> : <Pin size={12} />}
                  </button>
                )}
                {p.path}
              </div>
              <div className="break-all">{p.secret ? <span className="text-tx3">{t('acsn.secret')}</span> : (p.value || <span className="text-tx3">—</span>)}</div>
            </div>
          ))}
        </div>
      )}
      <p className="text-[11px] text-tx3">
        {t('acsd.paramCount', { shown: Math.min(rows.length, PARAM_SHOWN), total: rows.length })}
        {truncated ? ` · ${t('acsn.paramMore', { n: params.length })}` : ''}
      </p>
    </div>
  );
}
