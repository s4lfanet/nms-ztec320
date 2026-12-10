# Progres implementasi Native ACS

Diperbarui setiap PR. Status: ✅ selesai & teruji · 🟡 sebagian · ⏳ belum.
"Teruji" berarti otomatis (unit/integrasi/simulator) kecuali ditulis "fisik".

| Fase | Status | PR | Catatan |
|---|---|---|---|
| 0 — Audit & rancangan | ✅ | #226 | 4 dokumen di `docs/acs/`, simulator legacy disimpan |
| 1 — Kerangka layanan Rust | ✅ | (PR ini) | Lihat rincian di bawah |
| 2 — Protokol CWMP inti | ⏳ | | |
| 5a — Simulator diperbaiki | ⏳ | | |
| 3, 4, 6–17 | ⏳ | | Urutan di `IMPLEMENTATION_ROADMAP.md` |

## Phase 1 — rincian

Dikerjakan: crate `acs/` (`salfanet-acs` 0.1.0, Rust 2024, MSRV 1.88): konfigurasi
dari env dengan validasi (token wajib ≥24, API internal hanya loopback, rentang
angka), normalisasi `DATABASE_URL` gaya SQLAlchemy → sqlx (SQLite `mode=rw`,
`postgresql+driver` → `postgres`), pool SQLx Any (SQLite & PostgreSQL) dengan
`busy_timeout` 5 s, `/healthz`, `/readyz`, `/metrics` (Bearer), `/api/v1/status`
(Bearer, perbandingan waktu-konstan), batas body/timeout/konkurensi, shutdown
halus SIGTERM/Ctrl-C, log teks/JSON tanpa token/password. Job CI `acs`: fmt,
clippy `-D warnings`, test (termasuk Postgres 16 service), build release, `cargo audit`.

Bukti:

- 17 tes (10 unit + 7 integrasi) lulus lokal; tes PostgreSQL dijalankan terhadap
  PostgreSQL 16 lokal dan lulus.
- Biner release (5,7 MB) dijalankan sungguhan: konfigurasi tanpa token / bind
  publik ditolak (exit 2); health/ready/status/metrics benar; token tidak muncul
  di log; SIGTERM → exit 0; RSS ±7,5 MB saat idle.
- `cargo audit`: 2 advisory pada dependensi transitif (`ctutils` RUSTSEC-2026-0385,
  `libsqlite3-sys` RUSTSEC-2026-0459) diperbaiki dengan memperbarui lockfile
  (ctutils 0.4.9, libsqlite3-sys 0.40.0); kini bersih.

Belum (sengaja, fase berikutnya): endpoint CWMP (Phase 2), tabel `acs_*`
(Phase 6), pemasangan di VPS/Docker/Windows (Phase 15). Layanan ini belum
dijalankan oleh instalasi apa pun.
