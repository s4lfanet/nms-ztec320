# Rencana Implementasi Redesign (berdasarkan audit aktual)

Pendekatan: ubah **token dan kelas bersama** dulu (satu tempat, berdampak ke 31 file), baru rapikan halaman satu per satu. Tidak ada perubahan backend/API/izin/WebSocket.

| Fase | Isi | Status |
|---|---|---|
| 0 | Audit, baseline build/test | Selesai |
| 1 | Token Light/Dark sesuai spesifikasi, Inter + JetBrains Mono lokal, lepas glass/aurora/toggle gaya, kartu/tombol/input/badge/tabel/sidebar/topbar datar | Selesai (commit ini) |
| 2 | Shell: sidebar 240/64 px, topbar status WebSocket, nav HP, login polos | Selesai (kecuali status sinkron di topbar → fase 4) |
| 3 | Dashboard, OLT, ONU (sebagian: Semua ONU, gaya global tabel/chip); chassis, wizard belum dirombak per halaman | Sebagian |
| 4 | Peta FTTH, monitoring, alert & insiden (audit + perapian bentuk; status sinkron di topbar) | Sebagian — peta belum diverifikasi visual |
| 5 | Integrasi & administrasi (audit visual 6 halaman; tanpa perubahan kode — gaya global sudah menjangkau) | Selesai |
| 6 | Responsif 360–1920, aksesibilitas (label tombol ikon), PWA & performa (audit) | Selesai sebagian — PWA tidak diuji di perangkat |
| 7 | QA akhir, laporan regresi & akhir, screenshot before/after, perapian label KAPITAL & glow | Selesai (lihat daftar belum diuji) |

Catatan: ±180 `rounded-*` dan 160 style inline di TSX hanya bisa dirapikan per halaman (fase 3–5). Screenshot "before" belum diarsipkan; akan dibuat dari `main` pada fase 7 untuk perbandingan.
