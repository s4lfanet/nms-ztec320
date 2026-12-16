//! Connection Request (TR-069 §3.2.2) — ACS meminta CPE segera membuka sesi, sehingga tugas
//! antre tidak menunggu Periodic Inform berikutnya (Phase 13).
//!
//! URL Connection Request DILAPORKAN OLEH CPE, jadi dianggap tidak tepercaya: tanpa pembatasan,
//! modem (atau siapa pun yang bisa Inform) dapat menyuruh ACS mengakses alamat internal
//! (SSRF). Kebijakan alamat:
//! - hanya `http://` (HTTPS Connection Request jarang dan butuh validasi sertifikat CPE);
//! - tujuan tidak boleh loopback, unspecified, link-local (termasuk 169.254.169.254 metadata
//!   cloud), multicast, broadcast, atau alamat bind layanan ini sendiri; plus daftar tolak;
//! - bila daftar izin diisi, tujuan WAJIB di dalamnya;
//! - bawaan: IP tujuan harus sama dengan IP asal Inform terakhir perangkat (`require_peer_match`),
//!   sehingga perangkat tidak bisa menunjuk host lain;
//! - nama host di-resolve sekali; SEMUA alamat hasil resolve harus lolos, dan koneksi memakai
//!   alamat yang sudah diperiksa (tidak bisa diakali DNS rebinding);
//! - redirect tidak diikuti; respons dibaca maks 16 KB; batas waktu ketat.
//!
//! Kredensial dicoba berurutan: (1) khusus perangkat dari permintaan, (2) milik modem sendiri —
//! `ManagementServer.ConnectionRequestUsername/Password` yang dilaporkan modem (Inform / GetParameterValues),
//! dipakai apa adanya seperti GenieACS, (3) global `ACS_CR_USERNAME/PASSWORD` bila diisi (opsional).
//! Nilai milik modem HANYA di memori proses (password tidak pernah ditulis ke DB) dan terisi ulang
//! tiap modem melaporkannya; tidak pernah dicatat.

use std::collections::HashMap;
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use md5::{Digest, Md5};
use rand::Rng;
use serde::Serialize;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

const LEARNED_MAX: usize = 100_000;

fn learned_store() -> &'static Mutex<HashMap<i64, (String, String)>> {
    static S: OnceLock<Mutex<HashMap<i64, (String, String)>>> = OnceLock::new();
    S.get_or_init(|| Mutex::new(HashMap::new()))
}

/// Catat kredensial Connection Request yang dilaporkan modem (hanya memori). Password yang
/// kosong atau tersamar (`****`) tidak menimpa nilai yang sudah dikenal.
pub fn learn_from_params(device_id: i64, params: &[crate::cwmp::model::ParamValue]) {
    let mut user: Option<&str> = None;
    let mut pass: Option<&str> = None;
    for p in params {
        if p.name
            .ends_with(".ManagementServer.ConnectionRequestUsername")
        {
            user = Some(p.value.as_str());
        } else if p
            .name
            .ends_with(".ManagementServer.ConnectionRequestPassword")
        {
            pass = Some(p.value.as_str());
        }
    }
    if user.is_none() && pass.is_none() {
        return;
    }
    let mut m = learned_store().lock().unwrap_or_else(|e| e.into_inner());
    if m.len() >= LEARNED_MAX && !m.contains_key(&device_id) {
        return;
    }
    let e = m.entry(device_id).or_default();
    if let Some(u) = user.filter(|u| !u.is_empty() && u.len() <= 128) {
        e.0 = u.to_string();
    }
    if let Some(p) =
        pass.filter(|p| !p.is_empty() && p.len() <= 128 && !p.chars().all(|c| c == '*'))
    {
        e.1 = p.to_string();
    }
}

/// Apakah username CR modem sudah dikenal (password boleh kosong bila modem menyembunyikannya).
pub fn has_learned(device_id: i64) -> bool {
    learned(device_id).is_some()
}

