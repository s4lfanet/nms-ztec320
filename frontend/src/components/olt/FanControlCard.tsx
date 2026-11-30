import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from '../Toast';
import { confirm } from '../ConfirmDialog';
import { Button } from '../ui';

interface FanCfg {
  control_type: string; temps: number[]; percents: number[];
  env_temp: number | null; fan_temp: number | null; board_status: string;
}
interface Limits { min_pct: number; max_pct: number; min_top_pct: number; min_temp: number; max_temp: number }

/** Pengaturan kecepatan kipas ZTE C300/C320 (level 1-4: ambang suhu → persen kipas). */
export function FanControlCard({ oltId, canManage }: { oltId: number; canManage: boolean }) {
  const { t } = useTranslation();
  const [cfg, setCfg] = useState<FanCfg | null>(null);
  const [limits, setLimits] = useState<Limits | null>(null);
  const [temps, setTemps] = useState<string[]>([]);
  const [pcts, setPcts] = useState<string[]>([]);
  const [state, setState] = useState<'loading' | 'ok' | 'error'>('loading');
  const [errMsg, setErrMsg] = useState('');
  const [saving, setSaving] = useState(false);

  const load = async () => {
    setState('loading');
    try {
      const r = await fetch(`/api/olt/${oltId}/fan-config`, { credentials: 'include' });
      const d = await r.json();
      if (!d.success) { setErrMsg(d.message || ''); setState('error'); return; }
      setCfg(d.config); setLimits(d.limits);
      setTemps(d.config.temps.map(String)); setPcts(d.config.percents.map(String));
      setState('ok');
    } catch { setErrMsg(t('oltForm.networkError')); setState('error'); }
  };
  useEffect(() => { load(); /* eslint-disable-next-line */ }, [oltId]);

  const dirty = !!cfg && (temps.join() !== cfg.temps.join() || pcts.join() !== cfg.percents.join());

  const save = async () => {
    const ok = await confirm({
      title: t('fanCtl.confirmTitle'),
      message: t('fanCtl.confirmMsg', { pcts: pcts.join('% / ') + '%', temps: temps.join(' / ') + ' °C' }),
      confirmLabel: t('fanCtl.save'), variant: 'danger',
    });
    if (!ok) return;
    setSaving(true);
    try {
      const r = await fetch(`/api/olt/${oltId}/fan-config`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, credentials: 'include',
        body: JSON.stringify({ percents: pcts.map(Number), temps: temps.map(Number) }),
      });
      const d = await r.json();
      if (d.success) { toast.success(d.message); load(); } else { toast.error(d.message || t('oc.failed')); }
    } catch { toast.error(t('oltForm.networkError')); }
    setSaving(false);
  };

  const field = (vals: string[], set: (v: string[]) => void, i: number, unit: string) => (
    <label className="flex items-center gap-1">
      <input type="number" inputMode="numeric" value={vals[i]} disabled={!canManage || saving}
        onChange={e => set(vals.map((v, j) => (j === i ? e.target.value : v)))}
        className="w-16 rounded-lg bg-glass border border-brd px-2 py-1.5 text-sm text-tx1" />
      <span className="text-xs text-tx3">{unit}</span>
    </label>
  );

  return (
    <div className="rounded-xl bg-glass p-3 md:p-4">
      <h6 className="text-xs font-semibold text-tx3 uppercase mb-3">{t('fanCtl.title')}</h6>
      {state === 'loading' && <div className="text-xs text-tx3 py-3">{t('fanCtl.loading')}</div>}
      {state === 'error' && (
        <div className="text-xs text-tx3 py-3">{t('fanCtl.error')}{errMsg ? `: ${errMsg}` : ''}{' '}
          <button onClick={load} className="text-accent underline">{t('fanCtl.retry')}</button></div>
      )}
      {state === 'ok' && cfg && limits && (
        <div className="space-y-3">
          <div className="text-xs text-tx3">
            {t('fanCtl.mode')}: <b className="text-tx1">{cfg.control_type}</b>
            {cfg.env_temp != null && <> · {t('fanCtl.envTemp')}: <b className="text-tx1">{cfg.env_temp}°C</b></>}
            {cfg.fan_temp != null && <> · {t('fanCtl.fanTemp')}: <b className="text-tx1">{cfg.fan_temp}°C</b></>}
          </div>
          <div className="space-y-2">
            {[0, 1, 2, 3].map(i => (
              <div key={i} className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <span className="text-xs font-semibold w-14">{t('fanCtl.level', { n: i + 1 })}</span>
                <span className="text-xs text-tx3">≥</span>{field(temps, setTemps, i, '°C')}
                <span className="text-xs text-tx3">→</span>{field(pcts, setPcts, i, '%')}
              </div>
            ))}
          </div>
          <p className="text-[11px] text-tx3">
            {t('fanCtl.hint', { minPct: limits.min_pct, maxPct: limits.max_pct, top: limits.min_top_pct, minT: limits.min_temp, maxT: limits.max_temp })}
          </p>
          {canManage && (
            <div className="flex gap-2">
              <Button onClick={save} disabled={!dirty || saving}>{saving ? t('fanCtl.saving') : t('fanCtl.save')}</Button>
              {dirty && <Button variant="ghost" onClick={() => { setTemps(cfg.temps.map(String)); setPcts(cfg.percents.map(String)); }}>{t('fanCtl.reset')}</Button>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
