import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronRight, Map as MapIcon, KeyRound, CheckCircle2 } from 'lucide-react';
import { api } from '../../lib/api';
import { toast } from '../Toast';
import { Button } from '../ui';

/** Kunci Google Maps (opsional/premium): membuka peta Google Peta/Satelit/Hibrid di peta FTTH. */
export function GoogleMapSettings({ canManage }: { canManage: boolean }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState(() => params.get('gmaps') === '1');
  const ref = useRef<HTMLElement>(null);
  // Datang dari tombol "+ Google" di peta (?gmaps=1): buka panel & gulir ke sini.
  useEffect(() => {
    if (params.get('gmaps') !== '1') return;
    setTimeout(() => ref.current?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 250);
    const next = new URLSearchParams(params); next.delete('gmaps'); setParams(next, { replace: true });
  }, [params, setParams]);
  const [key, setKey] = useState('');
  const [saving, setSaving] = useState(false);
  const { data } = useQuery({ queryKey: ['ftth-map-config'], queryFn: api.ftthMapConfig });

  const run = async (body: { google_key?: string; clear?: boolean }) => {
    setSaving(true);
    try {
      await api.ftthMapConfigSave(body);
      toast.success(t(body.clear ? 'pg_ftth.gmapRemoved' : 'pg_ftth.gmapSaved'));
      setKey('');
      qc.invalidateQueries({ queryKey: ['ftth-map-config'] });
    } catch (e) { toast.error((e as Error).message); }
    finally { setSaving(false); }
  };

  return (
    <section ref={ref} id="gmaps-settings" className="surface-card p-3 md:p-4">
      <button type="button" onClick={() => setOpen(v => !v)} aria-expanded={open} className="w-full flex items-center gap-2 text-left">
        <MapIcon size={18} className="text-accent shrink-0" aria-hidden="true" />
        <span className="flex-1">
          <span className="block text-sm font-semibold text-tx1">{t('pg_ftth.gmapTitle')}</span>
          <span className="block text-xs text-tx3">{t('pg_ftth.gmapHint')}</span>
        </span>
        {open ? <ChevronDown size={16} className="text-tx3" /> : <ChevronRight size={16} className="text-tx3" />}
      </button>
      {open && (
        <div className="mt-3 space-y-3">
          {data?.google && (
            <p className="flex items-center gap-1.5 text-xs text-success"><CheckCircle2 size={14} />{t('pg_ftth.gmapActive')}</p>
          )}
          <label className="block">
            <span className="block text-xs text-tx2 mb-1">{t('pg_ftth.gmapKey')}</span>
            <span className="flex items-center gap-2">
              <KeyRound size={15} className="text-tx3 shrink-0" aria-hidden="true" />
              <input type="password" autoComplete="off" disabled={!canManage} value={key} onChange={e => setKey(e.target.value)}
                placeholder={data?.google ? t('pg_ftth.gmapKeep') : 'AIza…'} className="input-field w-full" />
            </span>
          </label>
          <ul className="list-disc pl-5 space-y-0.5 text-xs text-tx3">
            <li>{t('pg_ftth.gmapNote1')}</li>
            <li>{t('pg_ftth.gmapNote2')}</li>
            <li>{t('pg_ftth.gmapNote3')}</li>
          </ul>
          {canManage && (
            <div className="flex flex-wrap gap-2">
              <Button variant="primary" onClick={() => run({ google_key: key })} loading={saving} disabled={!key.trim()}>{t('pg_ftth.gmapSave')}</Button>
              {data?.google && <Button variant="secondary" onClick={() => run({ clear: true })} loading={saving}>{t('pg_ftth.gmapRemove')}</Button>}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
