//! Kebijakan pendaftaran perangkat (Phase 13).
//!
//! - `open` (bawaan, perilaku lama): CPE mana pun yang lolos autentikasi didaftarkan saat Inform.
//! - `known_only`: hanya perangkat yang sudah ada di `acs_devices`. Perangkat baru ditolak
//!   (HTTP 403, tidak ada sesi, tidak ada baris DB) dan dicatat di daftar tunggu di memori
//!   supaya admin bisa menyetujuinya dari NMS. Daftar tunggu dibatasi ukurannya; restart
//!   mengosongkannya (CPE akan mencoba lagi pada Inform berikutnya).

use std::collections::HashMap;
use std::net::IpAddr;
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::Serialize;

use super::model::DeviceId;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Enrolment {
    #[default]
    Open,
    KnownOnly,
}

impl Enrolment {
    pub fn parse(s: &str) -> Option<Self> {
        match s.trim().to_ascii_lowercase().as_str() {
            "open" => Some(Self::Open),
            "known_only" | "known-only" => Some(Self::KnownOnly),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Open => "open",
            Self::KnownOnly => "known_only",
        }
    }
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
pub struct Pending {
    pub device_key: String,
    pub oui: String,
    pub product_class: String,
    pub serial_number: String,
    pub manufacturer: String,
    pub last_ip: String,
    pub first_seen: u64,
    pub last_seen: u64,
    pub attempts: u64,
}

pub struct PendingList {
    max: usize,
    map: Mutex<HashMap<String, Pending>>,
}

fn unix_now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn clip(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

impl PendingList {
    pub fn new(max: usize) -> Self {
        Self {
            max: max.max(1),
            map: Mutex::new(HashMap::new()),
        }
    }

    /// Catat penolakan. Bila penuh, entri yang paling lama tidak terlihat dibuang.
    pub fn record(&self, id: &DeviceId, peer: IpAddr) {
        let now = unix_now();
        let key = id.key();
        let mut map = self.map.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(p) = map.get_mut(&key) {
            p.last_seen = now;
            p.last_ip = peer.to_string();
            p.attempts += 1;
            return;
        }
        if map.len() >= self.max
            && let Some(oldest) = map
                .values()
                .min_by_key(|p| p.last_seen)
                .map(|p| p.device_key.clone())
        {
            map.remove(&oldest);
        }
        map.insert(
            key.clone(),
            Pending {
                device_key: clip(&key, 200),
                oui: clip(&id.oui, 16),
                product_class: clip(&id.product_class, 64),
                serial_number: clip(&id.serial_number, 64),
                manufacturer: clip(&id.manufacturer, 128),
                last_ip: peer.to_string(),
                first_seen: now,
                last_seen: now,
                attempts: 1,
            },
        );
    }

    pub fn list(&self) -> Vec<Pending> {
        let map = self.map.lock().unwrap_or_else(|e| e.into_inner());
        let mut v: Vec<Pending> = map.values().cloned().collect();
        v.sort_by(|a, b| {
            b.last_seen
                .cmp(&a.last_seen)
                .then_with(|| a.device_key.cmp(&b.device_key))
        });
        v
    }

    pub fn get(&self, key: &str) -> Option<Pending> {
        self.map
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get(key)
            .cloned()
    }

    pub fn remove(&self, key: &str) -> Option<Pending> {
        self.map
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remove(key)
    }

    pub fn len(&self) -> usize {
        self.map.lock().unwrap_or_else(|e| e.into_inner()).len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dev(sn: &str) -> DeviceId {
        DeviceId {
            manufacturer: "Huawei".into(),
            oui: "00E0FC".into(),
            product_class: "HG8245".into(),
            serial_number: sn.into(),
        }
    }

    #[test]
    fn parse_policy() {
        assert_eq!(Enrolment::parse("known_only"), Some(Enrolment::KnownOnly));
        assert_eq!(Enrolment::parse(" OPEN "), Some(Enrolment::Open));
        assert_eq!(Enrolment::parse("x"), None);
    }

    #[test]
    fn record_counts_and_bounds() {
        let l = PendingList::new(2);
        let ip: IpAddr = "10.1.1.1".parse().unwrap();
        l.record(&dev("A"), ip);
        l.record(&dev("A"), ip);
        assert_eq!(l.get("00E0FC-HG8245-A").unwrap().attempts, 2);
        l.record(&dev("B"), ip);
        l.record(&dev("C"), ip);
        assert_eq!(l.len(), 2, "dibatasi");
        assert!(l.remove("00E0FC-HG8245-C").is_some());
        assert_eq!(l.len(), 1);
    }
}
