# Profil OLT per file

Satu berkas YAML = satu profil (model/jenis kartu). OID, tabel status, dan parameter pengindeksan
dipindah dari `snmp_core.py` ke sini; algoritma (cara walk, parse index, gabung data) tetap di kode.
Pemuat & pemilih: `backend/olt_profiles.py`.

| Berkas | Isi |
|---|---|
| `common.yaml` | OID MIB standar (sysDescr/sysUpTime/sysName, dot1q VLAN) |
| `zte_c320.yaml` | ZTE C320 GPON — tree `.3902.1012`, peta `oper_state`/`dereg_reason`, parameter `pon_index` |
| `zte_c300_gpon.yaml` | ZTE C300 GPON — tree `.3902.1082`/`.3902.1015`, peta `run_status`, rumus daya |
| `zte_c300_epon.yaml` | ZTE C300 kartu EPON (ETGO/ETGOB) — dibaca via CLI, jadi tanpa `oids`; berisi pengenal kartu & ifName |

## Kunci

```yaml
id: zte_c320            # unik, sama dengan nama berkas
vendor: zte
family: c320            # c320 | c300 (dipakai is_c300)
kind: gpon              # gpon | epon (klasifikasi kartu)
priority: 20            # kecil dicocokkan lebih dulu
match:                  # aturan pemilihan profil OLT (urutan: model → sysObjectID → sysDescr)
  models: ["C320"]                       # substring OLT.model, tanpa beda huruf besar/kecil
  sys_object_id: ["1.3.6.1.4.1.3902.1082.1001.320."]
  sys_descr: ['^C320\b']                 # regex; pakai tanda kutip TUNGGAL agar backslash literal
card_types: ["GTG", "GTC"]  # awalan tipe kartu → card_kind() / is_service_card() / is_epon_card()
ifname_prefixes: ["gpon"]   # awalan nama port di ifName
oids: {NAMA_KONSTANTA: '1.3.6...'}       # nama sama dengan konstanta di snmp_core.py
maps: {nama: {default: "...", values: {1: "..."}}}
power: {...}; pon_index: {...}           # parameter rumus/pengindeksan
```

## Aturan

- **Jangan mengubah nilai OID/peta tanpa alasan terukur.** Perilaku sync produksi bergantung padanya.
  `tests/test_olt_profiles.py` membandingkan semuanya dengan foto `tests/snapshots/zte_snmp_core.json`
  yang dibuat dari kode SEBELUM dipindah. Bila perubahan disengaja, perbarui foto dan jelaskan di PR —
  jangan menjalankan `zte_snapshot.py --write` hanya agar tes lulus.
- Profil rusak (YAML salah, OID bukan angka bertitik, kunci peta bukan bilangan bulat, regex salah,
  id ganda) membuat aplikasi gagal start dengan pesan jelas — sengaja, supaya OID salah tidak dipakai diam-diam.
- Tambah profil baru: buat berkas YAML, lalu tes pemilihan di `tests/test_olt_profiles.py`.
  Gunakan nilai `sysDescr`/`sysObjectID` dari OLT nyata (`snmpget` OID `1.3.6.1.2.1.1.1.0` dan `.2.0`).
- Nilai nyata terverifikasi (Des 2026): C320 → sysObjectID `1.3.6.1.4.1.3902.1082.1001.320.2.1`,
  sysDescr `C320 Version V2.1.0 ...`; C300 → `...1001.300.2.1`, `C300 Version V2.1.0 ...`.
- Dependensi: PyYAML (`requirements.txt`).
