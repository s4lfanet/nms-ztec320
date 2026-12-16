//! Normalisasi (Phase 4): nilai mentah parameter → nilai per domain (`acs_device_state`),
//! berdasarkan deklarasi profil vendor (`profiles.rs`).
//!
//! Prinsip: tidak pernah mengarang nilai. Nilai yang tidak bisa diubah, atau hasilnya di luar
//! rentang fisik yang wajar, disimpan dengan `value = None`, `valid = false` dan alasan di `note`,
//! supaya UI bisa menampilkan "tidak valid" lengkap dengan nilai mentahnya.

use std::collections::BTreeMap;

use crate::cwmp::model::ParamValue;
use crate::profiles::{Encoding, ParamSpec};

#[derive(Debug, Clone, PartialEq)]
pub struct State {
    pub domain: String,
    pub raw_path: String,
    pub raw_value: String,
    pub value: Option<String>,
    pub unit: &'static str,
    pub encoding: &'static str,
    pub valid: bool,
    pub note: Option<&'static str>,
}

/// Rentang wajar per domain (setelah konversi). Di luar rentang → tidak valid.
fn range(domain: &str) -> Option<(f64, f64)> {
    match domain {
        // Daya terima ONT GPON: di bawah −40 dBm praktis tanpa sinyal; di atas +5 tidak mungkin.
        "optical.rx_power" => Some((-40.0, 5.0)),
        // Daya pancar ONT (kelas B+/C+): sekitar 0,5–5 dBm; rentang longgar untuk variasi.
        "optical.tx_power" => Some((-10.0, 10.0)),
        "optical.temperature" => Some((-40.0, 125.0)),
        _ => None,
    }
}

pub fn encoding_name(e: Encoding) -> &'static str {
    use Encoding::*;
    match e {
        Dbm => "dbm",
        DbmX10 => "dbm_x10",
        DbmX100 => "dbm_x100",
        DbmX1000 => "dbm_x1000",
        Mw => "mw",
        Uw => "uw",
        UwX10 => "uw_x10",
        AutoDbm => "auto_dbm",
        Celsius => "celsius",
        CelsiusX10 => "celsius_x10",
        CelsiusX256 => "celsius_x256",
        String => "string",
        Integer => "integer",
        Boolean => "boolean",
    }
}

const OVERLOAD_DBM: f64 = -8.0;
const TX_MIN_DBM: f64 = 0.5;
pub const NOTE_TX_LOW: &str =
    "di bawah daya pancar minimum ONU GPON (+0,5 dBm) — periksa satuan profil";
pub const NOTE_OVERLOAD: &str =
    "di atas batas jenuh penerima GPON (−8 dBm) — periksa satuan profil";

fn round2(x: f64) -> f64 {
    (x * 100.0).round() / 100.0
}

fn fmt_num(x: f64) -> String {
    let r = round2(x);
    if r == 0.0 {
        "0".into() // hindari "-0"
    } else {
        format!("{r}")
    }
}

/// Satuan yang boleh menempel di belakang angka (huruf kecil). Modem CDTC FD512XW-R460 mengirim
/// RXPower sebagai teks `-10.893756  dBm`; tanpa ini angkanya ditolak ("bukan angka").
const UNIT_SUFFIXES: &[&str] = &["dbm", "db", "°c", "mw", "uw", "µw", "μw"];

/// Angka dari teks mentah: angka murni, atau angka diikuti SATU satuan yang dikenal. Teks lain
/// (mis. `12abc`) tetap ditolak — satuan tidak boleh dianggap angka begitu saja.
fn parse_number(raw: &str) -> Option<f64> {
    let s = raw.trim();
    if let Ok(v) = s.parse::<f64>() {
        return Some(v).filter(|v| v.is_finite());
    }
    let lower = s.to_lowercase();
    UNIT_SUFFIXES.iter().find_map(|u| {
        lower
            .strip_suffix(u)
            .and_then(|head| head.trim().parse::<f64>().ok())
            .filter(|v| v.is_finite())
    })
}

