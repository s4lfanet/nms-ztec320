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
