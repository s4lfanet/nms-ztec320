# Laporan regresi — redesain frontend

Cabang `feat/frontend-enterprise-noc-redesign` dibanding `main` (c604270).

## Yang diuji
| Pemeriksaan | Hasil |
|---|---|
| `tsc -b` | Bersih |
| vitest | 49 tes lulus (tes tema `appearance` dihapus bersama fiturnya) |
| `npm run build` | Berhasil, `frontend/dist` dibangun ulang |
| Kunci i18n id/en | Identik (diuji vitest) |
| Layout 32 halaman × 6 lebar (360, 390, 768, 1024, 1440, 1920) | Tidak ada scroll horizontal |
| Audit tombol ikon tanpa nama (390 px) | Tombol shell dan satu halaman diperbaiki; sisa kecil tercatat |
| Visual dark+light, desktop+HP | Dashboard dan Semua ONU dibandingkan sebelum/sesudah (`docs/redesign-shots/before_*`, `after_*`) |

## Fungsi yang dipertahankan
Tidak ada perubahan API, rute, izin, atau perintah OLT. Perubahan hanya CSS, kelas Tailwind, shell (sidebar/topbar/login), dan teks i18n. Yang dihapus: toggle gaya tampilan (glass/aurora) beserta penyimpanannya.

## Diuji setelah fase 7
- API `all-onus?vendor=` merespons 200 untuk semua nilai; menu klik-kanan muncul 5 item dan tertutup dengan Esc; layout 32 halaman × 6 lebar tetap lolos; vitest 49 lulus.

## Belum diuji / risiko
- Tombol lapisan & layar penuh peta (data uji tanpa koordinat).
- Peta FTTH (tile butuh internet; tidak bisa dirender di sandbox).
- Mode terang di halaman selain Dashboard/Semua ONU; WhatsApp/Telegram, Cloudflare, Template, TR069, Auto-provision, Profil.
- Indikator "Sinkron" di topbar tidak terlihat dengan data uji.
- WebSocket tidak tersedia di server uji (topbar menampilkan "Menyambung ulang…").
- PWA/offline, kontras warna dengan alat khusus, perangkat nyata, dan aplikasi Windows.
- ESLint: 214 masalah lama, tidak diubah.
