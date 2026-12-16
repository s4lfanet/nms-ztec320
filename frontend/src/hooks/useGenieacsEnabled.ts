import { useQuery } from '@tanstack/react-query';
import { api } from '../lib/api';

/** GenieACS eksternal bersifat opsional: `true` bila URL NBI diisi, `false` bila tidak, `undefined` selagi memuat. */
export function useGenieacsEnabled(): boolean | undefined {
  const { data } = useQuery({ queryKey: ['genieacs-status'], queryFn: api.genieacsStatus, staleTime: 5 * 60_000 });
  return data?.configured;
}
