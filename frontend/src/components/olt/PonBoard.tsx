import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ponState, type FpState } from '../rack/faceplateState';
import { slotOfPort } from '../../lib/oltStats';
import { cn } from '../../lib/utils';

interface PonRow { id?: number; port_name?: string; port_number?: number | string; admin_status?: string; onu_count?: number; onu_online?: number; card_type?: string; is_placeholder?: boolean }

const TILE: Record<FpState, string> = {
  online: 'border-success/50 bg-success/10', partial: 'border-warning/50 bg-warning/10', down: 'border-danger/50 bg-danger/10',
  idle: 'border-brd bg-glass', disabled: 'border-brd bg-glass opacity-60', unknown: 'border-brd bg-glass',
};
const DOT: Record<FpState, string> = {
  online: 'bg-success', partial: 'bg-warning', down: 'bg-danger', idle: 'bg-tx3', disabled: 'bg-tx3', unknown: 'bg-tx3',
};

/** Papan PON: satu baris per slot, satu petak per port dengan ONU online/total. Klik → buka tab PON Cards. */
export function PonBoard({ oltId, onSelect }: { oltId: number; onSelect?: () => void }) {
  const { t } = useTranslation();
  const { data, isLoading } = useQuery({
    queryKey: ['olt-pon-ports', oltId],
    queryFn: async () => { const r = await fetch(`/api/olt/${oltId}/pon-ports`, { credentials: 'include' }); return r.json(); },
  });
  const groups = useMemo(() => {
    const ports: PonRow[] = (data?.ports ?? []).filter((p: PonRow) => !p.is_placeholder);
    const by = new Map<string, PonRow[]>();
    for (const p of ports) {
      const slot = slotOfPort(p.port_name);
      const key = slot != null ? String(slot) : '-';
      by.set(key, [...(by.get(key) ?? []), p]);
    }
    return [...by.entries()].sort((a, b) => Number(a[0]) - Number(b[0])).map(([slot, rows]) => ({
      slot, rows: rows.sort((a, b) => Number(a.port_number) - Number(b.port_number)),
      type: String(rows[0]?.card_type || (String(rows[0]?.port_name || '').startsWith('epon') ? 'EPON' : 'GPON')),
    }));
  }, [data]);
  if (isLoading || groups.length === 0) return null;
  return (
    <section className="surface-card p-4" aria-label={t('oltx.boardTitle')}>
      <div className="mb-3 flex items-baseline justify-between gap-2">
        <h3 className="text-sm font-semibold">{t('oltx.boardTitle')}</h3>
        <span className="text-[11px] text-tx3">{t('oltx.boardHint')}</span>
      </div>
      <div className="space-y-3">
        {groups.map(g => (
          <div key={g.slot} className="flex items-start gap-3">
            <div className="w-20 flex-shrink-0 pt-1.5 text-xs">
              <div className="font-semibold">{g.slot === '-' ? t('oltx.noSlot') : `Slot ${g.slot}`}</div>
              <div className="text-[11px] text-tx3">{g.type}</div>
            </div>
            <div className="grid flex-1 grid-cols-4 gap-1.5 sm:grid-cols-8 xl:grid-cols-[repeat(16,minmax(0,1fr))]">
              {g.rows.map((p, i) => {
                const total = Number(p.onu_count || 0), online = Number(p.onu_online || 0);
                const down = String(p.admin_status).toLowerCase() !== 'up';
                const st = ponState(down, total, online);
                const tip = `${p.port_name ?? `Port ${p.port_number}`}\nONU ${online}/${total}`;
                return (
                  <button key={String(p.id ?? `${g.slot}-${i}`)} type="button" onClick={onSelect} title={tip}
                    aria-label={`${p.port_name ?? `Port ${p.port_number}`}: ONU ${online}/${total}${down ? ` (${t('oltx.portDown')})` : ''}`}
                    className={cn('relative rounded-lg border px-1.5 py-1.5 text-left transition-colors hover:border-accent/50', TILE[st])}>
                    <span className={cn('absolute right-1.5 top-1.5 h-1.5 w-1.5 rounded-full', DOT[st])} aria-hidden />
                    <div className="text-[11px] font-semibold leading-none">{String(p.port_number)}</div>
                    <div className="mt-1 text-[11px] tabular-nums text-tx2"><strong className={online ? 'text-success' : 'text-tx3'}>{online}</strong>/{total}</div>
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