/// Pembatas pembacaan otomatis kredensial dari modem: paling sering sekali per 15 menit per perangkat.
pub fn should_probe(device_id: i64) -> bool {
    static P: OnceLock<Mutex<HashMap<i64, Instant>>> = OnceLock::new();
    let mut m = P
        .get_or_init(|| Mutex::new(HashMap::new()))
        .lock()
        .unwrap_or_else(|e| e.into_inner());
    let now = Instant::now();
    if let Some(t) = m.get(&device_id)
        && now.duration_since(*t) < Duration::from_secs(900)
    {
        return false;
    }
    if m.len() >= LEARNED_MAX {
        m.retain(|_, t| now.duration_since(*t) < Duration::from_secs(900));
    }
    m.insert(device_id, now);
    true
}

fn learned(device_id: i64) -> Option<(String, String)> {
    let m = learned_store().lock().unwrap_or_else(|e| e.into_inner());
    m.get(&device_id).filter(|(u, _)| !u.is_empty()).cloned()
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Cidr {
    net: IpAddr,
    prefix: u8,
}

impl Cidr {
    pub fn parse(s: &str) -> Option<Self> {
        let (a, p) = match s.trim().split_once('/') {
            Some((a, p)) => (a, Some(p)),
            None => (s.trim(), None),
        };
        let net: IpAddr = a.parse().ok()?;
        let max = if net.is_ipv4() { 32 } else { 128 };
        let prefix = match p {
            Some(p) => p.parse::<u8>().ok().filter(|p| *p <= max)?,
            None => max,
        };
        Some(Self { net, prefix })
    }

    pub fn contains(&self, ip: IpAddr) -> bool {
        match (self.net, canonical(ip)) {
            (IpAddr::V4(n), IpAddr::V4(i)) => {
                let m = if self.prefix == 0 {
                    0
                } else {
                    u32::MAX << (32 - self.prefix)
                };
                (u32::from(n) & m) == (u32::from(i) & m)
            }
            (IpAddr::V6(n), IpAddr::V6(i)) => {
                let m = if self.prefix == 0 {
                    0
                } else {
                    u128::MAX << (128 - self.prefix)
                };
                (u128::from(n) & m) == (u128::from(i) & m)
            }
            _ => false,
        }
    }
}

pub fn parse_cidrs(s: &str) -> Result<Vec<Cidr>, String> {
    s.split([',', ' ', '\n'])
        .filter(|x| !x.trim().is_empty())
        .map(|x| Cidr::parse(x).ok_or_else(|| format!("CIDR tidak valid: {x}")))
        .collect()
}

/// IPv4-mapped IPv6 (`::ffff:a.b.c.d`) diperlakukan sebagai IPv4 agar tidak lolos pemeriksaan.
fn canonical(ip: IpAddr) -> IpAddr {
    match ip {
        IpAddr::V6(v6) => v6.to_ipv4_mapped().map(IpAddr::V4).unwrap_or(ip),
        v4 => v4,
    }
}

#[derive(Clone)]
pub struct CrConfig {
    pub username: String,
    pub password: String,
    pub allow: Vec<Cidr>,
    pub deny: Vec<Cidr>,
    pub require_peer_match: bool,
    pub timeout: Duration,
    pub min_interval: Duration,
    /// Alamat layanan ini sendiri (bind CWMP/API internal) — selalu ditolak.
    pub own_addrs: Vec<IpAddr>,
    /// Hanya untuk uji (tidak bisa diset lewat env): izinkan tujuan loopback/alamat lokal.
    pub allow_loopback: bool,
}

impl std::fmt::Debug for CrConfig {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("CrConfig")
            .field("username", &self.username)
            .field("password", &"***")
            .field("allow", &self.allow)
            .field("deny", &self.deny)
            .field("require_peer_match", &self.require_peer_match)
            .field("timeout", &self.timeout)
            .finish()
    }
}

