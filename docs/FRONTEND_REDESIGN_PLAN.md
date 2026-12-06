# Rencana Implementasi Redesign (berdasarkan audit aktual)

Pendekatan: ubah **token dan kelas bersama** dulu (satu tempat, berdampak ke 31 file), baru rapikan halaman satu per satu. Tidak ada perubahan backend/API/izin/WebSocket.

| Fase | Isi | Status |
|---|---|---|
| 0 | Audit, baseline build/test | Selesai |
| 1 | Token Light/Dark sesuai spesifikasi, Inter + JetBrains Mono lokal, lepas glass/aurora/toggle gaya, kartu/tombol/input/badge/tabel/sidebar/topbar datar | Selesai (commit ini) |
| 2 | Shell: sidebar 232–248/64 px + tooltip saat ciut, topbar (breadcrumb, status WebSocket & sinkron, notifikasi, tema, profil), nav bawah HP + safe area, login polos tanpa medan serat/animasi | Berikutnya |
| 3 | Dashboard, OLT, ONU (tabel sticky/filter/kolom, RX ONU vs OLT, N/A ≠ 0), chassis, wizard register/provision | Belum |
| 4 | Peta FTTH, monitoring, alert & insiden | Belum |
| 5 | Integrasi & administrasi | Belum |
| 6 | Responsif 360–1920, PWA, aksesibilitas, performa | Belum |
| 7 | QA akhir, laporan regresi, screenshot before/after | Belum |

Catatan: ±180 `rounded-*` dan 160 style inline di TSX hanya bisa dirapikan per halaman (fase 3–5). Screenshot "before" belum diarsipkan; akan dibuat dari `main` pada fase 7 untuk perbandingan.
