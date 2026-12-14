export type FpState = 'online' | 'partial' | 'down' | 'idle' | 'disabled' | 'unknown';

/** Menentukan status LED port PON dari jumlah ONU. */
export function ponState(adminDown: boolean, total: number, online: number): FpState {
  if (adminDown) return 'disabled';
  if (total <= 0) return 'idle';
  if (online <= 0) return 'down';
  return online >= total ? 'online' : 'partial';
}

/** Menentukan status LED port uplink. */
export function linkState(adminDown: boolean, up: boolean | null | undefined): FpState {
  if (adminDown) return 'disabled';
  if (up === true) return 'online';
  if (up === false) return 'down';
  return 'unknown';
}
