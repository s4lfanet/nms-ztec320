# salfanet-acs — Native TR-069/CWMP ACS

Layanan Rust terpisah untuk Salfanet NMS. Rancangan lengkap:
`docs/acs/INTEGRATION_ARCHITECTURE.md`; status per fase:
`docs/acs/IMPLEMENTATION_PROGRESS.md`.

**Status saat ini (Phase 6): protokol CWMP + penyimpanan Inform.** Inform
disimpan ke tabel `acs_devices`, `acs_device_events`, `acs_parameters` di DB
NMS. Belum ada antrean tugas (Phase 10): setiap sesi diakhiri setelah Inform. Belum dipasang otomatis oleh installer, Docker, atau paket
Windows (Phase 15), jadi tidak berpengaruh pada instalasi produksi.
Rincian protokol: `docs/acs/CWMP_PROTOCOL_IMPLEMENTATION.md`.

## Menjalankan

```bash
cd acs
cargo build --release
ACS_INTERNAL_TOKEN=$(openssl rand -hex 16) \
DATABASE_URL=sqlite:////opt/salfanet-nms/backend/instance/nms.db \
./target/release/salfanet-acs
```

`DATABASE_URL` memakai format yang sama dengan NMS (SQLAlchemy). SQLite dibuka
`mode=rw` — layanan tidak pernah membuat file DB baru dan tidak menjalankan
migrasi. Tabel `acs_*` dibuat NMS (`db.create_all()` saat start, atau Alembic);
`/readyz` melapor `reason: schema` bila belum ada. Setelah mengubah model ACS di
`backend/models.py`, perbarui DDL uji: `cd backend && python acs_schema.py`.

## Konfigurasi

| Variabel | Bawaan | Keterangan |
|---|---|---|
| `ACS_INTERNAL_TOKEN` | — (wajib, ≥24 karakter) | Token Bearer untuk `/api/v1/*` dan `/metrics` |
| `ACS_DATABASE_URL` / `DATABASE_URL` | — (wajib) | `sqlite:////abs/path.db` atau `postgresql://…` |
| `ACS_INTERNAL_BIND` | `127.0.0.1:7549` | Hanya loopback, kecuali `ACS_INTERNAL_ALLOW_NON_LOOPBACK=1` |
| `ACS_DB_MAX_CONNECTIONS` | 5 | 1–64 |
| `ACS_REQUEST_TIMEOUT_SECS` | 30 | 1–600 |
| `ACS_MAX_CONCURRENT` | 256 | Batas permintaan bersamaan |
| `ACS_MAX_BODY_BYTES` | 1048576 | Batas ukuran body |
| `ACS_SHUTDOWN_GRACE_SECS` | 20 | Waktu tunggu penutupan pool saat berhenti |
| `ACS_LOG_FORMAT` | teks | `json` untuk log terstruktur |
| `ACS_LOG` | `info` | Filter `tracing` (mis. `debug`) |
| `ACS_CWMP_BIND` | — (nonaktif) | Alamat endpoint CWMP untuk modem, mis. `0.0.0.0:7547` |
| `ACS_CWMP_USERNAME` / `ACS_CWMP_PASSWORD` | — | Basic auth CPE → ACS (isi keduanya atau tidak sama sekali) |
| `ACS_CWMP_SESSION_TIMEOUT_SECS` | 30 | Sesi idle ditutup (5–600) |
| `ACS_CWMP_MAX_SESSIONS` | 10000 | Inform baru ditolak 503 bila penuh |
| `ACS_CWMP_MAX_RPCS_PER_SESSION` | 256 | Batas permintaan ACS per sesi |

Konfigurasi tidak valid → keluar kode 2 dengan pesan yang jelas.

## Endpoint

| Path | Auth | Isi |
|---|---|---|
| `GET /healthz` | — | `ok` bila proses hidup |
| `GET /readyz` | — | 200 bila `SELECT 1` ke DB berhasil, 503 bila tidak (detail error hanya di log) |
| `GET /metrics` | Bearer | Format teks Prometheus |
| `GET /api/v1/status` | Bearer | Versi, uptime, status DB, status endpoint CWMP |
| `POST /` (port CWMP) | Basic opsional | Endpoint TR-069 untuk modem |

## Pemeriksaan (sama dengan CI)

```bash
cargo fmt --check
cargo clippy --all-targets --locked -- -D warnings
cargo test --locked          # tes PostgreSQL aktif bila ACS_TEST_POSTGRES_URL diset
cargo build --release --locked
cargo audit
```
