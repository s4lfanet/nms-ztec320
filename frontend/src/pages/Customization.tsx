import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api, type RxColorRange } from '../lib/api';
import { cn } from '../lib/utils';
import { toast } from '../components/Toast';
import {
  Eye, EyeOff, Monitor, Smartphone, Save, ArrowUp, ArrowDown,
  RotateCcw, Signal, AlertTriangle, CheckCircle, AlertCircle, Palette, Plus, Trash2, Globe, Clock, Key, ImageIcon
} from 'lucide-react';
import { PageContainer } from '../components/layout/PageContainer';
import { useHasPerm } from '../hooks/useHasPerm';
import { PageHeader } from '../components/layout/PageHeader';
import { Button, Card, Select, Tabs } from '../components/ui';
import { OltModelPhotos } from '../components/OltModelPhotos';

interface Column { id: string; column_name: string; column_key: string; visible_desktop: boolean; visible_mobile: boolean; sort_order: number; }

const PREVIEW_DATA = [
  { olt: 'OLT-SMG', name: 'Customer-001', desc: 'Pelanggan Semarang', pppoe: 'user001@isp', onu_id: '1/1/1:1', status: 'online', rx_olt: '-12.5 dBm', rx_onu: '-18.2 dBm', sn: 'HWTC12345678', type: 'HG8245H' },
  { olt: 'OLT-KMT', name: 'Customer-002', desc: 'Pelanggan Kalimantan', pppoe: 'corp002@isp', onu_id: '1/1/2:1', status: 'offline', rx_olt: 'N/A', rx_onu: 'N/A', sn: 'ZTEG87654321', type: 'F670L' },
  { olt: 'OLT-MKS', name: 'Customer-003', desc: 'Pelanggan Makasar', pppoe: 'soho003@isp', onu_id: '1/1/3:1', status: 'los', rx_olt: 'N/A', rx_onu: 'N/A', sn: 'HWTC11223344', type: 'HG8245Q2' },
  { olt: 'OLT-JKT', name: 'Customer-004', desc: 'Pelanggan Jakarta', pppoe: 'soho004@isp', onu_id: '1/1/4:1', status: 'dyinggasp', rx_olt: 'N/A', rx_onu: 'N/A', sn: 'ZTEC11221122', type: 'F660V8.0' },
];

const STATUS_STYLES: Record<string, { label: string; color: string; icon: React.ReactNode }> = {
  online: { label: 'Online', color: 'text-success', icon: <CheckCircle size={12} /> },
  offline: { label: 'Offline', color: 'text-tx3', icon: <AlertCircle size={12} /> },
  los: { label: 'LOS', color: 'text-danger', icon: <AlertTriangle size={12} /> },
  dyinggasp: { label: 'DyingGasp', color: 'text-warning', icon: <AlertTriangle size={12} /> },
};

function getCellValue(key: string, row: typeof PREVIEW_DATA[0]) {
  const map: Record<string, string> = {
    olt_name: row.olt, name: row.name, description: row.desc, pppoe: row.pppoe,
    onu_id_str: row.onu_id, status: row.status, rx_power: row.rx_olt, onu_rx_power: row.rx_onu,
    serial_number: row.sn, actual_type: row.type,
  };
  return map[key] || '';
}