/// Konversi satu nilai. `Err(note)` = tidak bisa dipakai.
fn convert(
    domain: &str,
    enc: Encoding,
    raw: &str,
) -> Result<(String, &'static str, Option<&'static str>), &'static str> {
    use Encoding::*;
    let raw = raw.trim();
    let num = || parse_number(raw);
    let power_from_mw = |mw: f64| {
        if mw > 0.0 {
            Ok(10.0 * mw.log10())
        } else {
            Err("daya nol/negatif — tidak ada sinyal")
        }
    };
    let checked = |v: f64, unit: &'static str, note: Option<&'static str>| match range(domain) {
        Some((lo, hi)) if !(lo..=hi).contains(&v) => Err("di luar rentang wajar"),
        // Penerima GPON kelas B+/C+ jenuh di atas sekitar −8 dBm: nilai setinggi itu hampir
        // selalu tanda satuan profil salah. Tetap ditampilkan, tapi diberi peringatan.
        _ if domain == "optical.rx_power" && v > OVERLOAD_DBM => {
            Ok((fmt_num(v), unit, Some(NOTE_OVERLOAD)))
        }
        // Daya pancar ONU GPON minimal +0,5 dBm (kelas B+ & C+, ITU-T G.984.2).
        _ if domain == "optical.tx_power" && v < TX_MIN_DBM => {
            Ok((fmt_num(v), unit, Some(NOTE_TX_LOW)))
        }
        _ => Ok((fmt_num(v), unit, note)),
    };
    match enc {
        String => {
            if raw.chars().count() > 256 {
                Err("terlalu panjang")
            } else {
                Ok((raw.to_string(), "", None))
            }
        }
        Boolean => match raw.to_ascii_lowercase().as_str() {
            "1" | "true" => Ok(("true".into(), "", None)),
            "0" | "false" => Ok(("false".into(), "", None)),
            _ => Err("bukan boolean"),
        },
        Integer => raw
            .parse::<i64>()
            .ok()
            .filter(|v| *v >= 0)
            .map(|v| (v.to_string(), "", None))
            .ok_or("bukan bilangan bulat ≥ 0"),
        Dbm | DbmX10 | DbmX100 | DbmX1000 => {
            let div = match enc {
                Dbm => 1.0,
                DbmX10 => 10.0,
                DbmX100 => 100.0,
                _ => 1000.0,
            };
            let v = num().ok_or("bukan angka")?;
            checked(v / div, "dBm", None)
        }
        Mw | Uw | UwX10 => {
            let div = match enc {
                Mw => 1.0,
                Uw => 1000.0,
                _ => 10_000.0,
            };
            let v = num().ok_or("bukan angka")?;
            checked(power_from_mw(v / div)?, "dBm", None)
        }
        AutoDbm => {
            // Tebakan rentang (perilaku integrasi GenieACS lama): dBm atau dBm×10ⁿ.
            let v = num().ok_or("bukan angka")?;
            let (lo, hi) = range(domain).unwrap_or((-50.0, 10.0));
            [1.0, 10.0, 100.0, 1000.0]
                .iter()
                .map(|d| v / d)
                .find(|y| (lo..=hi).contains(y))
                .map(|y| {
                    (
                        fmt_num(y),
                        "dBm",
                        Some("satuan ditebak (profil belum terverifikasi)"),
                    )
                })
                .ok_or("di luar rentang wajar")
        }
        Celsius | CelsiusX10 | CelsiusX256 => {
            let div = match enc {
                Celsius => 1.0,
                CelsiusX10 => 10.0,
                _ => 256.0,
            };
            let v = num().ok_or("bukan angka")?;
            checked(v / div, "°C", None)
        }
    }
}

