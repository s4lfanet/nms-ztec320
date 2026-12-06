# Audit Frontend — Redesign "Industrial Network Console"

Tanggal: 2026-12-06 · Basis: `main` @ c604270 · Branch: `feat/frontend-enterprise-noc-redesign`

## 1. Stack aktual
React 19 · Vite 8 · TypeScript 6 · Tailwind v4 (`@tailwindcss/vite`) · react-query 5 · zustand · react-router 7 · recharts 3 · Leaflet · lucide-react (+ 2 impor FontAwesome) · vite-plugin-pwa (mode `prompt`). Tidak ada rewrite framework yang diperlukan.

## 2. Ukuran
- 42 `<Route>` di `App.tsx`; 34 halaman di `src/pages` (~39.6 rb baris TSX+CSS total).
- Halaman terbesar: RegisterWizard 2.5 rb, AlertSettings 2.4 rb, ViewOnu 2.3 rb, FtthInfrastructure 2.3 rb, OltConfiguration 2.1 rb, OltSettings 1.7 rb.
- Komponen bersama `components/ui`: 23 file (Button, Card, Input, Select, Modal, Sheet, Tabs, Badge, Stepper, DataList, StatusStrip, ActionMenu, Skeleton, EmptyState, ErrorState, Notice, dll.). Hanya 33 impor `components/ui` di seluruh halaman; kelas CSS global (`.glass-card` 74 pemakaian di 31 file, `.btn-*`, `.input-field`, `.data-table`, `.badge`) masih jadi jalur utama.
- Tes: 14 file vitest (53 tes); job CI `ui-responsive` (Playwright, 32 halaman × 6 lebar).

## 3. Temuan styling (sebelum redesign)
| Temuan | Data |
|---|---|
| Lapisan CSS bertumpuk | 7 file: `index`, `glass`, `aurora`, `lightpath`, `feel`, `motion`, `tokens` (≈2.470 baris), tiap "redesign" lama menimpa yang sebelumnya |
| Gradient | 47 di CSS, 26 di TSX |
| `backdrop-filter` / blur | 40 di CSS (glass, aurora) |
| Shadow / glow | 69 + 7 di CSS, 25 + 15 di TSX |
| `!important` | 29 |
| Style inline `style={{}}` | 160 |
| Radius besar / pil (`rounded-2xl/3xl/full`) | 180 di TSX |
| Font | DM Sans + Space Grotesk dari **Google Fonts** (butuh internet; tidak cocok untuk Windows offline/LAN) |
| Tema | `dark`/`light`/`system` sudah ada (`stores/theme.ts`); gaya "aurora/classic" terpisah (gradasi biru, kaca mengambang) |
| Token | `--bg-*`, `--text-*`, `--border-*` di `index.css`; paletnya tidak sesuai spesifikasi baru |

## 4. Karakteristik "AI slop" yang ditemukan
Latar aurora gradasi biru-indigo; sidebar/topbar kaca mengambang dengan blur; kartu glass dengan sheen + shadow besar; glow di menu aktif dan tombol; `stat-tile` dengan radial-gradient sudut; badge pil dengan inset ring; font display Space Grotesk untuk judul aplikasi teknis; animasi "jalur cahaya" dan medan serat dekoratif di login; tombol ✨ pengganti gaya.

## 5. Fitur yang wajib dipertahankan
Seluruh route di `App.tsx` + peta izin (`ROUTE_PERMS`), menu berbasis izin di `Sidebar.tsx`, WebSocket dashboard, PWA update flow (`lib/swUpdate.ts`), wizard register/provision (tanpa mengubah payload/CLI), pemilih ODP, i18n id/en (dijaga tes), RBAC. Backend, API, OID, scheduler, auth: tidak disentuh.

## 6. Baseline sebelum perubahan
- `tsc -b`: lolos · `npm run build`: lolos (vendor-react 222 kB, utils 328 kB) · vitest: 53/53 · ESLint: 214 masalah lama (179 error, 35 warning; tidak ada di CI).
- Uji tata letak 32 halaman: lihat bagian hasil di `FRONTEND_REDESIGN_REGRESSION_REPORT` (dibuat di fase akhir).
- Screenshot before: diambil dari `main` sebelum fase 1 (belum diarsipkan; lihat catatan di PLAN).

## 7. Risiko
1. `.glass-card` dipakai di 31 file — mengubah tampilannya lewat CSS (bukan edit per halaman) lebih aman daripada menyentuh 74 tempat.
2. 160 style inline dan ±180 `rounded-*` di TSX tidak bisa ditimpa dari CSS; dikerjakan per halaman pada fase 3–5.
3. Popover/menu yang bergantung `au-popover`/`au-*` (aurora) harus diberi latar solid sendiri (sudah diperbaiki di Topbar).
4. Tema pengguna (Kustomisasi: warna aksen/kartu) menulis variabel CSS inline; token baru harus tetap dapat ditimpa.
