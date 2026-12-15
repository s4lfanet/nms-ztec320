import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { RefreshCw, Settings, Thermometer, Clock, Cpu, Network, Terminal, Loader2 } from 'lucide-react';
import type { OltInfo } from '../../lib/api';
import { OltDeviceArt } from '../OltDeviceArt';
import { ActionMenu, type ActionItem } from '../ui';
import { OnuBar } from './OnuBar';
import { cn, formatDate } from '../../lib/utils';
import { hardwareOf, levelOf, formatUptime } from '../../lib/oltStats';

const LV = { ok: 'text-success', warn: 'text-warning', crit: 'text-danger', none: 'text-tx3' } as const;

function Chip({ icon, label, value, tone }: { icon: ReactNode; label: string; value: string; tone?: string }) {
  return (
    <div className="flex items-center gap-1.5 rounded-lg border border-brd bg-glass px-2 py-1 text-[11px]" title={label}>
      <span className="text-tx3" aria-hidden>{icon}</span>
      <span className="text-tx3">{label}</span>
      <strong className={cn('tabular-nums', tone)}>{value}</strong>
    </div>
  );
}

function Conn({ icon, label, ok }: { icon: ReactNode; label: string; ok: boolean }) {
  return (
    <span className={cn('inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium', ok ? 'bg-success/15 text-success' : 'bg-danger/15 text-danger')}>
      {icon}{label}
    </span>
  );
}

export interface OltCardProps {
  olt: OltInfo;
  canManage: boolean;
  syncing: { progress: number; message: string } | null;
  onSync: () => void;
  onConfigure: () => void;
  menu: ActionItem[];
}

/** Kartu OLT bergaya SmartOLT: identitas + status, bar status ONU, kesehatan perangkat, koneksi, aksi cepat. */
export function OltCard({ olt, canManage, syncing, onSync, onConfigure, menu }: OltCardProps) {
  const { t } = useTranslation();
  const hw = hardwareOf(olt as unknown as { temperature?: number | null; cards?: Array<Record<string, unknown>> });
  const problems = (olt.offline_onu || 0) + (olt.los_onu || 0) > 0;
  return (
    <article className={cn('surface-card flex flex-col gap-3 p-4', !olt.is_online && 'border-danger/40')} aria-label={olt.name}>
      <div className="flex items-start gap-3">
        <OltDeviceArt vendor={olt.vendor} model={olt.model} cards={olt.cards} online={olt.is_online} problems={problems}
          imageUrl={olt.image_url} className="h-[44px] w-[72px] flex-shrink-0" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <button type="button" onClick={onConfigure} className="truncate text-left text-sm font-semibold hover:text-accent">{olt.name}</button>
            <span className={cn('flex-shrink-0 rounded px-2 py-0.5 text-[11px] font-medium', olt.is_online ? 'bg-success/15 text-success' : 'bg-danger/15 text-danger')}>
              {olt.is_online ? t('common.online') : t('common.offline')}
            </span>
          </div>
          <div className="truncate font-mono text-xs text-tx3">{olt.ip_address}</div>
          <div className="truncate text-xs text-tx3">
            {(olt.vendor || 'zte').toUpperCase()} {olt.model}{olt.firmware_version ? ` · ${olt.firmware_version}` : ''}
          </div>
        </div>
      </div>

      <div>
        <div className="mb-1.5 flex items-baseline gap-1.5">
          <span className="text-2xl font-bold tabular-nums">{olt.total_onu ?? 0}</span>
          <span className="text-xs text-tx3">{t('oltx.onuTotal')}</span>
        </div>
        <OnuBar counts={{ total: olt.total_onu, online: olt.online_onu, los: olt.los_onu, dyinggasp: olt.dyinggasp_onu, offline: olt.offline_onu }} />
      </div>

      <div className="flex flex-wrap gap-1.5">
        <Chip icon={<Thermometer size={12} />} label={t('oltx.temp')} value={hw.temp != null ? `${hw.temp}°C` : 'N/A'} tone={LV[levelOf(hw.temp, 50, 60)]} />
        <Chip icon={<Cpu size={12} />} label="CPU" value={hw.cpu ? `${hw.cpu}%` : 'N/A'} tone={LV[levelOf(hw.cpu, 60, 80)]} />
        <Chip icon={<Clock size={12} />} label={t('oltx.uptime')} value={formatUptime(olt.uptime)} />
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        <Conn icon={<Terminal size={11} />} label={olt.ssh_enabled ? 'SSH' : 'CLI'} ok={olt.telnet_status === 'connected'} />
        <Conn icon={<Network size={11} />} label="SNMP" ok={olt.snmp_status === 'connected'} />
        <span className="ml-auto inline-flex items-center gap-1 text-[11px] text-tx3">
          <Clock size={11} /> {olt.last_sync ? formatDate(olt.last_sync) : t('olts.neverSynced')}
        </span>
      </div>

      {syncing && (
        <div className="space-y-1" role="status">
          <div className="flex items-center gap-2 text-xs text-accent">
            <Loader2 size={12} className="animate-spin" /> {syncing.progress}%
            <span className="truncate text-tx3">{syncing.message}</span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-glass">
            <div className="h-full rounded-full bg-accent transition-all" style={{ width: `${syncing.progress}%` }} />
          </div>
        </div>
      )}

      <div className="mt-auto flex items-center gap-1.5 border-t border-line pt-3">
        {canManage ? (
          <>
            <button type="button" onClick={onSync} disabled={!!syncing}
              className="inline-flex items-center gap-1.5 rounded-lg border border-brd bg-glass px-2.5 py-1.5 text-xs font-medium hover:border-accent/40 disabled:opacity-50">
              <RefreshCw size={13} className={syncing ? 'animate-spin' : ''} /> {t('olts.sync')}
            </button>
            <button type="button" onClick={onConfigure}
              className="inline-flex items-center gap-1.5 rounded-lg border border-brd bg-glass px-2.5 py-1.5 text-xs font-medium hover:border-accent/40">
              <Settings size={13} /> {t('olts.configure')}
            </button>
            <div className="ml-auto"><ActionMenu iconOnly title={olt.name} actions={menu} /></div>
          </>
        ) : (
          <>
            <button type="button" onClick={onConfigure}
              className="inline-flex items-center gap-1.5 rounded-lg border border-brd bg-glass px-2.5 py-1.5 text-xs font-medium hover:border-accent/40">
              <Settings size={13} /> {t('oltx.view')}
            </button>
            <span className="ml-auto text-xs text-tx3">{t('olts.viewOnly')}</span>
          </>
        )}
      </div>
    </article>
  );
}
