# CPE simulator (hanya pengembangan/uji)

`simulate-cpe.legacy.js` adalah simulator TR-069 asli dari pemilik, disimpan
apa adanya sebagai acuan Phase 0. Kelemahannya tercatat di
`docs/acs/EXISTING_SYSTEM_AUDIT.md` §6; versi yang diperbaiki dibuat di Phase 5a.

Jangan dijalankan terhadap ACS produksi dan jangan menautkan perangkat simulasi
ke inventaris ONU pelanggan.

```bash
npm i fast-xml-parser
node simulate-cpe.legacy.js --acs http://127.0.0.1:7547/ --count 16 --interval 60 --crport 7548
```