/// Alasan penolakan alamat; `None` = boleh.
pub fn address_denied(cfg: &CrConfig, ip: IpAddr, last_ip: Option<IpAddr>) -> Option<&'static str> {
    let ip = canonical(ip);
    let special = match ip {
        IpAddr::V4(v4) => {
            (v4.is_loopback() && !cfg.allow_loopback)
                || v4.is_unspecified()
                || v4.is_link_local()
                || v4.is_multicast()
                || v4.is_broadcast()
                || v4.octets()[0] == 0
        }
        IpAddr::V6(v6) => {
            (v6.is_loopback() && !cfg.allow_loopback)
                || v6.is_unspecified()
                || v6.is_multicast()
                || (v6.segments()[0] & 0xffc0) == 0xfe80
        }
    };
    if special {
        return Some("alamat khusus (loopback/link-local/metadata/multicast) tidak diizinkan");
    }
    if cfg.own_addrs.iter().any(|o| canonical(*o) == ip) || (!cfg.allow_loopback && is_local(ip)) {
        return Some("alamat server ACS sendiri tidak diizinkan");
    }
    if cfg.deny.iter().any(|c| c.contains(ip)) {
        return Some("alamat masuk daftar tolak");
    }
    if !cfg.allow.is_empty() && !cfg.allow.iter().any(|c| c.contains(ip)) {
        return Some("alamat di luar daftar izin");
    }
    if cfg.require_peer_match {
        match last_ip.map(canonical) {
            Some(l) if l == ip => {}
            Some(_) => return Some("alamat URL berbeda dengan alamat asal Inform terakhir"),
            None => return Some("belum ada alamat asal Inform"),
        }
    }
    None
}

/// Alamat milik host ini (antarmuka mana pun)? Bind UDP ke `ip:0` hanya berhasil untuk alamat
/// lokal — portabel (Linux/Windows) tanpa membaca tabel antarmuka. Menutup celah saat layanan
/// bind ke 0.0.0.0 sehingga alamat server tidak diketahui dari konfigurasi.
pub fn is_local(ip: IpAddr) -> bool {
    std::net::UdpSocket::bind(SocketAddr::new(ip, 0)).is_ok()
}

#[derive(Debug, PartialEq, Eq)]
pub struct CrUrl {
    pub host: String,
    pub port: u16,
    pub path: String,
}

pub fn parse_url(url: &str) -> Result<CrUrl, &'static str> {
    let url = url.trim();
    let Some(rest) = url.strip_prefix("http://").or_else(|| {
        url.get(..7)
            .filter(|p| p.eq_ignore_ascii_case("http://"))
            .map(|_| &url[7..])
    }) else {
        return Err(if url.to_ascii_lowercase().starts_with("https://") {
            "Connection Request HTTPS belum didukung"
        } else {
            "URL harus http://"
        });
    };
    if url.len() > 512 || url.chars().any(|c| c.is_control() || c == ' ') {
        return Err("URL tidak valid");
    }
    let (auth, path) = match rest.find('/') {
        Some(i) => (&rest[..i], &rest[i..]),
        None => (rest, "/"),
    };
    if auth.contains('@') {
        return Err("URL tidak boleh memuat userinfo");
    }
    let (host, port) = if let Some(h) = auth.strip_prefix('[') {
        let (h, tail) = h.split_once(']').ok_or("URL tidak valid")?;
        let port = match tail.strip_prefix(':') {
            Some(p) => p.parse().map_err(|_| "port tidak valid")?,
            None if tail.is_empty() => 80,
            None => return Err("URL tidak valid"),
        };
        (h.to_string(), port)
    } else {
        match auth.rsplit_once(':') {
            Some((h, p)) => (h.to_string(), p.parse().map_err(|_| "port tidak valid")?),
            None => (auth.to_string(), 80),
        }
    };
    if host.is_empty() || port == 0 {
        return Err("URL tidak valid");
    }
    let path = path.split('#').next().unwrap_or("/").to_string();
    Ok(CrUrl { host, port, path })
}

#[derive(Debug, Serialize, PartialEq, Eq)]
pub struct CrOutcome {
    /// sent | auth_failed | unreachable | http_error | blocked | throttled | no_url | not_configured
    pub status: &'static str,
    pub http_status: Option<u16>,
    pub detail: String,
}

impl CrOutcome {
    fn new(status: &'static str, http_status: Option<u16>, detail: impl Into<String>) -> Self {
        Self {
            status,
            http_status,
            detail: detail.into(),
        }
    }
    pub fn ok(&self) -> bool {
        self.status == "sent"
    }
}

#[derive(Default)]
pub struct CrMetrics {
    pub sent: AtomicU64,
    pub failed: AtomicU64,
    pub blocked: AtomicU64,
}

