import { create } from 'zustand';

/**
 * Gaya tampilan — terpisah dari mode gelap/terang (stores/theme.ts).
 * `aurora` = latar gradasi biru, sidebar/topbar kaca mengambang (aurora.css).
 * `classic` = tampilan sebelumnya. Disimpan di localStorage per perangkat.
 */
export type Appearance = 'aurora' | 'classic';

const STORAGE_KEY = 'ui-style';
const VALID: Appearance[] = ['aurora', 'classic'];

function applyClass(a: Appearance) {
  document.documentElement.classList.toggle('aurora', a === 'aurora');
}

function readStored(): Appearance {
  try {
    const v = localStorage.getItem(STORAGE_KEY) as Appearance | null;
    if (v && VALID.includes(v)) return v;
  } catch { /* localStorage bisa tidak tersedia */ }
  return 'aurora';
}

interface AppearanceState {
  style: Appearance;
  set: (a: Appearance) => void;
  toggle: () => void;
}

export const useAppearance = create<AppearanceState>((set, get) => ({
  style: 'aurora',
  set: (a) => {
    if (!VALID.includes(a)) a = 'aurora';
    applyClass(a);
    try { localStorage.setItem(STORAGE_KEY, a); } catch { /* abaikan */ }
    set({ style: a });
  },
  toggle: () => get().set(get().style === 'aurora' ? 'classic' : 'aurora'),
}));

/** Panggil sekali di main.tsx sebelum render agar tidak berkedip. */
export function initAppearance(): void {
  const a = readStored();
  applyClass(a);
  useAppearance.setState({ style: a });
}
