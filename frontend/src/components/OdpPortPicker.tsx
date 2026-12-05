import { useMemo, useState } from 'react';
import { ChevronDown, MapPin, Search, Split, Zap } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Sheet } from './ui/Sheet';
import { cn } from '../lib/utils';
import type { FTTHItem } from '../lib/api';
import { collectOdpGroups, firstFreePort, formatDistance, viewOdpGroups } from '../lib/ftthTree';

interface Props {
  tree: FTTHItem[] | undefined | null;
  value: number | null;
  onChange: (portId: number | null) => void;
  /** Lokasi pelanggan/ONU — bila ada, ODP diurutkan dari yang terdekat. */
  origin?: { lat: number; lng: number } | null;
  /** Tombol kecil (untuk baris tabel/wizard). */
  compact?: boolean;
  /** Buka langsung (untuk edit di tempat); `onClose` dipanggil saat panel ditutup tanpa memilih. */
  defaultOpen?: boolean;
  onClose?: () => void;
  /** Port yang sudah dipilih untuk ONU lain di layar yang sama (wizard) — tampil terisi agar tidak dobel. */
  takenIds?: number[];
  className?: string;
}

/** Pemilih ODP + port: cari ODP, lihat sisa slot, pilih port kosong langsung (atau "port kosong pertama"). */
export function OdpPortPicker({ tree, value, onChange, origin, compact, defaultOpen, onClose, takenIds, className }: Props) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(!!defaultOpen);
  const [query, setQuery] = useState('');
  const [hideFull, setHideFull] = useState(true);

  const groups = useMemo(() => {
    const base = collectOdpGroups(tree, value);
    if (!takenIds || takenIds.length === 0) return base;
    const taken = new Set(takenIds);
    return base.map(g => {
      const ports = g.ports.map(p => (taken.has(p.id) && p.id !== value && p.free)
        ? { ...p, free: false, who: t('odpPicker.takenByOther', 'dipilih ONU lain') } : p);
      return { ...g, ports, freeCount: ports.filter(p => p.free || p.current).length };
    });
  }, [tree, value, takenIds, t]);
  const views = useMemo(() => viewOdpGroups(groups, { query, hideFull, origin }), [groups, query, hideFull, origin]);
  let selected: { g: (typeof groups)[number]; p: (typeof groups)[number]['ports'][number] } | null = null;
  for (const g of groups) {
    const p = g.ports.find(x => x.id === value);
    if (p) { selected = { g, p }; break; }
  }

  const close = () => { setOpen(false); setQuery(''); onClose?.(); };
  const pick = (id: number | null) => { onChange(id); setOpen(false); setQuery(''); };

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className={cn(
          'w-full flex items-center gap-2 rounded-lg bg-glass border border-brd text-left hover:border-accent/50 transition-colors',
          compact ? 'h-7 px-2 text-[11px] max-w-[200px]' : 'min-h-[44px] px-3 text-sm',
          className,
        )}
      >
        <Split size={compact ? 11 : 14} className="text-accent flex-shrink-0" />
        <span className={cn('flex-1 truncate', selected ? 'text-tx1' : 'text-tx3')}>
          {selected ? `${selected.g.name} — Port ${selected.p.number}` : t('odpPicker.choose', 'Pilih ODP / port')}
        </span>
        <ChevronDown size={compact ? 11 : 14} className="text-tx3 flex-shrink-0" />
      </button>

      <Sheet
        open={open}
        onClose={close}
        title={t('odpPicker.title', 'Pilih titik ODP')}
        description={origin ? t('odpPicker.nearestHint', 'Diurutkan dari yang terdekat dengan lokasi pelanggan') : undefined}
        width={480}
      >
        <div className="space-y-3">
          <div className="relative">
            <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-tx3" />
            <input
              value={query}
              onChange={e => setQuery(e.target.value)}
              placeholder={t('odpPicker.search', 'Cari ODP / ODC…')}
              className="input-field !pl-9 w-full"
              autoFocus
            />
          </div>
          <div className="flex items-center justify-between gap-2 text-xs">
            <label className="flex items-center gap-2 text-tx2 cursor-pointer">
              <input type="checkbox" checked={hideFull} onChange={e => setHideFull(e.target.checked)} />
              {t('odpPicker.hideFull', 'Sembunyikan ODP penuh')}
            </label>
            {value != null && (
              <button type="button" onClick={() => pick(null)} className="text-danger hover:underline">
                {t('odpPicker.clear', 'Kosongkan pilihan')}
              </button>
            )}
          </div>

          {views.length === 0 && (
            <div className="text-center text-sm text-tx3 py-8">
              {groups.length === 0 ? t('odpPicker.noOdp', 'Belum ada ODP.') : t('odpPicker.noResult', 'Tidak ada ODP yang cocok.')}
            </div>
          )}

          {views.map(({ group: g, distance }) => {
            const first = firstFreePort(g);
            const full = g.freeCount === 0;
            return (
              <div key={g.id} className={cn('rounded-xl border p-3 space-y-2', full ? 'border-brd opacity-70' : 'border-brd bg-glass/50')}>
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="text-sm font-semibold text-tx1 truncate">{g.name}</div>
                    {g.path && <div className="text-[11px] text-tx3 truncate">{g.path}</div>}
                  </div>
                  <div className="flex flex-col items-end gap-0.5 flex-shrink-0">
                    <span className={cn('text-xs font-semibold px-2 py-0.5 rounded-full', full ? 'bg-danger/10 text-danger' : 'bg-success/10 text-success')}>
                      {full ? t('odpPicker.full', 'Penuh') : t('odpPicker.freeOf', '{{free}} kosong dari {{total}}', { free: g.freeCount, total: g.total })}
                    </span>
                    {distance != null && (
                      <span className="text-[11px] text-tx3 flex items-center gap-0.5"><MapPin size={10} />{formatDistance(distance)}</span>
                    )}
                  </div>
                </div>

                <div className="grid grid-cols-4 gap-1.5">
                  {g.ports.map(p => {
                    const isSel = p.id === value;
                    const usable = p.free || p.current;
                    return (
                      <button
                        key={p.id}
                        type="button"
                        disabled={!usable}
                        onClick={() => pick(p.id)}
                        title={usable ? `Port ${p.number}` : `Port ${p.number} — ${p.who || t('odpPicker.used', 'terisi')}`}
                        className={cn(
                          'min-h-[44px] rounded-lg border text-xs font-semibold flex flex-col items-center justify-center px-1',
                          isSel ? 'bg-accent text-white border-accent'
                            : usable ? 'border-success/40 text-success bg-success/5 hover:bg-success/15'
                            : 'border-brd text-tx3 bg-glass/30 cursor-not-allowed',
                        )}
                      >
                        <span>{p.number}</span>
                        {!usable && p.who && <span className="text-[9px] font-normal truncate max-w-full">{p.who}</span>}
                      </button>
                    );
                  })}
                </div>

                {first && (
                  <button
                    type="button"
                    onClick={() => pick(first.id)}
                    className="w-full min-h-[40px] rounded-lg border border-accent/40 text-accent text-xs font-medium flex items-center justify-center gap-1.5 hover:bg-accent/10"
                  >
                    <Zap size={12} /> {t('odpPicker.firstFree', 'Pakai port kosong pertama (Port {{n}})', { n: first.number })}
                  </button>
                )}
              </div>
            );
          })}
        </div>
      </Sheet>
    </>
  );
}
