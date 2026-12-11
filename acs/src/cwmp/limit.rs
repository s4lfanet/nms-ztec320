//! Pembatas per alamat IP untuk endpoint CWMP (Phase 13).
//!
//! - Inform per menit per IP (jendela tetap). Melindungi DB dari CPE yang Inform berulang
//!   (bug firmware) atau banjir permintaan. 0 = mati.
//! - Blokir sementara IP yang gagal autentikasi berkali-kali (tebak kata sandi ACS).
//!
//! Data hanya di memori dan dibatasi ukurannya; bila penuh, entri yang sudah kedaluwarsa
//! dibuang dulu, lalu IP baru tidak dibatasi (gagal-terbuka) dan dihitung di metrik —
//! lebih baik daripada menolak semua modem karena tabel penuh.

use std::collections::HashMap;
use std::net::IpAddr;
use std::sync::Mutex;
use std::time::{Duration, Instant};

const WINDOW: Duration = Duration::from_secs(60);
const FAIL_WINDOW: Duration = Duration::from_secs(600);

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LimitConfig {
    pub informs_per_min: u32,
    pub auth_fail_max: u32,
    pub auth_block: Duration,
    pub max_entries: usize,
}

impl LimitConfig {
    /// Semua pembatasan mati (dipakai tes dan benchmark).
    pub fn off() -> Self {
        Self {
            informs_per_min: 0,
            auth_fail_max: 0,
            ..Self::default()
        }
    }
}

impl Default for LimitConfig {
    fn default() -> Self {
        Self {
            informs_per_min: 20,
            auth_fail_max: 10,
            auth_block: Duration::from_secs(600),
            max_entries: 200_000,
        }
    }
}

#[derive(Debug)]
struct Entry {
    window_start: Instant,
    informs: u32,
    fail_start: Instant,
    fails: u32,
    blocked_until: Option<Instant>,
}

impl Entry {
    fn new(now: Instant) -> Self {
        Self {
            window_start: now,
            informs: 0,
            fail_start: now,
            fails: 0,
            blocked_until: None,
        }
    }