export function Customization() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<'desktop' | 'mobile' | 'signal' | 'rxcolors' | 'oltphotos' | 'timezone' | 'tokens'>(() => (new URLSearchParams(window.location.search).get('tab') === 'oltphotos' ? 'oltphotos' : 'desktop'));
  const [localColumns, setLocalColumns] = useState<Column[]>([]);
  const hasPermTop = useHasPerm();
  const canManageOlts = hasPermTop('settings_ip_olts');
  const [hasChanges, setHasChanges] = useState(false);

  const { data, isLoading } = useQuery({
    queryKey: ['customization'],
    queryFn: async () => {
      const res = await fetch('/api/customization/columns', { credentials: 'include' });
      if (!res.ok) return { columns: [] };
      return res.json() as Promise<{ columns: Column[] }>;
    },
  });

  useEffect(() => {
    if (data?.columns) {
      setLocalColumns(data.columns);
      setHasChanges(false);
    }
  }, [data]);

  const saveMutation = useMutation({
    mutationFn: async (columns: Column[]) => {
      const res = await fetch('/api/customization/column', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({ columns: columns.map((c, i) => ({ name: c.column_name, key: c.column_key, desktop: c.visible_desktop, mobile: c.visible_mobile, sort_order: i })) }),
      });
      if (!res.ok) throw new Error(t('pg_cust.saveFailed'));
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['customization'] });
      toast.success(t('pg_cust.columnSettingsSaved'));
      setHasChanges(false);
    },
    onError: () => toast.error(t('pg_cust.failedToSave')),
  });

  const toggleVisibility = (id: string, field: 'visible_desktop' | 'visible_mobile') => {
    setLocalColumns(prev => {
      const updated = prev.map(c => c.id === id ? { ...c, [field]: !c[field] } : c);
      setHasChanges(true);
      return updated;
    });
  };

  const moveColumn = (id: string, dir: 'up' | 'down') => {
    setLocalColumns(prev => {
      const idx = prev.findIndex(c => c.id === id);
      if (idx < 0) return prev;
      const newIdx = dir === 'up' ? idx - 1 : idx + 1;
      if (newIdx < 0 || newIdx >= prev.length) return prev;
      const updated = [...prev];
      [updated[idx], updated[newIdx]] = [updated[newIdx], updated[idx]];
      updated.forEach((c, i) => c.sort_order = i);
      setHasChanges(true);
      return updated;
    });
  };

  const handleSave = () => {
    saveMutation.mutate(localColumns);
  };

  if (isLoading) return <div className="animate-pulse glass-card h-64" />;

  const columns = localColumns;
  const desktopColumns = columns.filter(c => c.visible_desktop);
  const mobileColumns = columns.filter(c => c.visible_mobile);

  return (
    <PageContainer className="animate-fade-in">
      <PageHeader title={t('pg_cust.customization')} description={t('pg_cust.setColumnsSignalFilter')} />

      {/* Tabs — komponen bersama: grid 4 kolom di HP, satu baris di desktop */}
      <Tabs
        mobileGrid={4}
        active={activeTab}
        onChange={k => setActiveTab(k as typeof activeTab)}
        tabs={[
          { key: 'desktop', label: 'Desktop', icon: <Monitor size={16} /> },
          { key: 'mobile', label: 'Mobile', icon: <Smartphone size={16} /> },
          { key: 'signal', label: 'Signal Filter', icon: <Signal size={16} /> },
          { key: 'rxcolors', label: 'RX Colors', icon: <Palette size={16} /> },
          { key: 'oltphotos', label: t('olts.modelPhotosTab'), icon: <ImageIcon size={16} /> },
          { key: 'timezone', label: 'Timezone', icon: <Clock size={16} /> },
          { key: 'tokens', label: 'API Tokens', icon: <Key size={16} /> },
        ]}
      />

      <Card bodyClassName="p-0">
        {/* Desktop Table Tab */}
        {activeTab === 'desktop' && (
          <div className="p-4 md:p-6">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between mb-4 gap-3">
              <h3 className="text-sm font-semibold flex items-center gap-2"><Monitor size={16} className="text-accent" /> {t('pg_cust.desktopOnuTable')}</h3>
              <Button variant="primary" icon={<Save size={14} />} onClick={handleSave} disabled={!hasChanges} loading={saveMutation.isPending}>
                {t('ui.saveChanges')}
              </Button>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-brd">
                    <th className="px-3 py-2 text-left text-xs font-medium text-tx3 uppercase">{t('pg_cust.column')}</th>
                    <th className="px-3 py-2 text-center text-xs font-medium text-tx3 uppercase">{t('pg_cust.visible')}</th>
                    <th className="px-3 py-2 text-center text-xs font-medium text-tx3 uppercase">{t('pg_cust.order')}</th>
                  </tr>
                </thead>
                <tbody>
                  {columns.map((c, idx) => (
                    <tr key={c.id} className="border-b border-brd/50 hover:bg-glass/50 transition-colors">
                      <td className="px-3 py-2.5 font-medium">{c.column_name}</td>
                      <td className="px-3 py-2.5 text-center">
                        <button onClick={() => toggleVisibility(c.id, 'visible_desktop')}
                          className={cn('p-1.5 rounded-lg transition-colors', c.visible_desktop ? 'text-success bg-success/10' : 'text-tx3 bg-glass')}>
                          {c.visible_desktop ? <Eye size={16} /> : <EyeOff size={16} />}
                        </button>
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="flex items-center justify-center gap-1">
                          <button onClick={() => moveColumn(c.id, 'up')} aria-label={t('a11y.moveUp')} disabled={idx === 0}
                            className="p-1 rounded hover:bg-glass text-tx3 disabled:opacity-30 transition-colors">
                            <ArrowUp size={14} />
                          </button>
                          <button onClick={() => moveColumn(c.id, 'down')} aria-label={t('a11y.moveDown')} disabled={idx === columns.length - 1}
                            className="p-1 rounded hover:bg-glass text-tx3 disabled:opacity-30 transition-colors">
                            <ArrowDown size={14} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Preview Table */}
            <div className="mt-6">
              <div className="text-xs text-tx3 mb-2 font-medium uppercase tracking-wide">{t('pg_cust.preview')}</div>
              <div className="overflow-x-auto rounded-lg border border-brd">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="bg-glass border-b border-brd">
                      {desktopColumns.map(c => (
                        <th key={c.id} className="px-3 py-2 text-left font-medium text-tx3">{c.column_name}</th>
                      ))}
                      <th className="px-3 py-2 text-left font-medium text-tx3">{t('pg_cust.action')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {PREVIEW_DATA.map((row, i) => (
                      <tr key={i} className="border-b border-brd/30">
                        {desktopColumns.map(c => {
                          const val = getCellValue(c.column_key, row);
                          if (c.column_key === 'status') {
                            const st = STATUS_STYLES[row.status] || STATUS_STYLES.offline;
                            return <td key={c.id} className="px-3 py-2"><span className={cn('inline-flex items-center gap-1', st.color)}>{st.icon} {st.label}</span></td>;
                          }
                          if (c.column_key === 'rx_power' || c.column_key === 'onu_rx_power') {
                            return <td key={c.id} className="px-3 py-2"><span className={cn('inline-flex items-center gap-1', val === 'N/A' ? 'text-tx3' : 'text-info')}><Signal size={10} /> {val}</span></td>;
                          }
                          if (c.column_key === 'onu_id_str') {
                            return <td key={c.id} className="px-3 py-2"><code className="text-tx2 font-mono">{val}</code></td>;
                          }
                          return <td key={c.id} className="px-3 py-2 text-tx2">{val}</td>;
                        })}
                        <td className="px-3 py-2"><span className="text-accent text-[10px]">{t('pg_cust.setting')}</span></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* Mobile Table Tab */}
        {activeTab === 'mobile' && (
          <div className="p-4 md:p-6">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between mb-4 gap-3">
              <h3 className="text-sm font-semibold flex items-center gap-2"><Smartphone size={16} className="text-accent" /> {t('pg_cust.mobileOnuTable')}</h3>
              <Button variant="primary" icon={<Save size={14} />} onClick={handleSave} disabled={!hasChanges} loading={saveMutation.isPending}>
                {t('ui.saveChanges')}
              </Button>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-brd">
                    <th className="px-3 py-2 text-left text-xs font-medium text-tx3 uppercase">{t('pg_cust.column')}</th>
                    <th className="px-3 py-2 text-center text-xs font-medium text-tx3 uppercase">{t('pg_cust.visible')}</th>
                    <th className="px-3 py-2 text-center text-xs font-medium text-tx3 uppercase">{t('pg_cust.order')}</th>
                  </tr>
                </thead>
                <tbody>
                  {columns.map((c, idx) => (
                    <tr key={c.id} className="border-b border-brd/50 hover:bg-glass/50 transition-colors">
                      <td className="px-3 py-2.5 font-medium">{c.column_name}</td>
                      <td className="px-3 py-2.5 text-center">
                        <button onClick={() => toggleVisibility(c.id, 'visible_mobile')}
                          className={cn('p-1.5 rounded-lg transition-colors', c.visible_mobile ? 'text-success bg-success/10' : 'text-tx3 bg-glass')}>
                          {c.visible_mobile ? <Eye size={16} /> : <EyeOff size={16} />}
                        </button>
                      </td>
                      <td className="px-3 py-2.5">
                        <div className="flex items-center justify-center gap-1">
                          <button onClick={() => moveColumn(c.id, 'up')} aria-label={t('a11y.moveUp')} disabled={idx === 0}
                            className="p-1 rounded hover:bg-glass text-tx3 disabled:opacity-30 transition-colors">
                            <ArrowUp size={14} />
                          </button>
                          <button onClick={() => moveColumn(c.id, 'down')} aria-label={t('a11y.moveDown')} disabled={idx === columns.length - 1}
                            className="p-1 rounded hover:bg-glass text-tx3 disabled:opacity-30 transition-colors">
                            <ArrowDown size={14} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* Mobile Preview Cards */}
            <div className="mt-6">
              <div className="text-xs text-tx3 mb-2 font-medium uppercase tracking-wide">{t('pg_cust.previewMobileCards')}</div>
              <div className="space-y-2 md:max-w-sm">
                {PREVIEW_DATA.map((row, i) => (
                  <div key={i} className="glass-card p-3 rounded-lg border border-brd/50">
                    <div className="flex items-center justify-between mb-2">
                      {mobileColumns.find(c => c.column_key === 'name') && (
                        <span className="font-medium text-sm">{row.name}</span>
                      )}
                      {mobileColumns.find(c => c.column_key === 'status') && (
                        <span className={cn('inline-flex items-center gap-1 text-xs', STATUS_STYLES[row.status].color)}>
                          {STATUS_STYLES[row.status].icon} {STATUS_STYLES[row.status].label}
                        </span>
                      )}
                    </div>
                    <div className="grid grid-cols-2 gap-1.5 text-xs">
                      {mobileColumns.filter(c => c.column_key !== 'name' && c.column_key !== 'status').map(c => (
                        <div key={c.id}>
                          <span className="text-tx3">{c.column_name}:</span>{' '}
                          <span className="text-tx2">{getCellValue(c.column_key, row)}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}

        {/* Signal Filter Tab */}
        {activeTab === 'signal' && (
          <SignalFilterTab />
        )}

        {/* RX Colors Tab */}
        {activeTab === 'rxcolors' && (
          <RxColorsTab />
        )}

        {activeTab === 'oltphotos' && (
          <OltModelPhotos canManage={canManageOlts} bare />
        )}

        {/* Timezone Tab */}
        {activeTab === 'timezone' && (
          <TimezoneTab />
        )}
        {activeTab === 'tokens' && (
          <ApiTokensTab />
        )}
      </Card>
    </PageContainer>
  );
}

function SignalFilterTab() {
  const { t } = useTranslation();
  const MIN_VAL = -32;
  const MAX_VAL = -20;
  const DEFAULT_CRITICAL = -28.0;
  const DEFAULT_GOOD = -26.0;

  const { data, isLoading } = useQuery({
    queryKey: ['signal-filter'],
    queryFn: async () => {
      const res = await fetch('/api/customization/signal-filter', { credentials: 'include' });
      if (!res.ok) return { critical_threshold: DEFAULT_CRITICAL, good_threshold: DEFAULT_GOOD };
      return res.json();
    },
  });

  const [critical, setCritical] = useState(DEFAULT_CRITICAL);
  const [good, setGood] = useState(DEFAULT_GOOD);
  const [hasChanges, setHasChanges] = useState(false);

  useEffect(() => {
    if (data) {
      setCritical(data.critical_threshold ?? DEFAULT_CRITICAL);
      setGood(data.good_threshold ?? DEFAULT_GOOD);
      setHasChanges(false);
    }
  }, [data]);

  const saveMutation = useMutation({
    mutationFn: async () => {
      const res = await fetch('/api/customization/signal-filter', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({ critical_threshold: critical, good_threshold: good }),
      });
      if (!res.ok) {
        const err = await res.json();
        throw new Error(err.message || t('pg_cust.saveFailed'));
      }
    },
    onSuccess: () => { toast.success(t('pg_cust.signalFilterThresholdsSaved')); setHasChanges(false); },
    onError: (e: Error) => toast.error(e.message),
  });

  if (isLoading) return <div className="p-6 animate-pulse h-40 glass-card" />;

  const range = MAX_VAL - MIN_VAL;
  const criticalPct = ((critical - MIN_VAL) / range) * 100;
  const goodPct = ((good - MIN_VAL) / range) * 100;

  const scaleValues = [];
  for (let v = MIN_VAL; v <= MAX_VAL; v += 2) scaleValues.push(v);

  return (
    <div className="p-4 md:p-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between mb-6 gap-3">
        <h3 className="text-sm font-semibold flex items-center gap-2"><Signal size={16} className="text-accent" /> {t('pg_cust.onuSignalFilter')}</h3>
        <div className="flex items-center gap-2">
          <Button variant="secondary" icon={<RotateCcw size={14} />}
            onClick={() => { setCritical(DEFAULT_CRITICAL); setGood(DEFAULT_GOOD); setHasChanges(true); }}>
            Default
          </Button>
          <Button variant="primary" icon={<Save size={14} />} onClick={() => saveMutation.mutate()}
            disabled={!hasChanges} loading={saveMutation.isPending}>
            Apply
          </Button>
        </div>
      </div>

      {/* Slider Visualization */}
      <div className="mb-8">
        {/* Zone labels */}
        <div className="flex justify-between text-xs font-medium mb-2">
          <span className="text-danger">Critical</span>
          <span className="text-warning">Warning</span>
          <span className="text-success">Good</span>
        </div>

        {/* Slider bar */}
        <div className="relative h-8 rounded-lg overflow-hidden">
          {/* Critical zone */}
          <div className="absolute inset-y-0 left-0 bg-danger/20" style={{ width: `${criticalPct}%` }} />
          {/* Warning zone */}
          <div className="absolute inset-y-0 bg-warning/20" style={{ left: `${criticalPct}%`, width: `${goodPct - criticalPct}%` }} />
          {/* Good zone */}
          <div className="absolute inset-y-0 right-0 bg-success/20" style={{ width: `${100 - goodPct}%` }} />

          {/* Critical threshold handle */}
          <div className="absolute inset-y-0 flex flex-col items-center justify-center" style={{ left: `calc(${criticalPct}% - 10px)` }}>
            <div className="w-5 h-5 rounded-full bg-danger border-2 border-white shadow-lg cursor-ew-resize" />
          </div>
          {/* Good threshold handle */}
          <div className="absolute inset-y-0 flex flex-col items-center justify-center" style={{ left: `calc(${goodPct}% - 10px)` }}>
            <div className="w-5 h-5 rounded-full bg-success border-2 border-white shadow-lg cursor-ew-resize" />
          </div>
        </div>

        {/* Drag labels */}
        <div className="flex justify-between mt-2 text-[10px] text-tx3">
          <span>{t('pg_cust.dragToAdjustThe')}</span>
          <span>{t('pg_cust.dragToAdjustThe2')}</span>
        </div>

        {/* Scale */}
        <div className="flex justify-between mt-3 text-[9px] md:text-[10px] text-tx3 overflow-x-auto">
          {scaleValues.map(v => <span key={v} className="whitespace-nowrap">{v}</span>)}
        </div>

        {/* Current values */}
        <div className="flex justify-center gap-4 md:gap-8 mt-4">
          <div className="text-center">
            <div className="text-xl md:text-2xl font-bold text-danger">{critical.toFixed(1)} dBm</div>
            <div className="text-[10px] text-tx3 mt-0.5">{t('pg_cust.criticalThreshold')}</div>
          </div>
          <div className="text-center">
            <div className="text-xl md:text-2xl font-bold text-success">{good.toFixed(1)} dBm</div>
            <div className="text-[10px] text-tx3 mt-0.5">{t('pg_cust.goodThreshold')}</div>
          </div>
        </div>
      </div>

      {/* Range inputs for precise control */}
      <div className="grid grid-cols-2 gap-4 mb-6">
        <div>
          <label className="text-xs text-tx3 mb-1 block">{t('pg_cust.criticalThresholdDbm')}</label>
          <input type="number" step="0.5" value={critical} min={MIN_VAL} max={good - 0.5}
            onChange={e => { setCritical(parseFloat(e.target.value)); setHasChanges(true); }}
            className="w-full px-3 py-2 rounded-lg bg-glass border border-brd text-sm focus:border-accent focus:outline-none" />
        </div>
        <div>
          <label className="text-xs text-tx3 mb-1 block">{t('pg_cust.goodThresholdDbm')}</label>
          <input type="number" step="0.5" value={good} min={critical + 0.5} max={MAX_VAL}
            onChange={e => { setGood(parseFloat(e.target.value)); setHasChanges(true); }}
            className="w-full px-3 py-2 rounded-lg bg-glass border border-brd text-sm focus:border-accent focus:outline-none" />
        </div>
      </div>

      {/* Zone descriptions */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <Card className="border-success/20" bodyClassName="p-4">
          <div className="flex items-center gap-2 mb-1">
            <CheckCircle size={16} className="text-success" />
            <h4 className="text-sm font-semibold text-success">Good</h4>
          </div>
          <p className="text-xs text-tx2">Signal power is optimal when it's greater than or equal to {good.toFixed(1)} dBm</p>
        </Card>
        <Card className="border-warning/20" bodyClassName="p-4">
          <div className="flex items-center gap-2 mb-1">
            <AlertTriangle size={16} className="text-warning" />
            <h4 className="text-sm font-semibold text-warning">Warning</h4>
          </div>
          <p className="text-xs text-tx2">Signal is acceptable but needs monitoring when between {critical.toFixed(1)} dBm and {good.toFixed(1)} dBm</p>
        </Card>
        <Card className="border-danger/20" bodyClassName="p-4">
          <div className="flex items-center gap-2 mb-1">
            <AlertCircle size={16} className="text-danger" />
            <h4 className="text-sm font-semibold text-danger">Critical</h4>
          </div>
          <p className="text-xs text-tx2">Signal is poor and needs attention when less than {critical.toFixed(1)} dBm</p>
        </Card>
      </div>
    </div>
  );
}

function RxColorsTab() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { data, isLoading } = useQuery({ queryKey: ['rx-colors'], queryFn: api.getRxColors });
  const [ranges, setRanges] = useState<RxColorRange[]>([]);
  const [hasChanges, setHasChanges] = useState(false);

  useEffect(() => {
    if (data?.ranges) { setRanges(data.ranges); setHasChanges(false); }
  }, [data]);

  const saveMutation = useMutation({
    mutationFn: () => api.saveRxColors(ranges),
    onSuccess: () => { toast.success(t('pg_cust.rxColourRangesSaved')); queryClient.invalidateQueries({ queryKey: ['rx-colors'] }); setHasChanges(false); },
    onError: (e: Error) => toast.error(e.message),
  });

  const colorOptions = [
    { value: 'green', label: 'Green', class: 'bg-success/10 text-success' },
    { value: 'yellow', label: 'Yellow', class: 'bg-warning/10 text-warning' },
    { value: 'red', label: 'Red', class: 'bg-danger/10 text-danger' },
    { value: 'blue', label: 'Blue', class: 'bg-rx-blue/10 text-rx-blue' },
    { value: 'purple', label: 'Purple', class: 'bg-rx-purple/10 text-rx-purple' },
    { value: 'orange', label: 'Orange', class: 'bg-rx-orange/10 text-rx-orange' },
    { value: 'gray', label: 'Gray', class: 'bg-rx-gray/10 text-rx-gray' },
  ];

  const updateRange = (i: number, field: keyof RxColorRange, value: string | number) => {
    const next = [...ranges];
    next[i] = { ...next[i], [field]: value };
    setRanges(next); setHasChanges(true);
  };

  const addRange = () => {
    setRanges([...ranges, { min: -99, max: -30, color: 'gray', label: '' }]);
    setHasChanges(true);
  };

  const removeRange = (i: number) => {
    setRanges(ranges.filter((_, idx) => idx !== i));
    setHasChanges(true);
  };

  if (isLoading) return <div className="p-6 text-tx3 text-sm">{t('pg_cust.loading')}</div>;

  return (
    <div className="p-4 md:p-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between mb-6 gap-3">
        <h3 className="text-sm font-semibold flex items-center gap-2"><Palette size={16} className="text-accent" /> {t('pg_cust.rxPowerColourRanges')}</h3>
        <div className="flex items-center gap-2">
          <Button variant="secondary" icon={<Plus size={14} />} onClick={addRange}>{t('pg_cust.addRange')}</Button>
          <Button variant="primary" icon={<Save size={14} />} onClick={() => saveMutation.mutate()}
            disabled={!hasChanges} loading={saveMutation.isPending}>
            Save
          </Button>
        </div>
      </div>

      <p className="text-xs text-tx3 mb-4">{t('pg_cust.setColourRangesFor')}</p>

      <div className="space-y-3">
        {ranges.map((r, i) => {
          const colorOpt = colorOptions.find(c => c.value === r.color);
          return (
            <div key={i} className="flex items-start gap-3 p-3 rounded-xl bg-glass border border-brd">
              {/* nomor + hapus ditumpuk di kiri: kolom isian dapat ruang penuh di HP */}
              <div className="flex flex-col items-center gap-2 flex-shrink-0 sm:flex-row-reverse sm:order-last sm:mt-4">
                <div className={cn('w-8 h-8 rounded-lg flex items-center justify-center text-xs font-bold sm:hidden', colorOpt?.class || colorOptions[2].class)}>
                  {i + 1}
                </div>
                <button onClick={() => removeRange(i)} aria-label="Hapus rentang"
                  className="p-2 rounded-lg hover:bg-danger/10 text-tx3 hover:text-danger transition-colors">
                  <Trash2 size={16} />
                </button>
              </div>
              <div className={cn('hidden sm:flex w-8 h-8 mt-4 rounded-lg items-center justify-center text-xs font-bold flex-shrink-0 order-first', colorOpt?.class || colorOptions[2].class)}>
                {i + 1}
              </div>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 flex-1 min-w-0 order-none">
                <div className="min-w-0">
                  <label className="text-[10px] text-tx3 block mb-0.5">Min (dBm)</label>
                  <input type="number" step="0.5" value={r.min}
                    onChange={e => updateRange(i, 'min', parseFloat(e.target.value))}
                    className="w-full min-w-0 px-2 py-1.5 rounded-lg bg-glass border border-brd text-sm focus:border-accent focus:outline-none" />
                </div>
                <div className="min-w-0">
                  <label className="text-[10px] text-tx3 block mb-0.5">Max (dBm)</label>
                  <input type="number" step="0.5" value={r.max}
                    onChange={e => updateRange(i, 'max', parseFloat(e.target.value))}
                    className="w-full min-w-0 px-2 py-1.5 rounded-lg bg-glass border border-brd text-sm focus:border-accent focus:outline-none" />
                </div>
                <div className="min-w-0">
                  <label className="text-[10px] text-tx3 block mb-0.5">{t('pg_cust.colour')}</label>
                  <select value={r.color} onChange={e => updateRange(i, 'color', e.target.value)}
                    className="w-full min-w-0 px-2 py-1.5 rounded-lg bg-glass border border-brd text-sm focus:border-accent focus:outline-none">
                    {colorOptions.map(c => <option key={c.value} value={c.value}>{c.label}</option>)}
                  </select>
                </div>
                <div className="min-w-0">
                  <label className="text-[10px] text-tx3 block mb-0.5">Label</label>
                  <input type="text" value={r.label || ''} placeholder={t('pg_cust.eGGood')}
                    onChange={e => updateRange(i, 'label', e.target.value)}
                    className="w-full min-w-0 px-2 py-1.5 rounded-lg bg-glass border border-brd text-sm focus:border-accent focus:outline-none" />
                </div>
              </div>
            </div>
          );
        })}
      </div>

      {/* Preview */}
      <div className="mt-6">
        <h4 className="text-xs font-semibold text-tx3 uppercase mb-3">{t('pg_cust.preview')}</h4>
        <div className="flex flex-wrap gap-2">
          {[-15, -18, -20, -22, -24, -25, -26, -27, -28, -29, -30, -32].map(val => {
            let colorClass = 'bg-rx-gray/10 text-rx-gray';
            for (const r of ranges) {
              if (val >= r.min && val < r.max) {
                const opt = colorOptions.find(c => c.value === r.color);
                colorClass = opt?.class || colorClass;
                break;
              }
            }
            return (
              <span key={val} className={cn('inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-sm font-mono font-medium', colorClass)}>
                {val.toFixed(2)} dBm
              </span>
            );
          })}
        </div>
      </div>
    </div>
  );
}

// ─── Timezone Tab ───

const COMMON_TIMEZONES = [
  { value: 'Asia/Jakarta', label: 'Asia/Jakarta (WIB, UTC+7)' },
  { value: 'Asia/Makassar', label: 'Asia/Makassar (WITA, UTC+8)' },
  { value: 'Asia/Jayapura', label: 'Asia/Jayapura (WIT, UTC+9)' },
  { value: 'Asia/Singapore', label: 'Asia/Singapore (SGT, UTC+8)' },
  { value: 'Asia/Kuala_Lumpur', label: 'Asia/Kuala_Lumpur (MYT, UTC+8)' },
  { value: 'Asia/Bangkok', label: 'Asia/Bangkok (ICT, UTC+7)' },
  { value: 'Asia/Manila', label: 'Asia/Manila (PHT, UTC+8)' },
  { value: 'Asia/Tokyo', label: 'Asia/Tokyo (JST, UTC+9)' },
  { value: 'Asia/Hong_Kong', label: 'Asia/Hong_Kong (HKT, UTC+8)' },
  { value: 'Asia/Dubai', label: 'Asia/Dubai (GST, UTC+4)' },
  { value: 'Europe/London', label: 'Europe/London (GMT/BST, UTC+0/+1)' },
  { value: 'Europe/Berlin', label: 'Europe/Berlin (CET, UTC+1)' },
  { value: 'America/New_York', label: 'America/New_York (EST, UTC-5)' },
  { value: 'America/Los_Angeles', label: 'America/Los_Angeles (PST, UTC-8)' },
  { value: 'Australia/Sydney', label: 'Australia/Sydney (AEDT, UTC+11)' },
  { value: 'UTC', label: 'UTC (Coordinated Universal Time)' },
];

function TimezoneTab() {
  const { t } = useTranslation();
  const [timezone, setTimezone] = useState('Asia/Jakarta');
  const [saving, setSaving] = useState(false);
  const [serverTime, setServerTime] = useState('');
  const [vpsTime, setVpsTime] = useState('');

  useEffect(() => {
    fetch('/api/system-config', { credentials: 'include' })
      .then(r => r.json())
      .then(d => {
        if (d.success && d.config?.timezone) setTimezone(d.config.timezone);
      })
      .catch(() => {});
  }, []);

  // Live clock preview
  useEffect(() => {
    const update = () => {
      try {
        const now = new Date();
        setServerTime(now.toLocaleString('id-ID', { timeZone: timezone, hour: '2-digit', minute: '2-digit', second: '2-digit', day: '2-digit', month: 'short', year: 'numeric' }));
        setVpsTime(now.toLocaleString('id-ID', { timeZone: 'UTC', hour: '2-digit', minute: '2-digit', second: '2-digit' }));
      } catch {
        setServerTime('Invalid timezone');
      }
    };
    update();
    const interval = setInterval(update, 1000);
    return () => clearInterval(interval);
  }, [timezone]);

  const handleSave = async () => {
    setSaving(true);
    try {
      const res = await fetch('/api/system-config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        body: JSON.stringify({ timezone }),
      });
      const d = await res.json();
      if (d.success) {
        toast.success(t('pg_cust.timezoneSaved', { tz: timezone }));
        const { setSystemTimezone } = await import('../lib/utils');
        setSystemTimezone(timezone);
      } else {
        toast.error(d.message || t('pg_cust.failedToSaveTimezone'));
      }
    } catch {
      toast.error(t('pg_cust.failedToSaveTimezone'));
    }
    setSaving(false);
  };

  return (
    <div className="p-4 md:p-6 space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold flex items-center gap-2"><Clock size={16} className="text-accent" /> {t('pg_cust.systemTimezone')}</h3>
          <p className="text-xs text-tx3 mt-1">{t('pg_cust.timezoneUsedForAuto')}</p>
        </div>
        <Button variant="primary" icon={<Save size={14} />} onClick={handleSave} loading={saving}>
          Save Timezone
        </Button>
      </div>

      {/* Timezone selector */}
      <Card bodyClassName="p-4 space-y-4">
        <div>
          <Select
            label={t('pg_cust.selectTimezone')}
            value={timezone}
            onChange={e => setTimezone(e.target.value)}
            options={COMMON_TIMEZONES}
          />
        </div>

        {/* Live time preview */}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-2">
          <div className="p-3 rounded-lg bg-glass/50 border border-brd/50">
            <div className="text-xs text-tx3 mb-1 flex items-center gap-1.5"><Globe size={12} /> {t('pg_cust.selectedTimezone')}</div>
            <div className="text-lg font-mono font-semibold text-accent">{serverTime || '...'}</div>
            <div className="text-xs text-tx3 mt-1">{timezone}</div>
          </div>
          <div className="p-3 rounded-lg bg-glass/50 border border-brd/50">
            <div className="text-xs text-tx3 mb-1 flex items-center gap-1.5"><Clock size={12} /> VPS (UTC)</div>
            <div className="text-lg font-mono font-semibold text-tx3">{vpsTime || '...'}</div>
            <div className="text-xs text-tx3 mt-1">{t('pg_cust.serverTime')}</div>
          </div>
        </div>
      </Card>

      {/* Info */}
      <Card className="border-accent/20 bg-accent/5" bodyClassName="p-4">
        <h4 className="text-xs font-semibold text-accent mb-2 flex items-center gap-1.5"><AlertCircle size={14} /> {t('pg_cust.howTheTimezoneAffects')}</h4>
        <ul className="text-xs text-tx3 space-y-1.5 pl-4 list-disc">
          <li><strong>Auto-Backup</strong>{t('pg_cust.theAtTimeSetting')}</li>
          <li><strong>{t('pg_cust.uiDisplay')}</strong>{t('pg_cust.allTimestampsSyncTime')}</li>
          <li><strong>Database</strong>{t('pg_cust.allTimestampsStayStored')}</li>
          <li><strong>{t('pg_cust.vpsTime')}</strong>{t('pg_cust.theVpsRunsIn')}</li>
        </ul>
      </Card>
    </div>
  );
}

/* ─── API Tokens Tab (Fase 5) ─── */
function ApiTokensTab() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const hasPerm = useHasPerm();
  const canManage = hasPerm('manage_api_tokens');
  const [newName, setNewName] = useState('');
  const [newAbilities, setNewAbilities] = useState('*');
  const [newExpiry, setNewExpiry] = useState('');
  const [createdToken, setCreatedToken] = useState('');

  const { data: tokens, isLoading } = useQuery({
    queryKey: ['api-tokens'],
    queryFn: () => api.apiTokensList(),
    enabled: canManage,
  });

  const createMut = useMutation({
    mutationFn: () => api.apiTokenCreate({
      name: newName, abilities: newAbilities,
      expires_days: newExpiry ? parseInt(newExpiry) : undefined,
    }),
    onSuccess: (r) => {
      setCreatedToken(r.data.token);
      setNewName(''); setNewExpiry('');
      qc.invalidateQueries({ queryKey: ['api-tokens'] });
      toast.success(t('pg_cust.tokenCreatedCopyIt'));
    },
    onError: () => toast.error(t('pg_cust.failedToCreateToken')),
  });

  const revokeMut = useMutation({
    mutationFn: (id: number) => api.apiTokenRevoke(id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['api-tokens'] }); toast.success(t('pg_cust.tokenRevoked')); },
  });

  if (!canManage) return <div className="p-4 text-xs text-tx3">{t('pg_cust.youDonTHave')}</div>;

  return (
    <div className="p-4 md:p-6 space-y-4">
      <div>
        <h3 className="text-sm font-semibold flex items-center gap-2 mb-1"><Key size={16} className="text-accent" /> API Tokens (REST v1)</h3>
        <p className="text-xs text-tx3 mb-3">{t('pg_cust.tokensForExternalIntegrations')} <code className="text-accent">Bearer snms_...</code></p>
      </div>

      {/* Create form */}
      <div className="p-3 rounded-lg bg-glass space-y-2">
        <div className="text-xs font-semibold">{t('pg_cust.createNewToken')}</div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
          <input value={newName} onChange={e => setNewName(e.target.value)} placeholder={t('pg_cust.nameEGBilling')}
            className="px-2 py-1.5 text-xs rounded bg-surface border border-brd focus:border-accent outline-none" />
          <input value={newAbilities} onChange={e => setNewAbilities(e.target.value)} placeholder={t('pg_cust.abilitiesAll')}
            className="px-2 py-1.5 text-xs rounded bg-surface border border-brd focus:border-accent outline-none" />
          <input value={newExpiry} onChange={e => setNewExpiry(e.target.value)} placeholder={t('pg_cust.expiresDaysEmptyPermanent')}
            type="number" className="px-2 py-1.5 text-xs rounded bg-surface border border-brd focus:border-accent outline-none" />
        </div>
        <Button variant="primary" icon={<Plus size={14} />} onClick={() => createMut.mutate()} disabled={!newName || createMut.isPending}>
          {createMut.isPending ? 'Membuat…' : 'Buat Token'}
        </Button>
        {createdToken && (
          <div className="p-2 rounded bg-success/10 border border-success/30">
            <div className="text-xs text-success font-semibold mb-1">{t('pg_cust.tokenCreatedCopyIt2')}</div>
            <code className="text-xs text-tx1 break-all font-mono">{createdToken}</code>
            <button onClick={() => { navigator.clipboard.writeText(createdToken); toast.success(t('pg_cust.copied')); }} className="ml-2 text-xs text-accent">{t('pg_cust.copy')}</button>
          </div>
        )}
      </div>

      {/* Token list */}
      {isLoading ? <div className="text-xs text-tx3">{t('pg_cust.loading2')}</div> : (
        <>
        {/* HP: kartu per token (tabel 8 kolom tidak muat) */}
        <div className="md:hidden space-y-2">
          {(tokens?.data || []).map(tok => (
            <div key={tok.id} className="p-3 rounded-xl bg-glass border border-brd text-xs space-y-1.5">
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="font-medium text-sm truncate">{tok.name}</div>
                  <div className="font-mono text-tx3">{tok.prefix}…</div>
                </div>
                {tok.revoked ? <span className="text-danger flex-shrink-0">{t('pg_cust.revoked')}</span> : <span className="text-success flex-shrink-0">{t('pg_cust.active')}</span>}
              </div>
              <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-tx3">
                <div>Abilities: <code className="text-tx2 break-all">{tok.abilities}</code></div>
                <div>User: <span className="text-tx2">{tok.user}</span></div>
                <div>{t('pg_cust.lastUsed')}: <span className="text-tx2">{tok.last_used_at ? new Date(tok.last_used_at).toLocaleString('id-ID') : '—'}</span></div>
                <div>{t('pg_cust.expires')}: <span className="text-tx2">{tok.expires_at ? new Date(tok.expires_at).toLocaleString('id-ID') : 'permanent'}</span></div>
              </div>
              {!tok.revoked && (
                <div className="text-right">
                  <button onClick={() => { if (confirm(`Cabut token "${tok.name}"?`)) revokeMut.mutate(tok.id); }}
                    className="text-danger hover:underline text-xs">{t('pg_cust.revoke')}</button>
                </div>
              )}
            </div>
          ))}
          {(tokens?.data || []).length === 0 && <div className="py-4 text-center text-xs text-tx3">{t('pg_cust.noTokensYet')}</div>}
        </div>
        <div className="hidden md:block overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-tx3 border-b border-brd">
                <th className="text-left py-2 px-2">{t('pg_cust.name')}</th>
                <th className="text-left py-2 px-2">Prefix</th>
                <th className="text-left py-2 px-2">Abilities</th>
                <th className="text-left py-2 px-2">User</th>
                <th className="text-left py-2 px-2">{t('pg_cust.lastUsed')}</th>
                <th className="text-left py-2 px-2">{t('pg_cust.expires')}</th>
                <th className="text-left py-2 px-2">Status</th>
                <th className="text-right py-2 px-2">{t('pg_cust.actions')}</th>
              </tr>
            </thead>
            <tbody>
              {(tokens?.data || []).map(tok => (
                <tr key={tok.id} className="border-b border-brd/50 hover:bg-glass/50">
                  <td className="py-2 px-2 font-medium">{tok.name}</td>
                  <td className="py-2 px-2 font-mono text-tx3">{tok.prefix}…</td>
                  <td className="py-2 px-2"><code className="text-tx3">{tok.abilities}</code></td>
                  <td className="py-2 px-2">{tok.user}</td>
                  <td className="py-2 px-2 text-tx3">{tok.last_used_at ? new Date(tok.last_used_at).toLocaleString('id-ID') : '—'}</td>
                  <td className="py-2 px-2 text-tx3">{tok.expires_at ? new Date(tok.expires_at).toLocaleString('id-ID') : 'permanent'}</td>
                  <td className="py-2 px-2">
                    {tok.revoked ? <span className="text-danger">{t('pg_cust.revoked')}</span> : <span className="text-success">{t('pg_cust.active')}</span>}
                  </td>
                  <td className="py-2 px-2 text-right">
                    {!tok.revoked && (
                      <button onClick={() => { if (confirm(`Cabut token "${tok.name}"?`)) revokeMut.mutate(tok.id); }}
                        className="text-danger hover:underline text-xs">{t('pg_cust.revoke')}</button>
                    )}
                  </td>
                </tr>
              ))}
              {(tokens?.data || []).length === 0 && (
                <tr><td colSpan={8} className="py-4 text-center text-tx3">{t('pg_cust.noTokensYet')}</td></tr>
              )}
            </tbody>
          </table>
        </div>
        </>
      )}

      {/* API docs hint */}
      <div className="p-3 rounded-lg bg-glass text-xs text-tx3">
        <div className="font-semibold mb-1">{t('pg_cust.availableEndpoints')}</div>
        <code className="block text-tx2">GET /api/v1/onus?olt_id=&status=&search=&page=&per_page=</code>
        <code className="block text-tx2">GET /api/v1/onus/{`<id>`}</code>
        <code className="block text-tx2">GET /api/v1/olts</code>
        <code className="block text-tx2">GET /api/v1/olts/{`<id>`}</code>
        <code className="block text-tx2">GET /api/v1/alerts?limit=</code>
        <code className="block text-tx2">GET /api/v1/link-states?olt_id=</code>
        <div className="mt-1">Abilities: <code>onus:read</code>, <code>olts:read</code>, <code>alerts:read</code>{t('pg_cust.or')} <code>*</code></div>
      </div>
    </div>
  );
}
