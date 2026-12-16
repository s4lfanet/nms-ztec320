# Survei parameter ACS (GenieACS → profil Native ACS)

Skrip baca-saja untuk memetakan parameter TR-069 nyata dari GenieACS yang sudah berjalan, sebagai bukti
penyusunan profil vendor Native ACS (`acs/profiles/`). Hasil survei Des 2026: `docs/acs/GENIEACS_PARAMETER_SURVEY.md`.

| Skrip | Fungsi |
|---|---|
| `acs_discover.py` | Inventaris path per model (optik, suhu, WiFi, WAN, host, uptime). Rahasia tidak dibaca, teks pelanggan disamarkan. |
| `acs_units.py` | Satuan nilai optik: cocokkan konversi kandidat (dBm / 0,1 µW) dengan `VirtualParameters.RXPower/TXPower` operator. |

Jalankan di host GenieACS (butuh Python 3.8+, tanpa dependensi): `python3 acs_discover.py`.
Keduanya hanya mengirim `GET` ke NBI `127.0.0.1:7557` dan tidak menulis apa pun ke ACS.
Hasil jangan di-commit mentah: berisi `_id` perangkat (serial) — ringkas per model dulu.

Bukti silang ke OLT (opsional): cocokkan RX modem dari ACS dengan "RX ONU" yang diukur OLT di NMS
(`onus.onu_rx_power`, dipetakan lewat `genieacs_device_map`). Keduanya diukur modem yang sama, jadi selisih
wajar ≤ 2 dB (modem yang hanya melaporkan dBm bulat menyisakan ±1 dB).
