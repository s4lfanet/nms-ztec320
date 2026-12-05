# Salfanet NMS di Windows (PC / laptop)

Ada dua cara. Keduanya berjalan **lokal** — internet hanya dibutuhkan untuk notifikasi Telegram/WA dan update.
PC/laptop harus bisa menjangkau jaringan OLT (satu LAN atau lewat VPN).

## Cara 1 — Aplikasi mandiri (`SalfanetNMS.exe`, tanpa Docker)

1. Unduh `SalfanetNMS-windows.zip` dari halaman **Releases** GitHub (atau dari Actions → *Windows build* → Artifacts), lalu ekstrak.
2. Klik dua kali `SalfanetNMS.exe`. Jendela hitam terbuka dan browser langsung membuka `http://127.0.0.1:5000`.
3. Login awal `admin` / `admin123` (wajib ganti password saat masuk pertama).
4. Hentikan dengan menutup jendela hitam tadi.

- **Data** (database, backup, kunci rahasia) di `%LOCALAPPDATA%\SalfanetNMS`. Cadangkan folder ini; ubah lokasinya lewat variabel lingkungan `NMS_DATA_DIR`.
- **Sync OLT, polling trafik, dan backup** berjalan otomatis lewat penjadwal bawaan (pengganti cron): sync/trafik tiap 5 menit, backup tiap jam.
- **Akses dari PC lain di LAN:** jalankan `SalfanetNMS.exe --host 0.0.0.0` dan izinkan port 5000 dan 8765 di firewall Windows.
- **Port bentrok:** `SalfanetNMS.exe --port 5001 --ws-port 8766`.
- Tidak tersedia di mode ini: update lewat menu Sistem (memakai `git`), dan layanan WhatsApp gateway (Node). Update dengan mengganti folder program dengan rilis baru; data di `%LOCALAPPDATA%` tetap aman.
- Windows SmartScreen/antivirus bisa memberi peringatan karena file belum ditandatangani; pilih *More info → Run anyway*.

## Cara 2 — Docker Desktop

```bat
start.bat
```

Pasang [Docker Desktop](https://www.docker.com/products/docker-desktop/) dulu. `start.bat` membuat `.env.docker`, membangun, dan menjalankan semuanya (PostgreSQL, Redis, WhatsApp gateway, nginx). Buka `http://localhost:8080`. Lihat `docs/DOCKER.md`.

## Membangun sendiri

```bat
pip install -r backend\requirements.txt pyinstaller
pyinstaller packaging\windows\salfanet_nms.spec --noconfirm
dist\SalfanetNMS\SalfanetNMS.exe
```
