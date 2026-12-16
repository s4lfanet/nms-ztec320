import type { TFunction } from 'i18next';
import { api, ApiError } from './api';
import { confirm } from '../components/ConfirmDialog';

/** Tautkan perangkat ACS ke ONU. Bila salah satunya sudah tertaut (409), tanya dulu lalu ganti. */
export async function linkAcs(deviceId: number, onuId: number, t: TFunction) {
  try {
    return await api.acsMapLink(deviceId, onuId);
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 409) throw e;
    const ok = await confirm({
      title: t('acsn.replaceTitle'),
      message: t('acsn.replaceMsg'),
      confirmLabel: t('acsn.replaceYes'),
      variant: 'warning',
    });
    if (!ok) return { success: false, cancelled: true } as { success: boolean; cancelled?: boolean };
    return api.acsMapLink(deviceId, onuId, true);
  }
}
