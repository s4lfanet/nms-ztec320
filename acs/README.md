# salfanet-acs — Native TR-069/CWMP ACS

Layanan Rust terpisah untuk Salfanet NMS. Rancangan lengkap:
`docs/acs/INTEGRATION_ARCHITECTURE.md`; status per fase:
`docs/acs/IMPLEMENTATION_PROGRESS.md`.

**Status saat ini (Phase 10): protokol CWMP, penyimpanan Inform, antrean tugas.**
Inform disimpan ke tabel `acs_*` di DB NMS; tugas dari `POST /api/v1/tasks`
dikirim ke perangkat pada sesi berikutnya (belum ada Connection Request). Belum dipasang otomatis oleh installer, Docker, atau paket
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
| `CREDENTIAL_ENCRYPTION_KEY` / `SECRET_KEY` | — | Kunci yang sama dengan NMS; untuk mengenkripsi password/PSK di payload tugas. Tanpa ini, tugas berisi rahasia ditolak. |
| `ACS_CWMP_BIND` | — (nonaktif) | Alamat endpoint CWMP untuk modem, mis. `0.0.0.0:7547` |
| `ACS_CWMP_USERNAME` / `ACS_CWMP_PASSWORD` | — | Basic auth CPE → ACS (isi keduanya atau tidak sama sekali) |
| `ACS_CWMP_SESSION_TIMEOUT_SECS` | 30 | Sesi idle ditutup (5–600) |
| `ACS_CWMP_MAX_SESSIONS` | 10000 | Inform baru ditolak 503 bila penuh |
| `ACS_CWMP_MAX_RPCS_PER_SESSION` | 256 | Batas permintaan ACS per sesi |
| `ACS_ENROLMENT` | `open` | `known_only` = hanya perangkat yang sudah ada/disetujui; yang baru ditolak 403 dan masuk daftar tunggu |
| `ACS_CWMP_INFORMS_PER_MIN` | 20 | Inform (awal sesi) per menit per IP; lebih → 429. `0` = mati (perhatikan CPE di balik NAT bersama) |
| `ACS_CWMP_AUTH_FAIL_MAX` | 10 | Kredensial salah sebanyak ini dalam 10 menit → IP diblokir. `0` = mati |
| `ACS_CWMP_AUTH_BLOCK_SECS` | 600 | Lama blokir (10–86400) |
| `ACS_CR_USERNAME` / `ACS_CR_PASSWORD` | — (CR mati) | Kredensial Connection Request (sama di semua modem; isi keduanya) |
| `ACS_CR_ALLOW_CIDRS` | — | Bila diisi, tujuan CR WAJIB di salah satu CIDR (mis. jaringan manajemen) |
| `ACS_CR_DENY_CIDRS` | — | CIDR yang selalu ditolak |
| `ACS_CR_REQUIRE_PEER_MATCH` | `1` | IP di URL CR harus sama dengan IP asal Inform terakhir; `0` untuk mematikan |
| `ACS_CR_TIMEOUT_SECS` | 5 | 1–30 |
| `ACS_CR_MIN_INTERVAL_SECS` | 10 | Jeda minimum CR ke perangkat yang sama |

Konfigurasi tidak valid → keluar kode 2 dengan pesan yang jelas.

## Endpoint

| Path | Auth | Isi |
|---|---|---|
| `GET /healthz` | — | `ok` bila proses hidup |
| `GET /readyz` | — | 200 bila `SELECT 1` ke DB berhasil, 503 bila tidak (detail error hanya di log) |
| `GET /metrics` | Bearer | Format teks Prometheus |
| `GET /api/v1/status` | Bearer | Versi, uptime, status DB, status endpoint CWMP |
| `POST /api/v1/tasks` | Bearer | Buat tugas: `{"device_key", "request": {"rpc": "GetParameterValues", "names": [...]}, "priority", "expires_in_secs", "max_attempts", "idempotency_key", "created_by"}` |
| `GET /api/v1/tasks?device_key=&status=&limit=` | Bearer | Daftar tugas (rahasia disamarkan) |
| `GET /api/v1/tasks/{id}` | Bearer | Detail + hasil RPC |
| `POST /api/v1/tasks/{id}/cancel` | Bearer | Hanya untuk status `queued` (409 bila tidak) |
| `POST /api/v1/devices/{id}/connection-request` | Bearer | Minta modem segera membuka sesi; hasil `sent/auth_failed/unreachable/http_error/blocked/throttled/no_url/not_configured` |
| `GET /api/v1/enrolment` | Bearer | Kebijakan + daftar tunggu `known_only` |
| `POST /api/v1/enrolment/approve` | Bearer | `{"device_key"}` dari daftar tunggu, atau `{"oui","product_class","serial_number"}` untuk mendaftarkan lebih dulu |
| `POST /api/v1/enrolment/dismiss` | Bearer | Hapus entri daftar tunggu |
| `POST /` (port CWMP) | Basic opsional | Endpoint TR-069 untuk modem |

Keamanan: lihat `docs/acs/SECURITY_AUDIT.md`.

## Pemeriksaan (sama dengan CI)

```bash
cargo fmt --check
cargo clippy --all-targets --locked -- -D warnings
cargo test --locked          # tes PostgreSQL aktif bila ACS_TEST_POSTGRES_URL diset
cargo build --release --locked
cargo audit
```
