# Panduan Deploy Native ACS (Phase 15)

Native ACS adalah layanan Rust (`acs/`) yang **dijalankan NMS sebagai proses anak** dan diatur
dari UI. Tidak ada unit systemd, sudoers, atau langkah manual baru di server: cukup **Apply Update**
lalu aktifkan di **Native ACS → Pengaturan → Layanan Native ACS** (super admin).

GenieACS tetap berjalan seperti sebelumnya; Native ACS berdiri sendiri (tabel & port sendiri).

## Cara kerja

```
salfanet-nms (systemd / Docker / SalfanetNMS.exe)
 └─ thread acs-supervisor (backend/acs_supervisor.py)
     └─ proses salfanet-acs  ← CWMP :7547 (modem)  ·  API internal 127.0.0.1:7549 (NMS)
```

- Pengaturan di SystemConfig (`acs_*`); kata sandi CWMP/Connection Request dan token API internal
  **terenkripsi** (`encrypt_field`), hanya diteruskan lewat environment proses anak.
- Simpan pengaturan → supervisor memulai ulang proses dengan konfigurasi baru (±5 dtk).
- Proses mati → dicatat (kode keluar, log) dan dijalankan lagi dengan jeda 5→60 dtk.
- NMS berhenti/di-restart (Apply Update) → proses ACS ikut berhenti lalu hidup lagi. Modem
  mengulang Inform sendiri; tugas antre tersimpan di DB, tidak hilang.
- Log proses: `backend/instance/logs/acs.log` (diputar di 5 MB), 40 baris terakhir terlihat di UI.

### Sumber biner (urutan)

| # | Sumber | Dipakai di |
|---|---|---|
| 1 | `ACS_BINARY=/path/salfanet-acs` | konfigurasi khusus |
| 2 | Biner bawaan paket: `<_internal>/bin/salfanet-acs.exe`, `/app/bin/salfanet-acs` | Windows ZIP, image Docker |
| 3 | Hasil build lokal `acs/target/release/salfanet-acs` | mesin pengembang |
| 4 | Rilis GitHub `acs-<hash tree acs/>` (diunduh ke `instance/acs-bin/`, **SHA-256 diverifikasi**) | VPS (Linux x86_64) |
| 5 | Biner rilis sebelumnya | sementara rilis baru belum terbit |

Rilis (4) dibangun otomatis oleh workflow **ACS release binary** setiap ada perubahan `acs/` di
`main` (biner statis musl). Hash tree dihitung dari checkout VPS (`git rev-parse HEAD:acs`), jadi
biner selalu cocok dengan kode yang ter-pull. Bila Apply Update dijalankan sebelum CI selesai,
supervisor memakai biner sebelumnya dan mencoba unduh lagi tiap 10 menit (status di UI).
Server ARM / non-Linux tanpa paket: bangun sendiri `cd acs && cargo build --release` (sumber 3).

## VPS (systemd, produksi)

1. **Apply Update** di halaman Update Sistem (atau `bash deploy/update_vps.sh`).
2. Native ACS → Pengaturan → **Layanan Native ACS**:
   - centang *Jalankan layanan Native ACS di server ini*;
   - alamat bind `0.0.0.0` (atau IP antarmuka VLAN manajemen), port CWMP `7547`;
   - **Username & kata sandi CWMP** (acak, ≥ 16 karakter) — sama dengan yang diisi di profil TR-069;
   - kebijakan pendaftaran `open` dulu; ubah ke *Hanya yang disetujui* setelah armada terdaftar;
   - opsional Connection Request: username/kata sandi yang juga ditanam di modem, CIDR jaringan
     manajemen modem.
   - **Simpan** → status *Berjalan* dalam beberapa detik.
3. Firewall: buka TCP 7547 **hanya** dari subnet manajemen modem, contoh
   `ufw allow from 10.20.0.0/16 to any port 7547 proto tcp` (satu-satunya langkah root, sekali).
   Port API internal 7549 hanya mendengar di 127.0.0.1 — jangan dibuka.
4. Arahkan modem: profil TR-069 OLT / provisioning → URL `http://<IP server>:7547/` + kredensial
   CWMP. Untuk uji, mulai dari satu ONU.