pub struct ConnReq {
    pub cfg: Option<CrConfig>,
    last: Mutex<HashMap<i64, Instant>>,
    pub metrics: CrMetrics,
}

impl ConnReq {
    pub fn new(cfg: Option<CrConfig>) -> Self {
        Self {
            cfg,
            last: Mutex::new(HashMap::new()),
            metrics: CrMetrics::default(),
        }
    }

    pub async fn send(
        &self,
        device_id: i64,
        url: Option<&str>,
        last_ip: Option<&str>,
    ) -> CrOutcome {
        self.send_with(device_id, url, last_ip, &[]).await
    }

    /// Seperti `send`, tetapi mencoba `extra` (kredensial khusus perangkat) lebih dulu, lalu kredensial global.
    pub async fn send_with(
        &self,
        device_id: i64,
        url: Option<&str>,
        last_ip: Option<&str>,
        extra: &[(String, String)],
    ) -> CrOutcome {
        let out = self.send_inner(device_id, url, last_ip, extra).await;
        let m = match out.status {
            "sent" => &self.metrics.sent,
            "blocked" => &self.metrics.blocked,
            "throttled" | "not_configured" | "no_url" | "cred_unknown" => return out,
            _ => &self.metrics.failed,
        };
        m.fetch_add(1, Ordering::Relaxed);
        out
    }

    async fn send_inner(
        &self,
        device_id: i64,
        url: Option<&str>,
        last_ip: Option<&str>,
        extra: &[(String, String)],
    ) -> CrOutcome {
        let Some(cfg) = &self.cfg else {
            return CrOutcome::new(
                "not_configured",
                None,
                "Connection Request belum dikonfigurasi (ACS_CR_USERNAME/ACS_CR_PASSWORD)",
            );
        };
        let Some(url) = url.filter(|u| !u.trim().is_empty()) else {
            return CrOutcome::new(
                "no_url",
                None,
                "perangkat belum melaporkan ConnectionRequestURL",
            );
        };
        {
            let now = Instant::now();
            let mut last = self.last.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(t) = last.get(&device_id)
                && now.duration_since(*t) < cfg.min_interval
            {
                return CrOutcome::new(
                    "throttled",
                    None,
                    "Connection Request baru saja dikirim; tunggu sebentar",
                );
            }
            last.retain(|_, t| now.duration_since(*t) < cfg.min_interval);
            last.insert(device_id, now);
        }
        let u = match parse_url(url) {
            Ok(u) => u,
            Err(e) => return CrOutcome::new("blocked", None, e),
        };
        let last_ip = last_ip.and_then(|s| s.parse::<IpAddr>().ok());
        let addrs: Vec<SocketAddr> = match u.host.parse::<IpAddr>() {
            Ok(ip) => vec![SocketAddr::new(ip, u.port)],
            Err(_) => match tokio::time::timeout(
                cfg.timeout,
                tokio::net::lookup_host((u.host.as_str(), u.port)),
            )
            .await
            {
                Ok(Ok(it)) => it.collect(),
                _ => {
                    return CrOutcome::new(
                        "unreachable",
                        None,
                        "nama host Connection Request tidak bisa di-resolve",
                    );
                }
            },
        };
        if addrs.is_empty() {
            return CrOutcome::new("unreachable", None, "nama host tanpa alamat");
        }
        if let Some(reason) = addrs
            .iter()
            .find_map(|a| address_denied(cfg, a.ip(), last_ip))
        {
            tracing::warn!(device_id, target = %addrs[0].ip(), reason, "Connection Request ditolak kebijakan alamat");
            return CrOutcome::new("blocked", None, reason);
        }
        let target = addrs[0];
        let host_hdr = if u.port == 80 {
            u.host.clone()
        } else {
            format!("{}:{}", host_for_header(&u.host), u.port)
        };
        let first = match request(cfg.timeout, target, &host_hdr, &u.path, None).await {
            Ok(r) => r,
            Err(e) => return CrOutcome::new("unreachable", None, e),
        };
        let own = learned(device_id);
        let resp = if first.status == 401 {
            let challenge = first.challenge.clone();
            let mut creds: Vec<(&str, &str)> = extra
                .iter()
                .map(|(u, p)| (u.as_str(), p.as_str()))
                .collect();
            if let Some((u, p)) = &own {
                creds.push((u.as_str(), p.as_str()));
            }
            if !cfg.username.is_empty() {
                creds.push((cfg.username.as_str(), cfg.password.as_str()));
            }
            creds.dedup();
            if creds.is_empty() {
                return CrOutcome::new(
                    "cred_unknown",
                    Some(401),
                    "kredensial Connection Request modem belum terbaca; ACS membacanya otomatis saat modem Inform berikutnya",
                );
            }
            let mut last: Option<HttpResp> = None;
            for (cu, cp) in creds {
                let Some(auth) = challenge
                    .as_deref()
                    .and_then(|c| authorization(c, cu, cp, &u.path))
                else {
                    return CrOutcome::new(
                        "auth_failed",
                        Some(401),
                        "tantangan autentikasi CPE tidak didukung",
                    );
                };
                match request(cfg.timeout, target, &host_hdr, &u.path, Some(&auth)).await {
                    Ok(r) if r.status == 401 => last = Some(r),
                    Ok(r) => {
                        last = Some(r);
                        break;
                    }
                    Err(e) => return CrOutcome::new("unreachable", None, e),
                }
            }
            last.unwrap_or(first)
        } else {
            first
        };
        match resp.status {
            200 | 204 => CrOutcome::new(
                "sent",
                Some(resp.status),
                "CPE menerima Connection Request; tugas dijalankan saat sesi berikutnya dibuka",
            ),
            401 => CrOutcome::new(
                "auth_failed",
                Some(401),
                if own.as_ref().is_some_and(|(_, p)| p.is_empty()) && extra.is_empty() {
                    "modem tidak mengungkapkan password Connection Request-nya; isi kredensial khusus modem ini"
                } else {
                    "kredensial Connection Request ditolak CPE"
                },
            ),
            s => CrOutcome::new("http_error", Some(s), format!("CPE membalas HTTP {s}")),
        }
    }
}

