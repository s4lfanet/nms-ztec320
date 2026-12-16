//! Profil vendor (Phase 3): file JSON di `acs/profiles/`, ditanam ke biner saat kompilasi,
//! divalidasi saat start, lalu dicocokkan ke perangkat pada setiap Inform.
//!
//! Profil hanya MENDEKLARASIKAN di mana sebuah nilai berada (path TR-069) dan dalam satuan apa
//! (`encoding`). Mengubah nilai mentah menjadi nilai normal adalah tugas normalisasi (Phase 4).
//! Status profil jujur: profil vendor tetap `unverified` sampai diuji di perangkat fisik.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::OnceLock;

use serde::{Deserialize, Serialize};

/// Profil bawaan. Menambah file baru di `acs/profiles/` WAJIB ditambahkan di sini
/// (tes `every_profile_file_is_embedded` menjaga).
const BUILTIN: &[(&str, &str)] = &[
    (
        "generic-tr098.json",
        include_str!("../profiles/generic-tr098.json"),
    ),
    (
        "generic-tr181.json",
        include_str!("../profiles/generic-tr181.json"),
    ),
    (
        "huawei-tr098.json",
        include_str!("../profiles/huawei-tr098.json"),
    ),
    ("zte-tr098.json", include_str!("../profiles/zte-tr098.json")),
    (
        "zte-epon-cmcc-tr098.json",
        include_str!("../profiles/zte-epon-cmcc-tr098.json"),
    ),
    (
        "zte-f677v2-tr098.json",
        include_str!("../profiles/zte-f677v2-tr098.json"),
    ),
    (
        "cdtc-tr098.json",
        include_str!("../profiles/cdtc-tr098.json"),
    ),
    (
        "fiberhome-tr098.json",
        include_str!("../profiles/fiberhome-tr098.json"),
    ),
    (
        "nokia-tr098.json",
        include_str!("../profiles/nokia-tr098.json"),
    ),
    (
        "ctcom-tr098.json",
        include_str!("../profiles/ctcom-tr098.json"),
    ),
];

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    /// Path diambil dari dokumentasi/pemakaian umum, belum diuji sama sekali.
    Unverified,
    /// Lolos uji ujung-ke-ujung melawan simulator — BUKAN bukti kecocokan modem fisik.
    SimulatorTested,
    /// Diuji di modem fisik (catat model & firmware di `sources`).
    PhysicalVerified,
    /// Diuji per versi firmware tertentu.
    FirmwareVerified,
    /// Diketahui tidak bisa dipakai.
    Unsupported,
}

impl Status {
    pub fn as_str(self) -> &'static str {
        match self {
            Status::Unverified => "unverified",
            Status::SimulatorTested => "simulator_tested",
            Status::PhysicalVerified => "physical_verified",
            Status::FirmwareVerified => "firmware_verified",
            Status::Unsupported => "unsupported",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum DataModel {
    Tr098,
    Tr181,
}

impl DataModel {
    pub fn as_str(self) -> &'static str {
        match self {
            DataModel::Tr098 => "tr098",
            DataModel::Tr181 => "tr181",
        }
    }
    fn root(self) -> &'static str {
        match self {
            DataModel::Tr098 => "InternetGatewayDevice.",
            DataModel::Tr181 => "Device.",
        }
    }
    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "tr098" => Some(DataModel::Tr098),
            "tr181" => Some(DataModel::Tr181),
            _ => None,
        }
    }
}

/// Satuan nilai mentah di perangkat.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Encoding {
    // Daya optik
    Dbm,
    DbmX10,
    DbmX100,
    /// 0,001 dBm — satuan TR-181 `Optical.Interface.{i}.OpticalSignalLevel`.
    DbmX1000,
    Mw,
    Uw,
    /// 0,1 µW.
    UwX10,
    /// Satuan belum diketahui pasti: dBm atau dBm×10ⁿ, ditebak dari rentang wajar
    /// (perilaku integrasi GenieACS yang sudah berjalan). Hanya untuk profil `unverified`.
    AutoDbm,
    // Suhu
    Celsius,
    CelsiusX10,
    /// 1/256 °C (SFF-8472).
    CelsiusX256,
    // Lain-lain
    String,
    Integer,
    Boolean,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Kind {
    Power,
    Temperature,
    Text,
    Integer,
}

