# Pindah dari ACS bawaan NMS ke Native ACS terpisah

NMS tidak lagi membawa ACS sendiri. Modem dilayani oleh **Native ACS**
([native-acs-rust](https://github.com/s4lfanet/native-acs-rust)) di server lain,
dan NMS terhubung ke server itu lewat API.

Setelah NMS di-update, port 7547 di server NMS tidak lagi menjawab modem. Data
modem yang sudah ada di NMS tidak dihapus. Instalasi yang sudah memakai server
ACS terpisah tidak perlu melakukan apa pun.

## 1. Pasang Native ACS

Di server Linux lain (x86_64 atau ARM64, systemd), sebagai root:

```bash
curl -fsSL https://raw.githubusercontent.com/s4lfanet/native-acs-rust/main/deploy/install.sh | sudo bash
```

Catat token admin dan password CWMP yang tampil sekali. Lalu masuk ke
`http://IP-ACS:7549/` dan ganti password web bawaan.

## 2. Samakan kunci enkripsi (bila ada tugas berisi password)

Salin nilai `CREDENTIAL_ENCRYPTION_KEY` (atau `SECRET_KEY`) dari `backend/.env`
di NMS ke `/etc/native-acs/native-acs.env`, lalu `systemctl restart native-acs`.
Jangan kirim kunci ini lewat chat atau simpan di repo.

## 3. Hubungkan NMS

NMS → **Templates → TR069 Profile → Server ACS**: isi `http://IP-ACS:7549` dan
token (`ACS_INTERNAL_TOKEN` di `/etc/native-acs/native-acs.env`), tekan
**Tes koneksi**, lalu **Simpan**.

## 4. Pindahkan data lama

**Lakukan sebelum ada modem yang diarahkan ke server baru.** Bila server ACS
sudah berisi modem, sinkronisasi NMS bisa menimpa data lama yang bernomor sama.

Tekan **Pindahkan data lama ke server ACS**. Aman diulang. Yang disalin:
perangkat, parameter, status, event, dan tugas. Preset, aturan provisioning,
workflow, dan aturan tag **tidak** disalin: buat lagi di web Native ACS.

## 5. Arahkan modem

Ganti URL ACS di modem atau profil TR069 di OLT menjadi `http://IP-ACS:7547/`
dengan user dan password CWMP server baru. Uji satu modem dulu dan pastikan
muncul di daftar sebelum mengubah semuanya.

## Salfanet Radius

Akses NBI di NMS sudah tidak ada. Arahkan Radius langsung ke server Native ACS.

## Batasi akses

Port 7549 (web dan API) hanya untuk NMS dan admin. Port 7547 hanya untuk
jaringan manajemen modem.