    fn expired(&self, now: Instant) -> bool {
        now.duration_since(self.window_start) >= WINDOW
            && now.duration_since(self.fail_start) >= FAIL_WINDOW
            && self.blocked_until.is_none_or(|b| now >= b)
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum Verdict {
    Allow,
    /// Ditolak; detik sampai boleh mencoba lagi.
    Limited(u64),
}

pub struct PeerLimiter {
    cfg: LimitConfig,
    map: Mutex<HashMap<IpAddr, Entry>>,
}

impl PeerLimiter {
    pub fn new(cfg: LimitConfig) -> Self {
        Self {
            cfg,
            map: Mutex::new(HashMap::new()),
        }
    }

    pub fn config(&self) -> &LimitConfig {
        &self.cfg
    }

    fn with_entry<R>(
        &self,
        ip: IpAddr,
        now: Instant,
        f: impl FnOnce(&mut Entry) -> R,
    ) -> Option<R> {
        let mut map = self.map.lock().unwrap_or_else(|e| e.into_inner());
        if !map.contains_key(&ip) && map.len() >= self.cfg.max_entries {
            map.retain(|_, e| !e.expired(now));
            if map.len() >= self.cfg.max_entries {
                return None;
            }
        }
        Some(f(map.entry(ip).or_insert_with(|| Entry::new(now))))
    }

    /// IP sedang diblokir karena terlalu sering gagal autentikasi?
    pub fn blocked(&self, ip: IpAddr, now: Instant) -> Verdict {
        let map = self.map.lock().unwrap_or_else(|e| e.into_inner());
        match map.get(&ip).and_then(|e| e.blocked_until) {
            Some(b) if now < b => Verdict::Limited(b.duration_since(now).as_secs().max(1)),
            _ => Verdict::Allow,
        }
    }

    /// Catat kegagalan autentikasi. `true` bila IP baru saja diblokir.
    pub fn auth_failed(&self, ip: IpAddr, now: Instant) -> bool {
        if self.cfg.auth_fail_max == 0 {
            return false;
        }
        let (max, block) = (self.cfg.auth_fail_max, self.cfg.auth_block);
        self.with_entry(ip, now, |e| {
            if now.duration_since(e.fail_start) >= FAIL_WINDOW {
                e.fail_start = now;
                e.fails = 0;
            }
            e.fails += 1;
            if e.fails >= max && e.blocked_until.is_none_or(|b| now >= b) {
                e.blocked_until = Some(now + block);
                e.fails = 0;
                e.fail_start = now;
                return true;
            }
            false
        })
        .unwrap_or(false)
    }

    pub fn auth_succeeded(&self, ip: IpAddr) {
        let mut map = self.map.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(e) = map.get_mut(&ip) {
            e.fails = 0;
        }
    }

    /// Satu Inform (awal sesi) dari IP ini. `None` = tabel penuh (tidak dibatasi).
    pub fn inform(&self, ip: IpAddr, now: Instant) -> Option<Verdict> {
        let max = self.cfg.informs_per_min;
        if max == 0 {
            return Some(Verdict::Allow);
        }
        self.with_entry(ip, now, |e| {
            if now.duration_since(e.window_start) >= WINDOW {
                e.window_start = now;
                e.informs = 0;
            }
            if e.informs >= max {
                let left = WINDOW.saturating_sub(now.duration_since(e.window_start));
                return Verdict::Limited(left.as_secs().max(1));
            }
            e.informs += 1;
            Verdict::Allow
        })
    }

    pub fn sweep(&self, now: Instant) {
        let mut map = self.map.lock().unwrap_or_else(|e| e.into_inner());
        map.retain(|_, e| !e.expired(now));
    }

    pub fn len(&self) -> usize {
        self.map.lock().unwrap_or_else(|e| e.into_inner()).len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn blocked_count(&self, now: Instant) -> usize {
        let map = self.map.lock().unwrap_or_else(|e| e.into_inner());
        map.values()
            .filter(|e| e.blocked_until.is_some_and(|b| now < b))
            .count()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ip(n: u8) -> IpAddr {
        IpAddr::from([10, 0, 0, n])
    }

    #[test]
    fn informs_limited_per_window_and_reset() {
        let l = PeerLimiter::new(LimitConfig {
            informs_per_min: 3,
            ..Default::default()
        });
        let t = Instant::now();
        for _ in 0..3 {
            assert_eq!(l.inform(ip(1), t), Some(Verdict::Allow));
        }
        assert!(matches!(
            l.inform(ip(1), t + Duration::from_secs(10)),
            Some(Verdict::Limited(50))
        ));
        assert_eq!(
            l.inform(ip(2), t),
            Some(Verdict::Allow),
            "IP lain tidak terpengaruh"
        );
        assert_eq!(l.inform(ip(1), t + WINDOW), Some(Verdict::Allow));
    }

    #[test]
    fn zero_disables() {
        let l = PeerLimiter::new(LimitConfig {
            informs_per_min: 0,
            auth_fail_max: 0,
            ..Default::default()
        });
        let t = Instant::now();
        for _ in 0..1000 {
            assert_eq!(l.inform(ip(1), t), Some(Verdict::Allow));
            assert!(!l.auth_failed(ip(1), t));
        }
        assert!(l.is_empty());
    }

    #[test]
    fn auth_failures_block_then_expire() {
        let l = PeerLimiter::new(LimitConfig {
            auth_fail_max: 3,
            auth_block: Duration::from_secs(100),
            ..Default::default()
        });
        let t = Instant::now();
        assert!(!l.auth_failed(ip(1), t));
        assert!(!l.auth_failed(ip(1), t));
        assert!(l.auth_failed(ip(1), t));
        assert_eq!(
            l.blocked(ip(1), t + Duration::from_secs(40)),
            Verdict::Limited(60)
        );
        assert_eq!(l.blocked(ip(2), t), Verdict::Allow);
        assert_eq!(l.blocked_count(t), 1);
        assert_eq!(
            l.blocked(ip(1), t + Duration::from_secs(100)),
            Verdict::Allow
        );
    }

    #[test]
    fn success_resets_failures() {
        let l = PeerLimiter::new(LimitConfig {
            auth_fail_max: 2,
            ..Default::default()
        });
        let t = Instant::now();
        assert!(!l.auth_failed(ip(1), t));
        l.auth_succeeded(ip(1));
        assert!(!l.auth_failed(ip(1), t));
        assert_eq!(l.blocked(ip(1), t), Verdict::Allow);
    }

    #[test]
    fn full_table_fails_open_after_sweeping_expired() {
        let l = PeerLimiter::new(LimitConfig {
            informs_per_min: 1,
            max_entries: 2,
            ..Default::default()
        });
        let t = Instant::now();
        l.inform(ip(1), t);
        l.inform(ip(2), t);
        assert_eq!(l.inform(ip(3), t), None);
        // Setelah entri lama kedaluwarsa, IP baru dapat tempat.
        assert_eq!(l.inform(ip(3), t + FAIL_WINDOW), Some(Verdict::Allow));
        assert!(l.len() <= 2);
    }
}
