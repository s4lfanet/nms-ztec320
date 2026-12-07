# Frontend Slop Cleanup — Audit & Hasil

Branch: `chore/frontend-slop-cleanup` (dari main 8ca700f). Hanya presentasi; tanpa perubahan backend/API/payload/CLI/template/rollback.

## Temuan (sebelum) dan perbaikan
| Temuan | Lokasi | Tindakan |
|---|---|---|
| 12 toggle password pakai emoji 🙈/👁 | pages/RegisterWizard.tsx | Diganti ikon Lucide Eye/EyeOff + aria-label (`a11y.togglePassword`) |
| Emoji di label opsi mode WAN | pages/ProvisionWizard.tsx | Emoji dihapus |
| Emoji lonceng di panduan | data/guides.ts | Diganti teks "Ikon lonceng" |
| shadow-xl/2xl berat | RackDiagram, SearchPalette, PushPrompt, ActionMenu, ViewOnu, dll | Dinormalkan ke shadow-lg |
| rounded-2xl berlebihan | idem | Dinormalkan ke rounded-xl |
| Blur/backdrop | — | 0 sisa |
| Gradient dekoratif | LeafletMap (1, fungsional peta) | Dibiarkan |
| Inline style 152 | RackDiagram 54, ZteRackDiagram 19, FtthInfrastructure 12, dll | Dibiarkan: lebar/warna dinamis (data), bukan dekorasi |
| `glass-card` 76 pemakaian | banyak halaman | Kelas sudah datar di noc.css; tidak diubah |
| text-[10px] 279 | banyak | Belum diubah (risiko tata letak); sisa |
| ESLint 217 masalah | pra-ada | Tidak diperluas |

Indikator operasional (LOS, online/offline, alarm, port) dipertahankan.

## Provisioning Wizard (ditinjau via screenshot 1440 & 390)
Stepper jelas (desktop bernomor, mobile "Langkah n dari 4" + progress), kartu OLT dengan status, tombol Lanjut/Kembali, tanpa overflow horizontal (10/10 halaman wizard OK).

## QA
- tsc: lulus · vitest: 13 file / 49 tes lulus · build: lulus
- Belum: Playwright regresi penuh, light/dark per halaman, kontras.

## Tema terang (revisi)
Latar dilembutkan agar tidak terlalu terang: bg-primary #E9EDF2, surface/card #F6F8FA (bukan putih murni), border #D3DAE3, text-3 #566477 (kontras ≥5.1:1 di atas bg-primary).

## QA lanjutan
- ESLint: sebelum 217 (181 error, 36 warn) → sesudah 217 (sama; tidak ada regresi)
- Playwright ui_check: 32 halaman × 6 lebar, tanpa overflow horizontal
- Screenshot tema terang 43 rute ditinjau (contact sheet)