impl Encoding {
    fn kind(self) -> Kind {
        use Encoding::*;
        match self {
            Dbm | DbmX10 | DbmX100 | DbmX1000 | Mw | Uw | UwX10 | AutoDbm => Kind::Power,
            Celsius | CelsiusX10 | CelsiusX256 => Kind::Temperature,
            String | Boolean => Kind::Text,
            Integer => Kind::Integer,
        }
    }
}

/// Domain normal yang boleh dideklarasikan profil, beserta jenis nilainya.
pub const DOMAINS: &[(&str, &str)] = &[
    ("device.uptime", "integer"),
    ("optical.rx_power", "power"),
    ("optical.tx_power", "power"),
    ("optical.temperature", "temperature"),
    ("wifi.ssid_24", "text"),
    ("wifi.ssid_5", "text"),
    ("wifi.enabled_24", "text"),
    ("wifi.enabled_5", "text"),
    ("wifi.clients_24", "integer"),
    ("wifi.clients_5", "integer"),
    ("wan.pppoe_username", "text"),
    ("wan.ip", "text"),
    ("wan.status", "text"),
    ("lan.hosts", "integer"),
];

fn domain_kind(domain: &str) -> Option<Kind> {
    DOMAINS
        .iter()
        .find(|(d, _)| *d == domain)
        .map(|(_, k)| match *k {
            "power" => Kind::Power,
            "temperature" => Kind::Temperature,
            "integer" => Kind::Integer,
            _ => Kind::Text,
        })
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Match {
    /// OUI 6 digit heksa, huruf besar.
    #[serde(default)]
    pub oui: Vec<String>,
    /// ProductClass persis (tanpa beda huruf besar/kecil).
    #[serde(default)]
    pub product_class: Vec<String>,
    /// Potongan teks Manufacturer (tanpa beda huruf besar/kecil).
    #[serde(default)]
    pub manufacturer: Vec<String>,
}

impl Match {
    fn is_empty(&self) -> bool {
        self.oui.is_empty() && self.product_class.is_empty() && self.manufacturer.is_empty()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ParamSpec {
    /// Kandidat path, dicoba berurutan. Segmen `*` = indeks instance apa pun.
    pub paths: Vec<String>,
    pub encoding: Encoding,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Profile {
    pub key: String,
    pub version: u32,
    pub vendor: String,
    pub status: Status,
    pub data_model: DataModel,
    #[serde(default)]
    pub extends: Option<String>,
    #[serde(default, rename = "match")]
    pub matcher: Match,
    #[serde(default)]
    pub params: BTreeMap<String, ParamSpec>,
    /// Akar yang dibaca saat "Ambil parameter" (GPV). Kosong = akar data model.
    #[serde(default)]
    pub refresh: Vec<String>,
    #[serde(default)]
    pub notes: String,
    /// Asal informasi path (dokumentasi, uji perangkat, dsb.).
    #[serde(default)]
    pub sources: Vec<String>,
}

impl Profile {
    fn is_generic(&self) -> bool {
        self.matcher.is_empty()
    }
}

/// Identitas perangkat untuk pencocokan.
#[derive(Debug, Clone, Copy)]
pub struct DeviceId<'a> {
    pub oui: &'a str,
    pub product_class: &'a str,
    pub manufacturer: &'a str,
    pub data_model: DataModel,
}

#[derive(Debug)]
pub struct ProfileSet {
    profiles: BTreeMap<String, Profile>,
    /// Parameter efektif (warisan `extends` sudah digabung).
    resolved: BTreeMap<String, BTreeMap<String, ParamSpec>>,
    /// Akar refresh efektif: milik profil sendiri, atau warisan terdekat.
    refresh: BTreeMap<String, Vec<String>>,
}

#[derive(Debug, thiserror::Error)]
#[error("profil {file}: {msg}")]
pub struct ProfileError {
    pub file: String,
    pub msg: String,
}

fn err(file: &str, msg: impl Into<String>) -> ProfileError {
    ProfileError {
        file: file.to_string(),
        msg: msg.into(),
    }
}

fn valid_key(k: &str) -> bool {
    !k.is_empty()
        && k.len() <= 64
        && k.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        && !k.starts_with('-')
        && !k.ends_with('-')
}

fn valid_path(p: &str, dm: DataModel) -> bool {
    if !p.starts_with(dm.root()) || p.ends_with('.') || p.len() > 256 {
        return false;
    }
    p.split('.').all(|seg| {
        !seg.is_empty()
            && (seg == "*"
                || seg
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-'))
    })
}

fn validate_one(file: &str, p: &Profile) -> Result<(), ProfileError> {
    if !valid_key(&p.key) {
        return Err(err(file, format!("key tidak valid: {:?}", p.key)));
    }
    if file != format!("{}.json", p.key) {
        return Err(err(file, "nama file harus <key>.json"));
    }
    if p.version == 0 {
        return Err(err(file, "version minimal 1"));
    }
    if p.vendor.trim().is_empty() {
        return Err(err(file, "vendor wajib diisi"));
    }
    for o in &p.matcher.oui {
        if o.len() != 6
            || !o
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_lowercase())
        {
            return Err(err(
                file,
                format!("OUI harus 6 digit heksa huruf besar: {o:?}"),
            ));
        }
    }
    if p.matcher.product_class.iter().any(|s| s.trim().is_empty())
        || p.matcher.manufacturer.iter().any(|s| s.trim().is_empty())
    {
        return Err(err(file, "kriteria match tidak boleh kosong"));
    }
    if p.is_generic() && p.extends.is_some() {
        return Err(err(
            file,
            "profil generik (tanpa match) tidak boleh extends",
        ));
    }
    if p.is_generic() && !p.key.starts_with("generic-") {
        return Err(err(
            file,
            "profil tanpa match hanya untuk generic-*; profil vendor wajib punya match",
        ));
    }
    for (domain, spec) in &p.params {
        let Some(kind) = domain_kind(domain) else {
            return Err(err(file, format!("domain tidak dikenal: {domain}")));
        };
        let ek = spec.encoding.kind();
        let ok = match kind {
            Kind::Text => matches!(ek, Kind::Text),
            Kind::Integer => matches!(ek, Kind::Integer),
            k => ek == k,
        };
        if !ok {
            return Err(err(
                file,
                format!("encoding {:?} tidak cocok untuk {domain}", spec.encoding),
            ));
        }
        if spec.encoding == Encoding::AutoDbm && p.status != Status::Unverified {
            return Err(err(
                file,
                format!(
                    "{domain}: auto_dbm hanya boleh di profil unverified — tetapkan satuan pasti"
                ),
            ));
        }
        if spec.paths.is_empty() {
            return Err(err(file, format!("{domain}: paths kosong")));
        }
        for path in &spec.paths {
            if !valid_path(path, p.data_model) {
                return Err(err(file, format!("{domain}: path tidak valid {path:?}")));
            }
            if crate::persist::is_secret_path(path) {
                return Err(err(
                    file,
                    format!("{domain}: path rahasia tidak boleh dipetakan"),
                ));
            }
        }
    }
    for r in &p.refresh {
        if !r.starts_with(p.data_model.root()) || r.contains('*') || r.len() > 256 {
            return Err(err(file, format!("refresh tidak valid: {r:?}")));
        }
    }
    if p.refresh.len() > 16 {
        return Err(err(file, "refresh maksimal 16 akar"));
    }
    if p.status >= Status::PhysicalVerified && p.sources.is_empty() {
        return Err(err(
            file,
            "status terverifikasi wajib mencantumkan sources (model & firmware yang diuji)",
        ));
    }
    Ok(())
}

impl ProfileSet {
    pub fn parse(files: &[(&str, &str)]) -> Result<Self, ProfileError> {
        let mut profiles = BTreeMap::new();
        for (file, text) in files {
            let p: Profile =
                serde_json::from_str(text).map_err(|e| err(file, format!("JSON: {e}")))?;
            validate_one(file, &p)?;
            if profiles.insert(p.key.clone(), p).is_some() {
                return Err(err(file, "key ganda"));
            }
        }
        // extends: harus ada, data model sama, tanpa lingkaran (rantai ≤ 4).
        let mut resolved = BTreeMap::new();
        let mut refresh = BTreeMap::new();
        for (key, p) in &profiles {
            let mut chain = vec![p];
            let mut seen = BTreeSet::from([key.as_str()]);
            let mut cur = p;
            while let Some(parent) = &cur.extends {
                let file = format!("{key}.json");
                let Some(pp) = profiles.get(parent) else {
                    return Err(err(&file, format!("extends tidak ada: {parent}")));
                };
                if pp.data_model != p.data_model {
                    return Err(err(&file, "extends harus data model yang sama"));
                }
                if !seen.insert(parent.as_str()) || chain.len() > 4 {
                    return Err(err(&file, "rantai extends melingkar/terlalu panjang"));
                }
                chain.push(pp);
                cur = pp;
            }
            let mut params = BTreeMap::new();
            for prof in chain.iter().rev() {
                for (d, s) in &prof.params {
                    params.insert(d.clone(), s.clone());
                }
            }
            resolved.insert(key.clone(), params);
            let roots = chain
                .iter()
                .find(|prof| !prof.refresh.is_empty())
                .map(|prof| prof.refresh.clone())
                .unwrap_or_default();
            refresh.insert(key.clone(), roots);
        }
        for dm in [DataModel::Tr098, DataModel::Tr181] {
            let n = profiles
                .values()
                .filter(|p| p.is_generic() && p.data_model == dm)
                .count();
            if n != 1 {
                return Err(err(
                    "*",
                    format!("harus tepat satu profil generik untuk {}", dm.as_str()),
                ));
            }
        }
        Ok(Self {
            profiles,
            resolved,
            refresh,
        })
    }

    pub fn get(&self, key: &str) -> Option<&Profile> {
        self.profiles.get(key)
    }

    pub fn params(&self, key: &str) -> Option<&BTreeMap<String, ParamSpec>> {
        self.resolved.get(key)
    }

    /// Akar GPV untuk "Ambil parameter" (kosong = akar data model).
    pub fn refresh(&self, key: &str) -> &[String] {
        self.refresh.get(key).map(Vec::as_slice).unwrap_or(&[])
    }

    pub fn all(&self) -> impl Iterator<Item = &Profile> {
        self.profiles.values()
    }

    /// Profil paling spesifik yang cocok: setiap kategori kriteria yang diisi harus cocok
    /// (ATAU di dalam satu kategori). Skor: ProductClass 4, OUI 2, Manufacturer 1.
    /// Seri dipecah oleh key (deterministik). Tidak ada yang cocok → profil generik.
    pub fn select(&self, dev: DeviceId<'_>) -> &Profile {
        let mut best: Option<(u32, &Profile)> = None;
        for p in self.profiles.values() {
            if p.data_model != dev.data_model || p.is_generic() {
                continue;
            }
            let m = &p.matcher;
            let mut score = 0;
            if !m.product_class.is_empty() {
                if !m
                    .product_class
                    .iter()
                    .any(|c| c.eq_ignore_ascii_case(dev.product_class.trim()))
                {
                    continue;
                }
                score += 4;
            }
            if !m.oui.is_empty() {
                if !m.oui.iter().any(|o| o.eq_ignore_ascii_case(dev.oui.trim())) {
                    continue;
                }
                score += 2;
            }
            if !m.manufacturer.is_empty() {
                let man = dev.manufacturer.to_ascii_lowercase();
                if !m
                    .manufacturer
                    .iter()
                    .any(|s| man.contains(&s.to_ascii_lowercase()))
                {
                    continue;
                }
                score += 1;
            }
            if best.is_none_or(|(s, _)| score > s) {
                best = Some((score, p));
            }
        }
        match best {
            Some((_, p)) => p,
            None => self
                .profiles
                .values()
                .find(|p| p.is_generic() && p.data_model == dev.data_model)
                .expect("ProfileSet::parse menjamin profil generik ada"),
        }
    }
}

static BUILTIN_SET: OnceLock<Result<ProfileSet, String>> = OnceLock::new();

/// Profil bawaan. Dipanggil di `main` saat start: profil rusak = layanan tidak jalan.
pub fn builtin() -> Result<&'static ProfileSet, &'static str> {
    BUILTIN_SET
        .get_or_init(|| ProfileSet::parse(BUILTIN).map_err(|e| e.to_string()))
        .as_ref()
        .map_err(|e| e.as_str())
}

/// Ringkasan profil untuk API internal.
pub fn summary(set: &ProfileSet, p: &Profile) -> serde_json::Value {
    serde_json::json!({
        "key": p.key,
        "version": p.version,
        "vendor": p.vendor,
        "status": p.status.as_str(),
        "data_model": p.data_model.as_str(),
        "extends": p.extends,
        "match": p.matcher,
        "generic": p.is_generic(),
        "domains": set.params(&p.key).map(|m| m.keys().cloned().collect::<Vec<_>>()).unwrap_or_default(),
        "refresh": set.refresh(&p.key),
        "notes": p.notes,
        "sources": p.sources,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const G98: &str = r#"{"key":"generic-tr098","version":1,"vendor":"Generik","status":"unverified","data_model":"tr098"}"#;
    const G181: &str = r#"{"key":"generic-tr181","version":1,"vendor":"Generik","status":"unverified","data_model":"tr181"}"#;

    fn set(extra: &[(&str, &str)]) -> Result<ProfileSet, ProfileError> {
        let mut v = vec![("generic-tr098.json", G98), ("generic-tr181.json", G181)];
        v.extend_from_slice(extra);
        ProfileSet::parse(&v)
    }

    #[test]
    fn builtin_profiles_are_valid() {
        let s = builtin().expect("profil bawaan valid");
        assert!(s.get("generic-tr098").is_some() && s.get("generic-tr181").is_some());
        // Belum ada uji perangkat fisik: tidak boleh ada profil berstatus terverifikasi.
        assert!(s.all().all(|p| p.status < Status::PhysicalVerified));
    }

    #[test]
    fn every_profile_file_is_embedded() {
        let dir = concat!(env!("CARGO_MANIFEST_DIR"), "/profiles");
        let mut on_disk: Vec<String> = std::fs::read_dir(dir)
            .unwrap()
            .filter_map(|e| e.ok())
            .map(|e| e.file_name().to_string_lossy().into_owned())
            .filter(|n| n.ends_with(".json"))
            .collect();
        on_disk.sort();
        let mut embedded: Vec<String> = BUILTIN.iter().map(|(f, _)| f.to_string()).collect();
        embedded.sort();
        assert_eq!(on_disk, embedded);
    }

    #[test]
    fn select_prefers_most_specific_and_falls_back_to_generic() {
        let vendor = r#"{"key":"acme-tr098","version":1,"vendor":"Acme","status":"unverified","data_model":"tr098","match":{"manufacturer":["acme"]}}"#;
        let model = r#"{"key":"acme-x1-tr098","version":1,"vendor":"Acme","status":"unverified","data_model":"tr098","extends":"acme-tr098","match":{"manufacturer":["acme"],"product_class":["X1"]}}"#;
        let s = set(&[("acme-tr098.json", vendor), ("acme-x1-tr098.json", model)]).unwrap();
        let dev = |pc: &'static str, man: &'static str, dm| DeviceId {
            oui: "001122",
            product_class: pc,
            manufacturer: man,
            data_model: dm,
        };
        assert_eq!(
            s.select(dev("x1", "ACME Corp", DataModel::Tr098)).key,
            "acme-x1-tr098"
        );
        assert_eq!(
            s.select(dev("X2", "ACME Corp", DataModel::Tr098)).key,
            "acme-tr098"
        );
        assert_eq!(
            s.select(dev("X1", "Other", DataModel::Tr098)).key,
            "generic-tr098"
        );
        // Data model berbeda tidak pernah cocok ke profil TR-098.
        assert_eq!(
            s.select(dev("X1", "ACME Corp", DataModel::Tr181)).key,
            "generic-tr181"
        );
    }

    #[test]
    fn extends_merges_params_child_wins() {
        let base = r#"{"key":"acme-tr098","version":1,"vendor":"Acme","status":"unverified","data_model":"tr098","match":{"manufacturer":["acme"]},
            "params":{"wifi.ssid_24":{"paths":["InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID"],"encoding":"string"},
                      "optical.rx_power":{"paths":["InternetGatewayDevice.WANDevice.1.A.RXPower"],"encoding":"auto_dbm"}}}"#;
        let child = r#"{"key":"acme-x1-tr098","version":2,"vendor":"Acme","status":"unverified","data_model":"tr098","extends":"acme-tr098","match":{"product_class":["X1"]},
            "params":{"optical.rx_power":{"paths":["InternetGatewayDevice.WANDevice.1.B.RXPower"],"encoding":"dbm"}}}"#;
        let s = set(&[("acme-tr098.json", base), ("acme-x1-tr098.json", child)]).unwrap();
        let p = s.params("acme-x1-tr098").unwrap();
        assert_eq!(p["optical.rx_power"].encoding, Encoding::Dbm);
        assert!(p["optical.rx_power"].paths[0].contains(".B."));
        assert!(p.contains_key("wifi.ssid_24"));
    }

    #[test]
    fn refresh_is_inherited_unless_overridden() {
        let s = builtin().unwrap();
        assert_eq!(s.refresh("huawei-tr098"), s.refresh("generic-tr098"));
        assert!(!s.refresh("zte-tr098").is_empty());
        assert!(
            s.refresh("generic-tr181")
                .iter()
                .all(|r| r.starts_with("Device."))
        );
    }

    #[test]
    fn nokia_and_ctcom_profiles_match_by_manufacturer() {
        let s = builtin().unwrap();
        let pick = |man: &'static str| {
            s.select(DeviceId {
                oui: "001122",
                product_class: "X",
                manufacturer: man,
                data_model: DataModel::Tr098,
            })
            .key
            .clone()
        };
        assert_eq!(pick("Nokia"), "nokia-tr098");
        assert_eq!(pick("ALCATEL-LUCENT"), "nokia-tr098");
        for m in ["VSOL", "CDATA", "CIOT", "ZICG", "Raisecom", "BDCOM"] {
            assert_eq!(pick(m), "ctcom-tr098", "{m}");
        }
        // Vendor yang sudah punya profil tidak tertimpa.
        assert_eq!(pick("ZTE"), "zte-tr098");
        assert_eq!(pick("Huawei Technologies"), "huawei-tr098");
        assert_eq!(pick("TP-Link"), "generic-tr098");
        // Kedua profil mewarisi generic dan memuat daya optik.
        for k in ["nokia-tr098", "ctcom-tr098"] {
            let p = s.params(k).unwrap();
            assert!(p.contains_key("optical.rx_power") && p.contains_key("wifi.ssid_24"));
        }
    }

    /// Profil hasil survei GenieACS produksi (docs/acs/GENIEACS_PARAMETER_SURVEY.md): model nyata
    /// memilih profil yang benar, dan satuan optiknya pasti (bukan tebakan auto_dbm).
    #[test]
    fn survey_models_pick_their_profile_with_exact_encodings() {
        let s = builtin().unwrap();
        let pick = |man: &'static str, pc: &'static str| {
            s.select(DeviceId {
                oui: "001122",
                product_class: pc,
                manufacturer: man,
                data_model: DataModel::Tr098,
            })
            .key
            .clone()
        };
        // ProductClass mengalahkan Manufacturer: ZTE EPON tidak jatuh ke profil ZTE GPON.
        assert_eq!(pick("ZTE", "F670L"), "zte-tr098");
        assert_eq!(pick("ZTE", "F679D"), "zte-tr098");
        assert_eq!(pick("ZTE", "F663NV3A"), "zte-epon-cmcc-tr098");
        assert_eq!(pick("ZTE", "F663NV3a"), "zte-epon-cmcc-tr098");
        assert_eq!(pick("ZTE", "F609"), "zte-epon-cmcc-tr098");
        assert_eq!(pick("ZTE", "F677V2"), "zte-f677v2-tr098");
        assert_eq!(pick("ZICG", "F663NV3A XPON"), "ctcom-tr098");
        assert_eq!(pick("CDTC", "FD512XW-R460"), "cdtc-tr098");
        assert_eq!(pick("FiberHome", "HG6145D2"), "fiberhome-tr098");
        assert_eq!(
            pick("Huawei Technologies Co., Ltd", "HG8145V5"),
            "huawei-tr098"
        );

        let enc = |key: &str, domain: &str| s.params(key).unwrap()[domain].encoding;
        // Huawei/ZTE GPON/FiberHome/CDTC: dBm (angka atau teks desimal); suhu °C.
        for k in ["huawei-tr098", "zte-tr098", "fiberhome-tr098", "cdtc-tr098"] {
            assert_eq!(enc(k, "optical.rx_power"), Encoding::Dbm, "{k}");
            assert_eq!(enc(k, "optical.tx_power"), Encoding::Dbm, "{k}");
        }
        for k in ["huawei-tr098", "zte-tr098", "fiberhome-tr098"] {
            assert_eq!(enc(k, "optical.temperature"), Encoding::Celsius, "{k}");
        }
        // EPON CMCC/CT-COM/CU: 0,1 µW dan 1/256 °C.
        for k in ["zte-epon-cmcc-tr098", "zte-f677v2-tr098", "ctcom-tr098"] {
            assert_eq!(enc(k, "optical.rx_power"), Encoding::UwX10, "{k}");
            assert_eq!(enc(k, "optical.tx_power"), Encoding::UwX10, "{k}");
            assert_eq!(enc(k, "optical.temperature"), Encoding::CelsiusX256, "{k}");
        }
        assert_eq!(
            enc("cdtc-tr098", "optical.temperature"),
            Encoding::CelsiusX256
        );
        // Path suhu yang benar ('TransceiverTemperature'), bukan '.Temperature' tebakan lama.
        for k in [
            "huawei-tr098",
            "zte-tr098",
            "fiberhome-tr098",
            "ctcom-tr098",
            "zte-epon-cmcc-tr098",
            "cdtc-tr098",
        ] {
            let p = &s.params(k).unwrap()["optical.temperature"];
            assert!(
                p.paths
                    .iter()
                    .all(|x| x.ends_with(".TransceiverTemperature")),
                "{k}"
            );
        }
        // Profil yang sudah disurvei tidak lagi menebak satuan.
        for k in [
            "huawei-tr098",
            "zte-tr098",
            "fiberhome-tr098",
            "ctcom-tr098",
            "zte-epon-cmcc-tr098",
            "zte-f677v2-tr098",
            "cdtc-tr098",
        ] {
            for (d, sp) in s.params(k).unwrap() {
                assert_ne!(sp.encoding, Encoding::AutoDbm, "{k} {d}");
            }
        }
    }

    #[test]
    fn rejects_bad_profiles() {
        let bad = |name: &str, body: &str| {
            let e = set(&[(name, body)]).expect_err(body);
            e.msg
        };
        // Domain tak dikenal.
        assert!(bad("a-tr098.json", r#"{"key":"a-tr098","version":1,"vendor":"A","status":"unverified","data_model":"tr098","match":{"manufacturer":["a"]},"params":{"x.y":{"paths":["InternetGatewayDevice.X"],"encoding":"string"}}}"#).contains("domain"));
        // Encoding tidak cocok dengan domain.
        assert!(bad("a-tr098.json", r#"{"key":"a-tr098","version":1,"vendor":"A","status":"unverified","data_model":"tr098","match":{"manufacturer":["a"]},"params":{"optical.rx_power":{"paths":["InternetGatewayDevice.X"],"encoding":"string"}}}"#).contains("encoding"));
        // Path dari data model lain.
        assert!(bad("a-tr098.json", r#"{"key":"a-tr098","version":1,"vendor":"A","status":"unverified","data_model":"tr098","match":{"manufacturer":["a"]},"params":{"wifi.ssid_24":{"paths":["Device.WiFi.SSID.1.SSID"],"encoding":"string"}}}"#).contains("path"));
        // Path rahasia.
        assert!(bad("a-tr098.json", r#"{"key":"a-tr098","version":1,"vendor":"A","status":"unverified","data_model":"tr098","match":{"manufacturer":["a"]},"params":{"wifi.ssid_24":{"paths":["InternetGatewayDevice.X.KeyPassphrase"],"encoding":"string"}}}"#).contains("rahasia"));
        // auto_dbm di profil yang mengaku teruji simulator.
        assert!(bad("a-tr098.json", r#"{"key":"a-tr098","version":1,"vendor":"A","status":"simulator_tested","data_model":"tr098","match":{"manufacturer":["a"]},"params":{"optical.rx_power":{"paths":["InternetGatewayDevice.X"],"encoding":"auto_dbm"}}}"#).contains("auto_dbm"));
        // Terverifikasi tanpa sources.
        assert!(bad("a-tr098.json", r#"{"key":"a-tr098","version":1,"vendor":"A","status":"physical_verified","data_model":"tr098","match":{"manufacturer":["a"]}}"#).contains("sources"));
        // Vendor tanpa match.
        assert!(bad("a-tr098.json", r#"{"key":"a-tr098","version":1,"vendor":"A","status":"unverified","data_model":"tr098"}"#).contains("match"));
        // Field tak dikenal (salah ketik) ditolak.
        assert!(bad("a-tr098.json", r#"{"key":"a-tr098","version":1,"vendor":"A","status":"unverified","data_model":"tr098","match":{"manufactur":["a"]}}"#).contains("JSON"));
        // Nama file ≠ key.
        assert!(bad("b.json", r#"{"key":"a-tr098","version":1,"vendor":"A","status":"unverified","data_model":"tr098","match":{"manufacturer":["a"]}}"#).contains("nama file"));
        // extends melingkar.
        let a = r#"{"key":"a-tr098","version":1,"vendor":"A","status":"unverified","data_model":"tr098","extends":"b-tr098","match":{"manufacturer":["a"]}}"#;
        let b = r#"{"key":"b-tr098","version":1,"vendor":"B","status":"unverified","data_model":"tr098","extends":"a-tr098","match":{"manufacturer":["b"]}}"#;
        assert!(
            set(&[("a-tr098.json", a), ("b-tr098.json", b)])
                .unwrap_err()
                .msg
                .contains("melingkar")
        );
        // OUI huruf kecil.
        assert!(bad("a-tr098.json", r#"{"key":"a-tr098","version":1,"vendor":"A","status":"unverified","data_model":"tr098","match":{"oui":["00259e"]}}"#).contains("OUI"));
    }
}
