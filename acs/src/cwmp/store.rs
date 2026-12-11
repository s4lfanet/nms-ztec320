//! Penyimpanan sesi aktif di memori dengan batas jumlah dan umur idle.
//! Satu sesi per perangkat; satu kunci per sesi (permintaan dalam sesi diproses berurutan).

use std::collections::HashMap;
use std::net::IpAddr;
use std::sync::Arc;
use std::time::{Duration, Instant};

use tokio::sync::Mutex;

use super::session::Session;

pub type SessionRef = Arc<Mutex<Session>>;

struct Entry {
    session: SessionRef,
    device: String,
    peer: Option<IpAddr>,
    last: Instant,
}

#[derive(Default)]
struct Inner {
    by_cookie: HashMap<String, Entry>,
    by_device: HashMap<String, String>,
}

pub struct SessionStore {
    inner: std::sync::Mutex<Inner>,
    max_sessions: usize,
    idle_timeout: Duration,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Full;

impl SessionStore {
    pub fn new(max_sessions: usize, idle_timeout: Duration) -> Self {
        Self {
            inner: Default::default(),
            max_sessions,
            idle_timeout,
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Inner> {
        // Kunci hanya dipegang untuk operasi peta singkat; panic di tempat lain tidak meracuni data.
        self.inner.lock().unwrap_or_else(|p| p.into_inner())
    }

    pub fn len(&self) -> usize {
        self.lock().by_cookie.len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn has_capacity(&self) -> bool {
        self.len() < self.max_sessions
    }

    /// Menyimpan sesi baru. Sesi lama perangkat yang sama dikembalikan agar
    /// pemanggil dapat menutupnya (`abandon`).
    pub fn insert(
        &self,
        cookie: String,
        device: String,
        peer: Option<IpAddr>,
        session: Session,
    ) -> Result<(SessionRef, Option<SessionRef>), Full> {
        let mut g = self.lock();
        let old = g
            .by_device
            .remove(&device)
            .and_then(|c| g.by_cookie.remove(&c))
            .map(|e| e.session);
        if g.by_cookie.len() >= self.max_sessions {
            return Err(Full);
        }
        let s = Arc::new(Mutex::new(session));
        g.by_device.insert(device.clone(), cookie.clone());
        g.by_cookie.insert(
            cookie,
            Entry {
                session: s.clone(),
                device,
                peer,
                last: Instant::now(),
            },
        );
        Ok((s, old))
    }

    pub fn get(&self, cookie: &str) -> Option<SessionRef> {
        let mut g = self.lock();
        let e = g.by_cookie.get_mut(cookie)?;
        e.last = Instant::now();
        Some(e.session.clone())
    }

    /// Cadangan untuk CPE yang tidak mengembalikan cookie: hanya bila tepat satu
    /// sesi aktif dari IP itu (CPE di balik NAT yang sama tidak boleh tertukar).
    pub fn find_by_peer(&self, ip: IpAddr) -> Option<(String, SessionRef)> {
        let mut g = self.lock();
        let mut it = g.by_cookie.iter_mut().filter(|(_, e)| e.peer == Some(ip));
        let (cookie, e) = it.next()?;
        if it.next().is_some() {
            return None;
        }
        e.last = Instant::now();
        Some((cookie.clone(), e.session.clone()))
    }

    pub fn remove(&self, cookie: &str) -> Option<SessionRef> {
        let mut g = self.lock();
        let e = g.by_cookie.remove(cookie)?;
        if g.by_device.get(&e.device).is_some_and(|c| c == cookie) {
            g.by_device.remove(&e.device);
        }
        Some(e.session)
    }

    /// Melepas sesi yang idle melewati batas; pemanggil menutupnya.
    pub fn take_expired(&self, now: Instant) -> Vec<SessionRef> {
        let mut g = self.lock();
        let expired: Vec<String> = g
            .by_cookie
            .iter()
            .filter(|(_, e)| now.duration_since(e.last) > self.idle_timeout)
            .map(|(c, _)| c.clone())
            .collect();
        let mut out = Vec::with_capacity(expired.len());
        for c in expired {
            if let Some(e) = g.by_cookie.remove(&c) {
                if g.by_device.get(&e.device).is_some_and(|x| *x == c) {
                    g.by_device.remove(&e.device);
                }
                out.push(e.session);
            }
        }
        out
    }
}
