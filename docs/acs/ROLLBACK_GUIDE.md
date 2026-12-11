# Panduan Rollback Native ACS

Native ACS dirancang agar bisa dimatikan tanpa menyentuh fitur lain. Urutkan dari yang paling ringan.

## 1. Matikan layanan (detik, tanpa kehilangan data)

Native ACS → Pengaturan → Layanan → hapus centang *Jalankan layanan…* → **Simpan**.
Proses berhenti dalam ±5 dtk, port 7547 ditutup. Yang tetap berjalan: GenieACS, OMCI/Telnet,
semua fitur NMS lain. Data perangkat, parameter, dan riwayat tugas tetap di DB (hanya dibaca UI).
Modem yang mengarah ke Native ACS akan gagal Inform sampai dialihkan — pengaruhnya hanya ke
manajemen TR-069, **tidak ke layanan internet pelanggan**.

Kembalikan modem ke GenieACS bila perlu: ubah URL ACS di profil TR-069 OLT ke alamat GenieACS lama
dan provisioning ulang ONU terkait (atau biarkan; modem tetap bekerja tanpa ACS).

## 2. Kembali ke biner ACS sebelumnya

Biner rilis sebelumnya disimpan di `backend/instance/acs-bin/` (2 versi terakhir). Bila versi baru
bermasalah sementara kode NMS tidak diubah:

- set `ACS_BINARY=/opt/salfanet-nms/backend/instance/acs-bin/salfanet-acs-<hash lama>` di
  `backend/.env`, restart layanan NMS; atau
- rollback kode (langkah 3) — supervisor memilih biner yang cocok dengan hash tree lama.

## 3. Rollback kode NMS

```bash
cd /opt/salfanet-nms
sudo -u salfanet git log --oneline -15          # pilih commit sebelum perubahan
sudo -u salfanet git checkout <commit>           # atau: git revert <merge-commit> lalu pull
systemctl restart salfanet-nms
```

`frontend/dist` ter-commit, jadi tidak perlu build. Hanya kode yang mundur; database tidak diubah.

## 4. Database

- Semua perubahan skema ACS **aditif** (tabel `acs_*` baru, kolom baru dengan nilai kosong);
  kode lama mengabaikannya. **Jangan** menghapus tabel saat rollback biasa.
- Backup otomatis harian tetap berjalan (Update Sistem → Kesehatan sistem). Sebelum eksperimen
  besar, klik **Backup sekarang**.
- Menghapus data ACS sepenuhnya (jarang perlu; buat backup dulu):

```sql
-- urutan karena foreign key
DELETE FROM acs_task_attempts; DELETE FROM acs_tasks; DELETE FROM acs_device_state;
DELETE FROM acs_parameters; DELETE FROM acs_device_events; DELETE FROM acs_device_map;
DELETE FROM acs_map_history; DELETE FROM acs_config_change; DELETE FROM onu_config_lock;
DELETE FROM onu_config_owner;
DELETE FROM acs_devices;
```

- Alembic: revisi ACS (`backend/migrations/versions`, mis. `l2d3e4f5a6b7`, `m3e4f5a6b7c8`,
  `n5f6a7b8c9d0`) punya `downgrade()`; hanya untuk instalasi yang memakai Flask-Migrate.

## 5. Pengaturan

Hapus pengaturan layanan (kembali ke bawaan, layanan nonaktif):

```sql
DELETE FROM system_config WHERE key LIKE 'acs\_%' ESCAPE '\';
```

Token API internal dibuat ulang otomatis saat layanan diaktifkan lagi.

## Checklist setelah rollback

- [ ] Status layanan *Nonaktif* (atau versi yang diinginkan *Berjalan*).
- [ ] Panel GenieACS & OMCI di Detail ONU berfungsi.
- [ ] Tidak ada alert *Layanan Native ACS bermasalah* yang terbuka (ditutup otomatis bila layanan dinonaktifkan dan tidak ada perangkat — atau tandai selesai).
