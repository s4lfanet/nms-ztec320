import { useTranslation } from 'react-i18next';
import { Cpu, MemoryStick, Thermometer, Clock } from 'lucide-react';
import { OnuBar } from './OnuBar';
import { cn } from '../../lib/utils';
import { hardwareOf, levelOf, formatUptime, type Level } from '../../lib/oltStats';

const BAR: Record<Level, string> = { ok: 'bg-success', warn: 'bg-warning', crit: 'bg-danger', none: 'bg-tx3' };
const TXT: Record<Level, string> = { ok: 'text-success', warn: 'text-warning', crit: 'text-danger', none: 'text-tx3' };

function Meter({ icon, label, text, pct, level }: { icon: React.ReactNode; label: string; text: string; pct: number; level: Level }) {
  return (
    <div>
      <div className="mb-1 flex items-center justify-between text-xs">
        <span className="inline-flex items-center gap-1.5 text-tx2"><span className="text-tx3" aria-hidden>{icon}</span>{label}</span>
        <strong className={cn('tabular-nums', TXT[level])}>{text}</strong>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-glass" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
        <div className={cn('h-full rounded-full transition-all', BAR[level])} style={{ width: `${Math.min(100, Math.max(0, pct))}%` }} />
      </div>
    </div>
  );
}

interface OltLike {
  total_onu?: number; online_onu?: number; los_onu?: number; dyinggasp_onu?: number; offline_onu?: number;
  temperature?: number | null; uptime?: number; uplink_count?: number;
  cards?: Array<Record<string, unknown>>; fans?: Array<Record<string, unknown>>;
}

/** Ringkasan OLT di header Konfigurasi: status ONU, kesehatan perangkat, dan inventaris papan. */
export function OltSummary({ olt }: { olt: OltLike }) {
  const { t } = useTranslation();
  const hw = hardwareOf(olt);
  const cards = olt.cards ?? [];
  const cnt = (p: string) => cards.filter(c => String(c.card_type || '').toUpperCase().startsWith(p)).length;
  const total = Number(olt.total_onu || 0), online = Number(olt.online_onu || 0);
  const onlinePct = total > 0 ? Math.round((online / total) * 100) : 0;
  const tempLv = levelOf(hw.temp, 50, 60);
  const inv: [string, number][] = [['Uplink', Number(olt.uplink_count || 0)], ['GPON', cnt('GTG')], ['EPON', cnt('ETG')], ['Fan', (olt.fans ?? []).length]];
  return (
    <section className="grid gap-3 lg:grid-cols-3" aria-label={t('oltx.summary')}>
      <div className="surface-card p-4 lg:col-span-2">
        <div className="mb-3 flex flex-wrap items-end gap-x-6 gap-y-2">
          <div>
            <div className="text-xs text-tx3">{t('oltx.onuTotal')}</div>
            <div className="text-3xl font-bold leading-none tabular-nums">{total}</div>
          </div>
          <div>
            <div className="text-xs text-tx3">{t('oltx.onlineRate')}</div>
            <div className={cn('text-3xl font-bold leading-none tabular-nums', total ? (onlinePct >= 90 ? 'text-success' : onlinePct >= 70 ? 'text-warning' : 'text-danger') : 'text-tx3')}>
              {total ? `${onlinePct}%` : 'N/A'}
            </div>
          </div>
          <div className="ml-auto flex flex-wrap gap-1.5">
            {inv.filter(([, v]) => v > 0).map(([k, v]) => (
              <span key={k} className="rounded-lg border border-brd bg-glass px-2 py-1 text-[11px] text-tx2">{k} <strong className="text-tx1">{v}</strong></span>
            ))}
          </div>
        </div>
        <OnuBar counts={{ total, online, los: olt.los_onu, dyinggasp: olt.dyinggasp_onu, offline: olt.offline_onu }} />
      </div>
      <div className="surface-card space-y-3 p-4">
        <Meter icon={<Cpu size={13} />} label="CPU" text={hw.cpu ? `${hw.cpu}%` : 'N/A'} pct={hw.cpu} level={levelOf(hw.cpu, 60, 80)} />
        <Meter icon={<MemoryStick size={13} />} label="Memory" text={hw.mem ? `${hw.mem}%${hw.memMb ? ` / ${hw.memMb}MB` : ''}` : 'N/A'} pct={hw.mem} level={levelOf(hw.mem, 60, 80)} />
        <Meter icon={<Thermometer size={13} />} label={t('oltx.temp')} text={hw.temp != null ? `${hw.temp}°C` : 'N/A'} pct={hw.temp != null ? (hw.temp / 80) * 100 : 0} level={tempLv} />
        <div className="flex items-center justify-between border-t border-line pt-2 text-xs">
          <span className="inline-flex items-center gap-1.5 text-tx2"><Clock size={13} className="text-tx3" aria-hidden />{t('oltx.uptime')}</span>
          <strong className="tabular-nums">{formatUptime(olt.uptime)}</strong>
        </div>
      </div>
    </section>
  );
}