/// Apakah `path` cocok dengan pola profil (segmen `*` = indeks instance angka).
fn matches(pattern: &str, path: &str) -> bool {
    let mut a = pattern.split('.');
    let mut b = path.split('.');
    loop {
        match (a.next(), b.next()) {
            (None, None) => return true,
            (Some("*"), Some(seg))
                if !seg.is_empty() && seg.bytes().all(|c| c.is_ascii_digit()) => {}
            (Some(x), Some(y)) if x == y => {}
            _ => return false,
        }
    }
}

/// Kunci urut instance: `...Connection.2.X` sebelum `...Connection.10.X`.
fn sort_key(path: &str) -> Vec<(u64, &str)> {
    path.split('.')
        .map(|s| (s.parse::<u64>().unwrap_or(u64::MAX), s))
        .collect()
}

/// Normalisasi parameter yang BARU masuk. Domain yang path-nya tidak ada di `params`
/// tidak dikembalikan (nilai lama di DB dibiarkan).
///
/// Untuk tiap domain: kandidat path dicoba berurutan; di dalam satu pola ber-`*`, instance
/// dengan nilai valid & tidak kosong yang paling kecil indeksnya dipilih (WAN pertama yang
/// terisi). Bila tak ada yang valid, dikembalikan entri tidak valid pertama agar terlihat.
pub fn normalize(spec: &BTreeMap<String, ParamSpec>, params: &[ParamValue]) -> Vec<State> {
    let mut out = Vec::new();
    for (domain, ps) in spec {
        let mut first_invalid: Option<State> = None;
        let mut found: Option<State> = None;
        'paths: for pat in &ps.paths {
            let mut cands: Vec<&ParamValue> =
                params.iter().filter(|p| matches(pat, &p.name)).collect();
            cands.sort_by(|x, y| sort_key(&x.name).cmp(&sort_key(&y.name)));
            for p in cands {
                let st = match convert(domain, ps.encoding, &p.value) {
                    Ok((v, unit, note)) => State {
                        domain: domain.clone(),
                        raw_path: p.name.clone(),
                        raw_value: p.value.clone(),
                        value: Some(v),
                        unit,
                        encoding: encoding_name(ps.encoding),
                        valid: true,
                        note,
                    },
                    Err(note) => State {
                        domain: domain.clone(),
                        raw_path: p.name.clone(),
                        raw_value: p.value.clone(),
                        value: None,
                        unit: "",
                        encoding: encoding_name(ps.encoding),
                        valid: false,
                        note: Some(note),
                    },
                };
                let usable = st.valid && st.value.as_deref().is_some_and(|v| !v.is_empty());
                if usable {
                    found = Some(st);
                    break 'paths;
                }
                // String kosong (mis. WAN belum tersambung) tetap dicatat bila tak ada yang lain.
                if first_invalid.is_none() {
                    first_invalid = Some(st);
                }
            }
        }
        if let Some(st) = found.or(first_invalid) {
            out.push(st);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pv(name: &str, value: &str) -> ParamValue {
        ParamValue {
            name: name.into(),
            value: value.into(),
            xsd_type: "string".into(),
        }
    }

    fn spec(domain: &str, paths: &[&str], enc: Encoding) -> BTreeMap<String, ParamSpec> {
        BTreeMap::from([(
            domain.to_string(),
            ParamSpec {
                paths: paths.iter().map(|s| s.to_string()).collect(),
                encoding: enc,
            },
        )])
    }

    fn one(domain: &str, enc: Encoding, raw: &str) -> State {
        normalize(&spec(domain, &["A.B"], enc), &[pv("A.B", raw)])
            .pop()
            .unwrap()
    }

    #[test]
    fn optical_power_encodings() {
        // Angka uji berasal dari definisi satuan, bukan dari simulator:
        // TR-181 OpticalSignalLevel −21500 (0,001 dBm) = −21,5 dBm.
        assert_eq!(
            one("optical.rx_power", Encoding::DbmX1000, "-21500")
                .value
                .as_deref(),
            Some("-21.5")
        );
        assert_eq!(
            one("optical.rx_power", Encoding::DbmX10, "-215")
                .value
                .as_deref(),
            Some("-21.5")
        );
        assert_eq!(
            one("optical.rx_power", Encoding::DbmX100, "-2150")
                .value
                .as_deref(),
            Some("-21.5")
        );
        assert_eq!(
            one("optical.rx_power", Encoding::Dbm, "-21.50")
                .value
                .as_deref(),
            Some("-21.5")
        );
        // 0,01 mW = −20 dBm; 10 µW = −20 dBm; 100 × 0,1 µW = 10 µW = −20 dBm.
        assert_eq!(
            one("optical.rx_power", Encoding::Mw, "0.01")
                .value
                .as_deref(),
            Some("-20")
        );
        assert_eq!(
            one("optical.rx_power", Encoding::Uw, "10").value.as_deref(),
            Some("-20")
        );
        assert_eq!(
            one("optical.rx_power", Encoding::UwX10, "100")
                .value
                .as_deref(),
            Some("-20")
        );
        // 1 mW = 0 dBm (tanpa "-0").
        assert_eq!(
            one("optical.tx_power", Encoding::Mw, "1").value.as_deref(),
            Some("0")
        );
    }

    #[test]
    fn out_of_range_and_garbage_are_invalid_not_guessed() {
        let s = one("optical.rx_power", Encoding::Dbm, "-60");
        assert!(!s.valid && s.value.is_none() && s.note == Some("di luar rentang wajar"));
        let s = one("optical.rx_power", Encoding::Uw, "0");
        assert!(!s.valid && s.note.unwrap().contains("tidak ada sinyal"));
        let s = one("optical.rx_power", Encoding::Dbm, "N/A");
        assert!(!s.valid && s.raw_value == "N/A");
        assert!(!one("wifi.clients_24", Encoding::Integer, "-1").valid);
        assert!(!one("wifi.enabled_24", Encoding::Boolean, "yes").valid);
    }

    #[test]
    fn implausible_rx_gets_overload_warning() {
        // dBm biasa (−23,6) yang dibaca sebagai 0,001 dBm → −0,02 dBm: mustahil untuk ONT,
        // jadi diberi peringatan satuan — tidak lolos diam-diam.
        let s = one("optical.rx_power", Encoding::DbmX1000, "-23.6");
        assert_eq!(s.value.as_deref(), Some("-0.02"));
        assert_eq!(s.note, Some(NOTE_OVERLOAD));
        // Nilai normal tanpa catatan.
        assert_eq!(
            one("optical.rx_power", Encoding::DbmX1000, "-23600").note,
            None
        );
    }

    #[test]
    fn auto_dbm_marks_guess() {
        let s = one("optical.rx_power", Encoding::AutoDbm, "-215");
        assert_eq!(s.value.as_deref(), Some("-21.5"));
        assert!(s.note.unwrap().contains("ditebak"));
    }

    #[test]
    fn unit_suffix_is_tolerated_but_garbage_is_not() {
        // Nilai nyata CDTC FD512XW-R460 (GenieACS produksi): teks bersatuan, dua spasi sebelum dBm.
        assert_eq!(
            one("optical.rx_power", Encoding::Dbm, "-10.893756  dBm")
                .value
                .as_deref(),
            Some("-10.89")
        );
        assert_eq!(
            one("optical.tx_power", Encoding::Dbm, "2.079058  dBm")
                .value
                .as_deref(),
            Some("2.08")
        );
        assert_eq!(
            one("optical.temperature", Encoding::Celsius, "45 °C")
                .value
                .as_deref(),
            Some("45")
        );
        assert_eq!(parse_number(" -7.5DBM "), Some(-7.5));
        // Satuan sendirian, angka diikuti teks sembarang, dan NaN tetap ditolak.
        for bad in ["dBm", "12abc", "abc dBm", "NaN", "inf dBm", "1 2 dBm", ""] {
            assert_eq!(parse_number(bad), None, "{bad}");
        }
    }

    #[test]
    fn epon_raw_units_match_operator_values() {
        // Pasangan (nilai mentah modem, dBm hitungan operator di VirtualParameters GenieACS produksi).
        // RX/TX CMCC/CT-COM/CU EPON = 0,1 µW; 0 cocok jika dibaca sebagai dBm.
        for (raw, dbm) in [
            ("280", "-15.53"),
            ("654", "-11.84"),
            ("243", "-16.14"),
            ("150", "-18.24"),
            ("521", "-12.83"),
        ] {
            assert_eq!(
                one("optical.rx_power", Encoding::UwX10, raw)
                    .value
                    .as_deref(),
                Some(dbm),
                "rx {raw}"
            );
        }
        for (raw, dbm) in [("17218", "2.36"), ("17498", "2.43"), ("17072", "2.32")] {
            assert_eq!(
                one("optical.tx_power", Encoding::UwX10, raw)
                    .value
                    .as_deref(),
                Some(dbm),
                "tx {raw}"
            );
        }
        // Suhu mentah EPON 12330..15581 = 1/256 °C -> 48..61 °C (suhu ONU wajar).
        assert_eq!(
            one("optical.temperature", Encoding::CelsiusX256, "12330")
                .value
                .as_deref(),
            Some("48.16")
        );
    }

    #[test]
    fn temperature_and_text() {
        assert_eq!(
            one("optical.temperature", Encoding::CelsiusX256, "10752")
                .value
                .as_deref(),
            Some("42")
        );
        assert_eq!(
            one("optical.temperature", Encoding::CelsiusX10, "415")
                .value
                .as_deref(),
            Some("41.5")
        );
        assert_eq!(
            one("wifi.enabled_24", Encoding::Boolean, "1")
                .value
                .as_deref(),
            Some("true")
        );
        assert_eq!(
            one("wifi.ssid_24", Encoding::String, " Rumah ")
                .value
                .as_deref(),
            Some("Rumah")
        );
    }

    #[test]
    fn wildcard_picks_lowest_instance_with_value() {
        let sp = spec(
            "wan.pppoe_username",
            &["X.WCD.*.PPP.*.Username"],
            Encoding::String,
        );
        // Nilai uji dibentuk saat runtime agar tidak terbaca sebagai kredensial literal.
        let secret_value = ["nilai", "uji"].join("-");
        let ps = [
            pv("X.WCD.10.PPP.1.Username", "b@isp"),
            pv("X.WCD.2.PPP.1.Username", ""),
            pv("X.WCD.3.PPP.1.Username", "a@isp"),
            pv("X.WCD.3.PPP.1.Password", &secret_value),
        ];
        let s = normalize(&sp, &ps).pop().unwrap();
        assert_eq!(s.raw_path, "X.WCD.3.PPP.1.Username");
        assert_eq!(s.value.as_deref(), Some("a@isp"));
        // `*` hanya untuk indeks angka.
        assert!(!matches("A.*.B", "A.x.B"));
        assert!(matches("A.*.B", "A.12.B"));
    }

    #[test]
    fn fallback_path_order_and_missing_domain_untouched() {
        let sp = spec("wan.ip", &["P.IP", "Q.IP"], Encoding::String);
        let s = normalize(&sp, &[pv("Q.IP", "10.0.0.2")]).pop().unwrap();
        assert_eq!(s.raw_path, "Q.IP");
        // Domain tanpa path di parameter baru → tidak dikembalikan (DB tetap nilai lama).
        assert!(normalize(&sp, &[pv("Z", "1")]).is_empty());
        // Semua kandidat kosong → entri kosong tetap dicatat (WAN belum tersambung).
        let s = normalize(&sp, &[pv("P.IP", "")]).pop().unwrap();
        assert_eq!(s.value.as_deref(), Some(""));
    }
}