5. Periksa: kartu Ringkasan (Inform 1 jam), tab Perangkat (tautan ke ONU), panel Native ACS di
   Detail ONU → *Ambil parameter*.

## Docker

- Image membangun biner ACS di tahap `acs` dan menaruhnya di `/app/bin/salfanet-acs`.
- `docker-compose.yml` mem-publish `${ACS_CWMP_PUBLISH:-7547}:7547` pada service `app`; port
  hanya mendengar bila layanan diaktifkan dari UI. Batasi di firewall host.
- PostgreSQL compose dipakai juga oleh ACS (URL diturunkan dari `DATABASE_URL` NMS).
- Langkah aktifkan sama dengan VPS (langkah 2).

## Windows (SalfanetNMS ZIP)

- Workflow **Windows build** membangun `salfanet-acs.exe` dan memasukkannya ke paket (dicek ada
  dan bisa dijalankan sebelum ZIP dibuat).
- Aktifkan dari UI seperti di atas; izinkan `SalfanetNMS.exe`/`salfanet-acs.exe` di Windows
  Firewall untuk port 7547 bila diminta.
- Bila `SalfanetNMS.exe` dimatikan paksa (Task Manager), `salfanet-acs.exe` bisa tertinggal —
  hentikan juga dari Task Manager sebelum menjalankan ulang.

## Mode eksternal (opsional)

Untuk menjalankan ACS terpisah (unit systemd sendiri, kontainer lain, mesin lain): set di
environment NMS `ACS_INTERNAL_TOKEN` (+ `ACS_INTERNAL_URL`), lalu jalankan biner dengan variabel
di `acs/README.md`. Supervisor otomatis diam dan UI menampilkan *dikelola di luar NMS*.
Contoh unit:

```ini
[Unit]
Description=Salfanet Native ACS
After=network-online.target postgresql.service
[Service]
User=salfanet
EnvironmentFile=/opt/salfanet-nms/acs.env
ExecStart=/opt/salfanet-nms/bin/salfanet-acs
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/opt/salfanet-nms/backend/instance
[Install]
WantedBy=multi-user.target
```

## Pemeriksaan setelah deploy

| Cek | Di mana | Harus |
|---|---|---|
| Proses | Native ACS → Pengaturan → Layanan | *Berjalan*, sumber biner sesuai, tanpa restart berulang |
| DB & skema | kartu Konfigurasi layanan | database ok, skema ok |
| Alert | Notifikasi | tidak ada *Layanan Native ACS bermasalah* (alert otomatis bila tak terjangkau ≥ 5 menit) |
| Metrik | `GET 127.0.0.1:7549/metrics` (Bearer token) | `acs_db_write_failures_total` 0 |

Rollback: lihat `ROLLBACK_GUIDE.md`.

## Unggah firmware & port CWMP (VPS lama dan instalasi baru)

**Unggah firmware (Native ACS → Berkas)** sekarang dikirim per potongan ≤ 512 KB, jadi lolos batas body nginx bawaan (1 MB)
**tanpa mengubah nginx** — cukup Update Sistem. Instalasi baru (`install-vps.sh`, `deploy/vps-setup.sh`) dan `deploy/update_vps.sh`
juga sudah menyertakan `client_max_body_size 300m;` sebagai pengaman.

Untuk VPS lama yang ingin menyamakan nginx secara manual (opsional):

```bash
sudo sed -i '0,/server_name .*;/s//&\n    client_max_body_size 300m;/' /etc/nginx/sites-available/salfanet-nms
sudo nginx -t && sudo systemctl reload nginx
```

**Port CWMP 7547/tcp**: modem harus bisa menjangkau server. Batasi hanya ke jaringan manajemen modem, mis. dengan ufw:
`sudo ufw allow from <jaringan-modem> to any port 7547 proto tcp`. URL ACS di modem: `http://<IP server>:7547/`.

**Prasyarat biner ACS di VPS**: Linux x86_64 dan akses HTTPS keluar ke GitHub (biner diunduh otomatis saat layanan diaktifkan).
Untuk arsitektur lain / server tanpa akses GitHub: `cd acs && cargo build --release` atau set `ACS_BINARY=/path/salfanet-acs`.