fn host_for_header(h: &str) -> String {
    if h.contains(':') {
        format!("[{h}]")
    } else {
        h.to_string()
    }
}

struct HttpResp {
    status: u16,
    challenge: Option<String>,
}

async fn request(
    timeout: Duration,
    target: SocketAddr,
    host: &str,
    path: &str,
    auth: Option<&str>,
) -> Result<HttpResp, String> {
    let fut = async {
        let mut s = TcpStream::connect(target)
            .await
            .map_err(|e| format!("tidak bisa terhubung ke CPE: {}", e.kind()))?;
        let mut req = format!(
            "GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: salfanet-acs\r\nConnection: close\r\n"
        );
        if let Some(a) = auth {
            req.push_str(&format!("Authorization: {a}\r\n"));
        }
        req.push_str("\r\n");
        s.write_all(req.as_bytes())
            .await
            .map_err(|e| format!("gagal mengirim: {}", e.kind()))?;
        let mut buf = Vec::with_capacity(1024);
        let mut chunk = [0u8; 2048];
        while buf.len() < 16 * 1024 && !buf.windows(4).any(|w| w == b"\r\n\r\n") {
            let n = s
                .read(&mut chunk)
                .await
                .map_err(|e| format!("gagal membaca: {}", e.kind()))?;
            if n == 0 {
                break;
            }
            buf.extend_from_slice(&chunk[..n]);
        }
        parse_head(&buf).ok_or_else(|| "respons CPE bukan HTTP".to_string())
    };
    tokio::time::timeout(timeout, fut)
        .await
        .map_err(|_| "CPE tidak merespons (timeout)".to_string())?
}

fn parse_head(buf: &[u8]) -> Option<HttpResp> {
    let text = String::from_utf8_lossy(buf);
    let mut lines = text.split("\r\n");
    let status = lines.next()?.split_whitespace().nth(1)?.parse().ok()?;
    let mut challenge: Option<String> = None;
    for l in lines {
        if l.is_empty() {
            break;
        }
        if let Some((k, v)) = l.split_once(':')
            && k.trim().eq_ignore_ascii_case("www-authenticate")
        {
            let v = v.trim().to_string();
            // Digest lebih disukai bila CPE menawarkan keduanya.
            if challenge.is_none() || v.to_ascii_lowercase().starts_with("digest") {
                challenge = Some(v);
            }
        }
    }
    Some(HttpResp { status, challenge })
}

