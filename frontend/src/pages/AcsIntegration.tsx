import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, type AcsProvider } from '../lib/api';
import { toast } from '../components/Toast';
import { useHasPerm } from '../hooks/useHasPerm';
import { useGenieacsEnabled } from '../hooks/useGenieacsEnabled';
import { PageContainer } from '../components/layout/PageContainer';
import { PageHeader } from '../components/layout/PageHeader';
import { Card, LoadingOverlay } from '../components/ui';
import { NativeAcsSettings } from '../components/acs/NativeAcsSettings';
import { AcsBulkOps, GenieAcsHealth, GenieAcsSettings } from '../components/acs/GenieAcsSections';

const CHOICES: AcsProvider[] = ['genieacs', 'native'];

/** Menu Integrasi ACS: pilih GenieACS atau Native ACS, lalu atur yang dipilih saja. */
export function AcsIntegration() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const canManage = useHasPerm()('genieacs_manage');
  const genieacsOn = useGenieacsEnabled();
  const { data } = useQuery({ queryKey: ['acs-provider'], queryFn: api.acsProvider });
  const choose = useMutation({
    mutationFn: api.acsProviderSet,
    onSuccess: () => {
      toast.success(t('acsi.saved'));
      for (const k of ['acs-provider', 'genieacs-status', 'onu-acs']) qc.invalidateQueries({ queryKey: [k] });
    },
    onError: e => toast.error((e as Error).message),
  });
  const provider = data?.provider;
  return (
    <PageContainer>
      <PageHeader title={t('acsi.title')} description={t('acsi.desc')} />
      {!provider ? <LoadingOverlay /> : (
        <div className="space-y-4">
          <Card title={t('acsi.choose')}>
            <div role="radiogroup" aria-label={t('acsi.choose')} className="grid sm:grid-cols-2 gap-2">
              {CHOICES.map(c => (
                <label key={c} className={`flex gap-2 rounded border p-3 cursor-pointer text-sm ${provider === c ? 'border-accent bg-accent/10' : 'border-line'}`}>
                  <input type="radio" name="acs-provider" checked={provider === c} disabled={!canManage || choose.isPending} onChange={() => choose.mutate(c)} />
                  <span><span className="block font-semibold">{t(`acsi.${c}`)}</span><span className="block text-xs text-tx3">{t(`acsi.${c}Desc`)}</span></span>
                </label>
              ))}
            </div>
          </Card>
          {provider === 'native' ? <NativeAcsSettings /> : <><GenieAcsSettings />{genieacsOn && <><GenieAcsHealth /><AcsBulkOps /></>}</>}
        </div>
      )}
    </PageContainer>
  );
}
