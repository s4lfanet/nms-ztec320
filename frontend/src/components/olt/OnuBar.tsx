import { useTranslation } from 'react-i18next';
import { cn } from '../../lib/utils';
import { onuSegments, type OnuCounts, type OnuSegKey } from '../../lib/oltStats';

const BG: Record<OnuSegKey, string> = { online: 'bg-success', los: 'bg-danger', dyinggasp: 'bg-warning', offline: 'bg-tx3', other: 'bg-info' };
const TX: Record<OnuSegKey, string> = { online: 'text-success', los: 'text-danger', dyinggasp: 'text-warning', offline: 'text-tx3', other: 'text-info' };

/** Bar bertumpuk status ONU (online / LOS / dying gasp / offline) + legenda angka. */
export function OnuBar({ counts, legend = true, className }: { counts: Partial<Record<keyof OnuCounts, unknown>>; legend?: boolean; className?: string }) {
  const { t } = useTranslation();
  const segs = onuSegments(counts);
  const label = (k: OnuSegKey) => t(`oltx.seg_${k}`);
  const summary = segs.length ? segs.map(s => `${label(s.key)} ${s.value} (${s.pct}%)`).join(', ') : t('oltx.noOnu');
  return (
    <div className={className}>
      <div role="img" aria-label={summary} className="flex h-2 w-full overflow-hidden rounded-full bg-glass">
        {segs.map(s => <span key={s.key} className={cn('h-full', BG[s.key])} style={{ width: `${s.pct}%` }} />)}
      </div>
      {legend && (
        <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px] tabular-nums">
          {segs.length === 0 && <span className="text-tx3">{t('oltx.noOnu')}</span>}
          {segs.map(s => (
            <span key={s.key} className="inline-flex items-center gap-1 text-tx2">
              <span className={cn('h-2 w-2 rounded-full', BG[s.key])} aria-hidden />
              {label(s.key)} <strong className={TX[s.key]}>{s.value}</strong>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
