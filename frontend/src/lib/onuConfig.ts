import i18n from '../i18n';
import { confirm } from '../components/ConfirmDialog';

/**
 * fetch untuk endpoint konfigurasi ONU lewat OMCI (CLI OLT). Bila server menjawab 409
 * `owner_conflict` (domain terakhir diubah lewat Native ACS), minta konfirmasi lalu kirim ulang
 * dengan `override_owner`. 409 `onu_locked` dikembalikan apa adanya (pesan server ditampilkan pemanggil).
 */
export async function fetchOmciConfig(url: string, init: RequestInit): Promise<Response> {
  const res = await fetch(url, init);
  if (res.status !== 409) return res;
  const data = await res.clone().json().catch(() => null) as { error_code?: string; message?: string } | null;
  if (data?.error_code !== 'owner_conflict') return res;
  const ok = await confirm({
    title: i18n.t('acsn.ownerTitle'), message: data.message || '', confirmLabel: i18n.t('acsn.ownerContinue'), variant: 'warning',
  });
  if (!ok) return res;
  let body: Record<string, unknown> = {};
  try { body = init.body ? JSON.parse(String(init.body)) : {}; } catch { /* bukan JSON */ }
  const headers = { ...(init.headers as Record<string, string> | undefined), 'Content-Type': 'application/json' };
  return fetch(url, { ...init, headers, body: JSON.stringify({ ...body, override_owner: true }) });
}