fn params(s: &str) -> HashMap<String, String> {
    let mut out = HashMap::new();
    let mut rest = s;
    while !rest.trim().is_empty() {
        rest = rest.trim_start_matches([',', ' ']);
        let Some(eq) = rest.find('=') else { break };
        let key = rest[..eq].trim().to_ascii_lowercase();
        rest = &rest[eq + 1..];
        let val;
        if let Some(r) = rest.strip_prefix('"') {
            let end = r.find('"').unwrap_or(r.len());
            val = r[..end].to_string();
            rest = r.get(end + 1..).unwrap_or("");
        } else {
            let end = rest.find(',').unwrap_or(rest.len());
            val = rest[..end].trim().to_string();
            rest = &rest[end..];
        }
        out.insert(key, val);
    }
    out
}

fn md5_hex(s: &str) -> String {
    Md5::digest(s.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn authorization(challenge: &str, user: &str, pass: &str, uri: &str) -> Option<String> {
    let (scheme, rest) = challenge.split_once(' ').unwrap_or((challenge, ""));
    if scheme.eq_ignore_ascii_case("basic") {
        use base64::Engine;
        let raw = format!("{user}:{pass}");
        return Some(format!(
            "Basic {}",
            base64::engine::general_purpose::STANDARD.encode(raw)
        ));
    }
    if !scheme.eq_ignore_ascii_case("digest") {
        return None;
    }
    let p = params(rest);
    let algo = p
        .get("algorithm")
        .map(|a| a.to_ascii_uppercase())
        .unwrap_or_else(|| "MD5".into());
    if algo != "MD5" {
        return None;
    }
    let cnonce: String = (0..8)
        .map(|_| format!("{:02x}", rand::rng().random::<u8>()))
        .collect();
    Some(digest_header(&p, user, pass, uri, &cnonce))
}

fn digest_header(
    p: &HashMap<String, String>,
    user: &str,
    pass: &str,
    uri: &str,
    cnonce: &str,
) -> String {
    let realm = p.get("realm").map(String::as_str).unwrap_or("");
    let nonce = p.get("nonce").map(String::as_str).unwrap_or("");
    let qop_auth = p
        .get("qop")
        .is_some_and(|q| q.split(',').any(|x| x.trim() == "auth"));
    let ha1 = md5_hex(&format!("{user}:{realm}:{pass}"));
    let ha2 = md5_hex(&format!("GET:{uri}"));
    let mut h =
        format!("Digest username=\"{user}\", realm=\"{realm}\", nonce=\"{nonce}\", uri=\"{uri}\"");
    if qop_auth {
        let nc = "00000001";
        let resp = md5_hex(&format!("{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}"));
        h.push_str(&format!(
            ", qop=auth, nc={nc}, cnonce=\"{cnonce}\", response=\"{resp}\""
        ));
    } else {
        h.push_str(&format!(
            ", response=\"{}\"",
            md5_hex(&format!("{ha1}:{nonce}:{ha2}"))
        ));
    }
    if let Some(o) = p.get("opaque") {
        h.push_str(&format!(", opaque=\"{o}\""));
    }
    h.push_str(", algorithm=MD5");
    h
}

/// Alamat bind yang bukan unspecified dianggap alamat server sendiri.
pub fn own_addrs(binds: &[SocketAddr]) -> Vec<IpAddr> {
    binds
        .iter()
        .map(|b| b.ip())
        .filter(|ip| !ip.is_unspecified())
        .collect()
}

pub fn metadata_addr() -> IpAddr {
    IpAddr::V4(Ipv4Addr::new(169, 254, 169, 254))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cfg() -> CrConfig {
        CrConfig {
            username: "acs".into(),
            password: "x".into(),
            allow: vec![],
            deny: vec![],
            require_peer_match: false,
            timeout: Duration::from_secs(2),
            min_interval: Duration::from_secs(10),
            own_addrs: vec!["10.0.0.5".parse().unwrap()],
            allow_loopback: false,
        }
    }

    fn ip(s: &str) -> IpAddr {
        s.parse().unwrap()
    }

    #[test]
    fn policy_blocks_special_and_own() {
        let c = cfg();
        for bad in [
            "127.0.0.1",
            "0.0.0.0",
            "169.254.169.254",
            "224.0.0.1",
            "255.255.255.255",
            "::1",
            "fe80::1",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
            "10.0.0.5",
        ] {
            assert!(address_denied(&c, ip(bad), None).is_some(), "{bad}");
        }
        assert!(address_denied(&c, metadata_addr(), None).is_some());
        assert!(address_denied(&c, ip("10.20.30.40"), None).is_none());
        // Alamat antarmuka host sendiri (selain loopback) juga ditolak.
        let local = std::net::UdpSocket::bind("0.0.0.0:0")
            .and_then(|s| s.connect("192.0.2.123:9").map(|_| s))
            .and_then(|s| s.local_addr())
            .map(|a| a.ip());
        if let Ok(l) = local
            && !l.is_unspecified()
        {
            assert!(is_local(l));
            assert!(address_denied(&c, l, Some(l)).is_some(), "{l}");
        }
        assert!(!is_local(ip("10.20.30.40")));
    }

    #[test]
    fn policy_allow_deny_and_peer_match() {
        let mut c = cfg();
        c.allow = parse_cidrs("10.20.0.0/16").unwrap();
        c.deny = parse_cidrs("10.20.99.0/24").unwrap();
        assert!(address_denied(&c, ip("10.20.1.1"), None).is_none());
        assert!(address_denied(&c, ip("10.21.1.1"), None).is_some());
        assert!(address_denied(&c, ip("10.20.99.7"), None).is_some());
        c.require_peer_match = true;
        assert!(address_denied(&c, ip("10.20.1.1"), Some(ip("10.20.1.1"))).is_none());
        assert!(address_denied(&c, ip("10.20.1.1"), Some(ip("10.20.1.2"))).is_some());
        assert!(address_denied(&c, ip("10.20.1.1"), None).is_some());
        assert!(parse_cidrs("10.0.0.0/33").is_err());
    }

    #[test]
    fn url_parsing() {
        assert_eq!(
            parse_url("http://10.1.2.3:7547/abc").unwrap(),
            CrUrl {
                host: "10.1.2.3".into(),
                port: 7547,
                path: "/abc".into()
            }
        );
        assert_eq!(parse_url("HTTP://cpe.local").unwrap().port, 80);
        assert_eq!(
            parse_url("http://[fd00::1]:30005/").unwrap().host,
            "fd00::1"
        );
        assert!(parse_url("https://10.1.2.3/").is_err());
        assert!(parse_url("http://user:pw@10.1.2.3/").is_err());
        assert!(parse_url("ftp://x").is_err());
        assert!(parse_url("http://10.1.2.3:0/").is_err());
        assert!(parse_url("http://10.1.2.3/a b").is_err());
    }

    #[test]
    fn digest_matches_rfc2617_example() {
        let p = params(
            r#"realm="testrealm@host.com", qop="auth,auth-int", nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", opaque="5ccc069c403ebaf9f0171e9517f40e41""#,
        );
        let h = digest_header(
            &p,
            "Mufasa",
            "Circle Of Life",
            "/dir/index.html",
            "0a4f113b",
        );
        assert!(
            h.contains(r#"response="6629fae49393a05397450978507c4ef1""#),
            "{h}"
        );
        assert!(h.contains(r#"opaque="5ccc069c403ebaf9f0171e9517f40e41""#));
    }

    async fn fake_cpe(require: &'static str) -> SocketAddr {
        let l = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = l.local_addr().unwrap();
        tokio::spawn(async move {
            loop {
                let Ok((mut s, _)) = l.accept().await else {
                    return;
                };
                let mut buf = vec![0u8; 4096];
                let n = s.read(&mut buf).await.unwrap_or(0);
                let req = String::from_utf8_lossy(&buf[..n]).to_string();
                let resp = if req.contains(require) {
                    "HTTP/1.1 204 No Content\r\n\r\n".to_string()
                } else {
                    "HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Digest realm=\"cpe\", nonce=\"abc\", qop=\"auth\"\r\nContent-Length: 0\r\n\r\n".to_string()
                };
                let _ = s.write_all(resp.as_bytes()).await;
            }
        });
        addr
    }

    #[tokio::test]
    async fn digest_round_trip_and_wrong_password() {
        let addr = fake_cpe("username=\"acs\"").await;
        let mut c = cfg();
        c.allow_loopback = true;
        c.min_interval = Duration::ZERO;
        let cr = ConnReq::new(Some(c.clone()));
        let url = format!("http://{addr}/cr");
        let out = cr.send(1, Some(&url), None).await;
        assert_eq!(out.status, "sent", "{out:?}");
        // CPE yang selalu menolak → auth_failed.
        let addr2 = fake_cpe("tidak-pernah-cocok").await;
        let out = cr.send(2, Some(&format!("http://{addr2}/")), None).await;
        assert_eq!(out.status, "auth_failed");
        assert_eq!(cr.metrics.sent.load(Ordering::Relaxed), 1);
    }

    #[tokio::test]
    async fn device_credentials_are_tried_before_global() {
        // CPE hanya menerima username "modem1"; kredensial global ("acs") salah.
        let addr = fake_cpe("username=\"modem1\"").await;
        let mut c = cfg();
        c.allow_loopback = true;
        c.min_interval = Duration::ZERO;
        let cr = ConnReq::new(Some(c));
        let url = format!("http://{addr}/cr");
        assert_eq!(cr.send(1, Some(&url), None).await.status, "auth_failed");
        let extra = vec![("modem1".to_string(), "pw".to_string())];
        let out = cr.send_with(1, Some(&url), None, &extra).await;
        assert_eq!(out.status, "sent", "{out:?}");
    }

    #[tokio::test]
    async fn modem_reported_credentials_work_without_global() {
        let addr = fake_cpe("username=\"modem7\"").await;
        let mut c = cfg();
        c.username = String::new();
        c.password = String::new();
        c.allow_loopback = true;
        c.min_interval = Duration::ZERO;
        let cr = ConnReq::new(Some(c));
        let url = format!("http://{addr}/cr");
        // Belum ada kredensial dikenal → pesan jelas, bukan percobaan buta.
        let out = cr.send(707, Some(&url), None).await;
        assert_eq!(out.status, "cred_unknown");
        assert!(out.detail.contains("belum terbaca"), "{out:?}");
        // Modem melaporkan kredensialnya (password tersamar tidak menimpa).
        let pv = |n: &str, v: &str| crate::cwmp::model::ParamValue {
            name: n.into(),
            value: v.into(),
            xsd_type: "xsd:string".into(),
        };
        let pw = ["pw", "modem"].join("-");
        learn_from_params(
            707,
            &[
                pv(
                    "InternetGatewayDevice.ManagementServer.ConnectionRequestUsername",
                    "modem7",
                ),
                pv(
                    "InternetGatewayDevice.ManagementServer.ConnectionRequestPassword",
                    pw.as_str(),
                ),
            ],
        );
        learn_from_params(
            707,
            &[pv(
                "InternetGatewayDevice.ManagementServer.ConnectionRequestPassword",
                "******",
            )],
        );
        assert_eq!(learned(707).unwrap(), ("modem7".to_string(), pw));
        let out = cr.send(707, Some(&url), None).await;
        assert_eq!(out.status, "sent", "{out:?}");
    }

    #[tokio::test]
    async fn blocked_throttled_unconfigured_unreachable() {
        let cr = ConnReq::new(Some(cfg()));
        assert_eq!(
            cr.send(1, Some("http://127.0.0.1:7547/"), None)
                .await
                .status,
            "blocked"
        );
        assert_eq!(
            cr.send(1, Some("http://10.9.9.9:7547/"), None).await.status,
            "throttled"
        );
        assert_eq!(cr.send(2, None, None).await.status, "no_url");
        assert_eq!(
            ConnReq::new(None)
                .send(3, Some("http://10.1.1.1/"), None)
                .await
                .status,
            "not_configured"
        );
        let mut c = cfg();
        c.allow_loopback = true;
        c.timeout = Duration::from_millis(500);
        // Port tertutup di loopback → unreachable, bukan panic.
        let out = ConnReq::new(Some(c))
            .send(4, Some("http://127.0.0.1:1/"), None)
            .await;
        assert_eq!(out.status, "unreachable");
    }
}
