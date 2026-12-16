import type { TFunction } from 'i18next';
import { toast } from '../components/Toast';
import type { AcsCrResult } from './api';

const KNOWN = ['not_configured', 'auth_failed', 'cred_unknown', 'unreachable', 'http_error', 'blocked', 'no_url', 'unavailable', 'throttled'];

/** Toast hasil pengiriman perintah: berhasil dibangunkan, atau antre + ALASAN Connection Request gagal. */
export function crNotify(
  r: { delivery: string; connection_request?: AcsCrResult },
  t: TFunction,
  sentKey: string,
  queuedKey: string,
) {
  if (r.delivery === 'connection_request') { toast.success(t(sentKey)); return; }
  const st = r.connection_request?.status;
  const why = st && KNOWN.includes(st) ? t(`acsn.cr.${st}`) : '';
  if (st && st !== 'throttled' && why) toast.warning(`${t(queuedKey)} — ${why}`);
  else toast.info(t(queuedKey));
}
