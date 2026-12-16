# Simulator CPE TR-069 (hanya pengembangan/uji)

Jangan dijalankan terhadap ACS produksi dan jangan menautkan perangkat simulasi ke inventaris
ONU pelanggan. Hasil uji dengan simulator **bukan** bukti kecocokan modem fisik: path ekstensi
vendor dan satuan RX di sini adalah tiruan (lihat `docs/acs/EXISTING_SYSTEM_AUDIT.md` §6).

## `simulate-cpe.js` (Phase 5a)

```bash
cd tools/cpe-simulator && npm ci
# armada berjalan terus (Inform periodik + Connection Request di 127.0.0.1:7548/<serial>)
node simulate-cpe.js --acs http://127.0.0.1:7547/ --count 16 --interval 300 --seed 1 \
  --user <cwmp-user> --pass <cwmp-pass> --state ./state
# uji beban: tiap CPE satu sesi BOOTSTRAP lalu keluar, cetak ringkasan latensi
node simulate-cpe.js --acs http://127.0.0.1:7547/ --count 1000 --once --concurrency 100
npm test   # uji logika tanpa jaringan
```

| Opsi | Arti |
|---|---|
| `--seed` | Armada deterministik (serial, nilai) per seed |
| `--user/--pass` | Basic auth ke ACS (`ACS_CWMP_USERNAME/PASSWORD`) |
| `--interval`, `--jitter` | Inform periodik (ikut `PeriodicInformInterval` hasil SPV), jitter 0..1 |
| `--timeout` | Batas waktu tiap permintaan HTTP (ms) |
| `--state <dir>` | State per CPE disimpan/dimuat (nilai hasil SPV bertahan setelah restart) |
| `--cr-host/--crport/--cr-user/--cr-pass` | Connection Request (opsional Basic auth) |
| `--once --concurrency N` | Mode uji beban |
| `--extra-params N` | Tambah N parameter pengisi per modem (beban realistis; lihat `tools/acs-benchmark/load_realistic.py`) |

Perilaku protokol:

- Inform memuat parameter wajib (`ParameterKey`, `ProvisioningCode`, `ConnectionRequestURL`,
  IP WAN, interval) dan tidak pernah memuat rahasia.
- RPC: GetRPCMethods, GetParameterValues (path parsial), SetParameterValues (atomik; 9005 nama
  tak dikenal, 9008 read-only, 9006 tipe salah, 9007 nilai tak sah, dalam Fault 9003 +
  `SetParameterValuesFault`), GetParameterNames (NextLevel, Writable), Get/SetParameterAttributes,
  AddObject/DeleteObject (dengan validasi), Reboot (`1 BOOT` + `M Reboot`), FactoryReset (nilai
  pabrik + `0 BOOTSTRAP`), Download → TransferComplete (URL bukan HTTP → 9010), ScheduleInform,
  RPC lain → 9000.
- MAC `02:53:…` (locally administered) dan IP WAN `100.64.0.0/10` unik sampai jutaan CPE.
- TR-181 `OpticalSignalLevel`/`TransmitOpticalLevel` dalam 0,001 dBm sesuai spesifikasi.

## `simulate-cpe.legacy.js`

Simulator asli dari pemilik, disimpan apa adanya sebagai acuan Phase 0. Kelemahannya
tercatat di `docs/acs/EXISTING_SYSTEM_AUDIT.md` §6.
