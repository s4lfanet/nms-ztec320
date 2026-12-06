# Changelog Redesign Frontend

## Fase 1 — Fondasi desain
- Baru `src/noc.css`: token warna gelap/terang sesuai spesifikasi, radius 6/8/12, tipografi teknis, kartu/tombol/input/badge/tabel/sidebar/topbar/dialog datar, gerak ≤ 200 ms + reduced-motion.
- Font Inter & JetBrains Mono dipasang lokal (`@fontsource-variable`); tautan Google Fonts dihapus dari `index.html` (aman untuk Windows/LAN offline).
- Dihapus: `glass.css`, `aurora.css`, `stores/appearance.ts` (+ tes), tombol "gaya" ✨ di Topbar & Sidebar.
- Topbar: kolom cari kini bergaya sendiri (sebelumnya bergantung CSS aurora); popover notifikasi & menu pengguna berlatar solid.
