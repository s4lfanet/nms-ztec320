# Changelog Redesign Frontend

## Fase 1 — Fondasi desain
- Baru `src/noc.css`: token warna gelap/terang sesuai spesifikasi, radius 6/8/12, tipografi teknis, kartu/tombol/input/badge/tabel/sidebar/topbar/dialog datar, gerak ≤ 200 ms + reduced-motion.
- Font Inter & JetBrains Mono dipasang lokal (`@fontsource-variable`); tautan Google Fonts dihapus dari `index.html` (aman untuk Windows/LAN offline).
- Dihapus: `glass.css`, `aurora.css`, `stores/appearance.ts` (+ tes), tombol "gaya" ✨ di Topbar & Sidebar.
- Topbar: kolom cari kini bergaya sendiri (sebelumnya bergantung CSS aurora); popover notifikasi & menu pengguna berlatar solid.

## Fase 2 — Shell aplikasi
- Sidebar 240 px / 64 px saat ciut (sebelumnya 260/70); pilihan ciut/buka tersimpan di `localStorage` (`sidebar-collapsed`); tooltip pada menu saat ciut sudah ada (`title`).
- Topbar: indikator status WebSocket (ikon + teks: aktif / menyambung ulang / putus) lewat `useDashboardWsStatus()`; ikon pencarian tidak lagi bergantung CSS aurora.
- Nav bawah HP: efek zoom pada ikon aktif dihapus; target sentuh tetap ≥ 44 px (tinggi 56 px).
- Login: satu panel polos di tengah (merek + form). Dihapus: medan serat animasi, headline pemasaran, titik cahaya, dan CSS pendukungnya di `lightpath.css`.
- Latar `app-mesh-bg` dihapus dari AppShell.
- Tidak ditambahkan: indikator "status sinkronisasi" di topbar — belum ada endpoint ringan yang mendukungnya; dicatat untuk fase 4.

## Fase 3 — Halaman inti (sebagian)
- Semua ONU: state error + tombol coba lagi (sebelumnya halaman bisa crash bila API gagal), header tabel menempel saat di-scroll (tinggi dibatasi ke viewport di desktop), judul kolom berhuruf biasa. Cek audit: pencarian, urut, paginasi, filter status/OLT/slot/PON, kolom RX ONU, N/A (bukan 0 dBm), aksi per baris, dan skeleton sudah ada dan dipertahankan.
- `ErrorState` kini ikut terjemahan (`common.loadFailed/loadFailedHint/retry`).
- Global (`noc.css`): judul kolom tabel di semua halaman tanpa KAPITAL; chip filter/status bersudut 6 px, bukan pil.
- Tidak ada perubahan API, filter, atau logika provisioning.

### Belum / catatan fase 3
- Filter vendor ONU dan menu klik-kanan tidak ditambahkan (data vendor per ONU belum ada di API daftar; menu aksi per baris sudah ada).
- Badge koneksi OLT (CLI/SNMP) dan beberapa elemen lain masih berbentuk pil karena memakai `rounded-full` langsung di TSX (±180 tempat) — dirapikan per halaman di fase berikutnya.
- Chassis/PON/uplink/wizard hanya mendapat gaya global; belum dirombak per halaman.

## Fase 4 — Monitoring, FTTH, alert
- Topbar: indikator "Sinkron <waktu>" (sinkronisasi OLT terakhir, memakai cache `['dashboard']` — satu permintaan saat halaman dimuat, tanpa polling baru); berubah amber bila > 30 menit. Tampil mulai lebar `xl`, disembunyikan bila belum ada data sinkron.
- Dialog/sheet: radius 12 px (`rounded-xl`) menggantikan `rounded-2xl` di 7 tempat; badge status kecil 9–10 px berbentuk pil → persegi 4 px, teks 11 px; efek `hover:scale` dekoratif pada sel core/port dihapus.
- Audit: Insiden, Detail insiden, Riwayat alert, Trafik, dan Peta FTTH sudah memakai marker/titik fungsional tanpa glow; tidak ada perubahan struktur. Peta Leaflet tidak dapat dirender di sandbox uji (tile butuh internet), jadi tampilan peta belum diverifikasi visual.
- Belum: bedakan status alert aktif/acknowledged/resolved di UI di luar yang sudah ada; panel lapisan peta yang dapat dilipat dan layar penuh belum diaudit.

## Fase 5 — Integrasi & administrasi
- Diaudit visual (dark, 1440 px): Manajemen User, Kustomisasi, Mikrotik, AI Agent, Update Sistem, Log Aktivitas. Semua sudah memakai kartu datar, input/tombol/badge dari lapisan `noc.css`, tabel header tidak kapital, tanpa glow/gradien.
- Tidak ada perubahan kode di fase ini: gaya global fase 1–4 sudah mencakup halaman-halaman tersebut. Tes: tsc bersih, vitest 49 lulus.
- Belum diaudit visual: mode terang per halaman, WhatsApp/Telegram, Cloudflare, Template, TR069, Auto-provision, Profil (dicek di fase 7).
- Catatan: ikon header halaman (AI Agent, Update) masih berupa kotak berlatar biru muda; tidak berbahaya, bisa diseragamkan di fase 7.

## Fase 6 — Responsif, aksesibilitas, performa
- Responsif: 32 halaman × 6 lebar (360, 390, 768, 1024, 1440, 1920) tidak ada scroll horizontal.
- Aksesibilitas: audit otomatis di 390 px menemukan tombol ikon tanpa nama. Diberi label: tombol menu (HP), menu akun, naik/turun kolom di Kustomisasi, hapus di kartu ONU. Kunci i18n baru `a11y.*` (id/en sama). Fokus keyboard sudah ada lewat `*:focus-visible` global; reduced-motion sudah dihormati.
- Performa: build berhasil; chunk terbesar AreaChart (recharts) ±321 KB, utils ±329 KB, Terminal ±288 KB — semuanya sudah dipecah per halaman. Tidak ada optimasi baru.
- Sisa: 10 tombol ikon pada satu halaman (tombol status hijau), 4 checkbox read-only, 2 input kecil belum berlabel; 1 target sentuh < 32 px. PWA/offline dan kontras warna belum diuji di perangkat nyata.

## Fase 7 — QA akhir
- Label KAPITAL dan tracking lebar dihapus di semua halaman (tersisa 5 badge tipe/protokol); kelas `glow-accent` pada tombol dan gradien avatar dihapus.
- Laporan: `FRONTEND_REGRESSION_REPORT.md`, `FRONTEND_REDESIGN_FINAL_REPORT.md`. Screenshot sebelum/sesudah (dark/light × desktop/HP) di `docs/redesign-shots/`.

## Penyelesaian sisa pekerjaan
- Badge pil → persegi 4–6 px; label rack tanpa tracking; `bg-black/xx` → `bg-glass`.
- ONU: filter merek (backend `vendor` di `/api/all-onus`) dan menu klik-kanan baris.
- Peta FTTH: tombol tampil/sembunyi lapisan per tipe dan layar penuh.
- i18n baru: `allOnus.vendor*`, `allOnus.ctx*`, `allOnus.copiedValue`, `cmp_map.showLayer/hideLayer/fullscreen/exitFullscreen`.
