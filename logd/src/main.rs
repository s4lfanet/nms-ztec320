//! salfanet-logd: terima syslog UDP/TCP, simpan ke SQLite harian. Dijalankan NMS sebagai proses anak;
//! keluar sendiri saat stdin ditutup. Status dikirim sebagai JSON per baris di stdout.
//!
//! Lingkungan: LOGD_PORT, LOGD_DIR, LOGD_KEEP_DAYS, LOGD_MAX_MB, LOGD_ALLOW (CIDR dipisah koma).

mod parse;
mod store;

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{IpAddr, TcpListener, TcpStream, UdpSocket};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{Receiver, SyncSender, TrySendError, sync_channel};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const QUEUE: usize = 20_000;
const PER_SOURCE_PER_SEC: u32 = 200;
const MAX_SOURCES: usize = 4096;
const MAX_TCP: usize = 64;
/// Alamat privat/CGNAT: syslog tidak berautentikasi, jadi internet ditolak secara bawaan.
const DEFAULT_ALLOW: &str =
    "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,127.0.0.0/8,fc00::/7,::1/128";

#[derive(Default)]
struct Counters {
    received: AtomicU64,
    stored: AtomicU64,
    dropped: AtomicU64,
    rejected: AtomicU64,
}

struct Net {
    addr: u128,
    mask: u128,
    v4: bool,
}

fn as_bits(ip: IpAddr) -> (u128, bool) {
    match ip.to_canonical() {
        IpAddr::V4(a) => (u32::from(a) as u128, true),
        IpAddr::V6(a) => (u128::from(a), false),
    }
}

fn parse_nets(csv: &str) -> Vec<Net> {
    csv.split(',')
        .filter_map(|c| {
            let c = c.trim();
            let (ip, len) = match c.split_once('/') {
                Some((ip, len)) => (ip, Some(len.parse::<u32>().ok()?)),
                None => (c, None),
            };
            let (addr, v4) = as_bits(ip.parse().ok()?);
            let width = if v4 { 32 } else { 128 };
            let len = len.unwrap_or(width).min(width);
            let full = if v4 { u32::MAX as u128 } else { u128::MAX };
            let mask = if len == 0 {
                0
            } else {
                (full << (width - len)) & full
            };
            Some(Net {
                addr: addr & mask,
                mask,
                v4,
            })
        })
        .collect()
}

fn allowed(nets: &[Net], ip: IpAddr) -> bool {
    let (bits, v4) = as_bits(ip);
    nets.iter().any(|n| n.v4 == v4 && bits & n.mask == n.addr)
}

fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn emit(v: serde_json::Value) {
    let mut out = std::io::stdout().lock();
    if writeln!(out, "{v}").and_then(|_| out.flush()).is_err() {
        std::process::exit(0);
    }
}

fn offer(tx: &SyncSender<(i64, IpAddr, Vec<u8>)>, c: &Counters, ip: IpAddr, data: Vec<u8>) {
    c.received.fetch_add(1, Ordering::Relaxed);
    if let Err(TrySendError::Full(_)) = tx.try_send((now(), ip, data)) {
        c.dropped.fetch_add(1, Ordering::Relaxed);
    }
}

fn tcp_client(
    stream: TcpStream,
    ip: IpAddr,
    tx: SyncSender<(i64, IpAddr, Vec<u8>)>,
    c: Arc<Counters>,
) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(600)));
    let mut r = BufReader::new(stream);
    loop {
        let mut line = Vec::new();
        match (&mut r)
            .take(parse::MAX_MSG as u64)
            .read_until(b'\n', &mut line)
        {
            Ok(0) | Err(_) => return,
            Ok(_) => offer(&tx, &c, ip, line),
        }
    }
}

fn writer(
    rx: Receiver<(i64, IpAddr, Vec<u8>)>,
    mut store: store::Store,
    c: Arc<Counters>,
    dir: std::path::PathBuf,
    keep: i64,
    max: u64,
) {
    let mut window: HashMap<IpAddr, u32> = HashMap::new();
    let (mut second, mut last_stats, mut last_prune) = (0, Instant::now(), None::<Instant>);
    let mut full = false;
    let mut batch = Vec::new();
    loop {
        let deadline = Instant::now() + Duration::from_secs(1);
        while batch.len() < 5000 {
            let Ok((ts, ip, data)) =
                rx.recv_timeout(deadline.saturating_duration_since(Instant::now()))
            else {
                break;
            };
            if ts != second {
                second = ts;
                window.clear();
            }
            if window.len() >= MAX_SOURCES && !window.contains_key(&ip) {
                c.dropped.fetch_add(1, Ordering::Relaxed);
                continue;
            }
            let n = window.entry(ip).or_insert(0);
            *n += 1;
            if *n > PER_SOURCE_PER_SEC || full {
                c.dropped.fetch_add(1, Ordering::Relaxed);
                continue;
            }
            if let Some(entry) = parse::parse(&data) {
                batch.push(store::Row {
                    ts,
                    src: ip.to_canonical().to_string(),
                    entry,
                });
            }
        }
        if !batch.is_empty() {
            match store.write(&batch) {
                Ok(()) => {
                    c.stored.fetch_add(batch.len() as u64, Ordering::Relaxed);
                }
                Err(e) => {
                    c.dropped.fetch_add(batch.len() as u64, Ordering::Relaxed);
                    emit(
                        serde_json::json!({"type": "warn", "msg": format!("gagal menyimpan: {e}")}),
                    );
                }
            }
            batch.clear();
        }
        if last_prune.is_none_or(|t| t.elapsed() >= Duration::from_secs(60)) {
            last_prune = Some(Instant::now());
            store::prune(&dir, now(), keep, max);
            // Hari ini sendiri melebihi batas: berhenti menyimpan agar disk tidak penuh.
            full = store::days(&dir).iter().map(|d| d.1).sum::<u64>() > max;
        }
        if last_stats.elapsed() >= Duration::from_secs(5) {
            last_stats = Instant::now();
            emit(serde_json::json!({"type": "stats", "full": full,
                "received": c.received.load(Ordering::Relaxed), "stored": c.stored.load(Ordering::Relaxed),
                "dropped": c.dropped.load(Ordering::Relaxed), "rejected": c.rejected.load(Ordering::Relaxed)}));
        }
    }
}

fn fail(msg: String) -> ! {
    emit(serde_json::json!({"type": "error", "msg": msg}));
    std::process::exit(3);
}

fn var<T: std::str::FromStr>(name: &str, default: T) -> T {
    std::env::var(name)
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(default)
}

fn main() {
    let Ok(dir) = std::env::var("LOGD_DIR") else {
        fail("LOGD_DIR belum diisi".into())
    };
    let port: u16 = var("LOGD_PORT", 5514);
    let keep: i64 = var("LOGD_KEEP_DAYS", 30).clamp(1, 3650);
    let max: u64 = var("LOGD_MAX_MB", 5120u64).max(1) * 1024 * 1024;
    let mut csv = std::env::var("LOGD_ALLOW").unwrap_or_default();
    if csv.trim().is_empty() {
        csv = DEFAULT_ALLOW.into();
    }
    let nets = Arc::new(parse_nets(&csv));
    let dir = std::path::PathBuf::from(dir);
    let store = store::Store::new(dir.clone()).unwrap_or_else(|e| fail(format!("folder log: {e}")));
    let udp =
        UdpSocket::bind(("0.0.0.0", port)).unwrap_or_else(|e| fail(format!("UDP {port}: {e}")));
    let tcp =
        TcpListener::bind(("0.0.0.0", port)).unwrap_or_else(|e| fail(format!("TCP {port}: {e}")));
    let (tx, rx) = sync_channel(QUEUE);
    let c = Arc::new(Counters::default());
    emit(serde_json::json!({"type": "hello", "port": port}));

    std::thread::spawn(|| {
        let mut sink = Vec::new();
        let _ = std::io::stdin().read_to_end(&mut sink);
        std::process::exit(0);
    });
    {
        let c = c.clone();
        std::thread::spawn(move || writer(rx, store, c, dir, keep, max));
    }
    {
        let (tx, c, nets) = (tx.clone(), c.clone(), nets.clone());
        let open = Arc::new(AtomicUsize::new(0));
        std::thread::spawn(move || {
            for stream in tcp.incoming().flatten() {
                let Ok(peer) = stream.peer_addr() else {
                    continue;
                };
                if !allowed(&nets, peer.ip()) || open.load(Ordering::Relaxed) >= MAX_TCP {
                    c.rejected.fetch_add(1, Ordering::Relaxed);
                    continue;
                }
                let (tx, c, open) = (tx.clone(), c.clone(), open.clone());
                open.fetch_add(1, Ordering::Relaxed);
                std::thread::spawn(move || {
                    tcp_client(stream, peer.ip(), tx, c);
                    open.fetch_sub(1, Ordering::Relaxed);
                });
            }
        });
    }
    let mut buf = [0u8; 8192];
    loop {
        match udp.recv_from(&mut buf) {
            Ok((n, peer)) if allowed(&nets, peer.ip()) => {
                offer(&tx, &c, peer.ip(), buf[..n].to_vec())
            }
            Ok(_) => {
                c.rejected.fetch_add(1, Ordering::Relaxed);
            }
            Err(_) => std::thread::sleep(Duration::from_millis(100)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allow_list() {
        let nets = parse_nets(DEFAULT_ALLOW);
        assert!(allowed(&nets, "192.168.1.1".parse().unwrap()));
        assert!(allowed(&nets, "::ffff:10.1.2.3".parse().unwrap()));
        assert!(!allowed(&nets, "8.8.8.8".parse().unwrap()));
        assert!(allowed(
            &parse_nets("203.0.113.5"),
            "203.0.113.5".parse().unwrap()
        ));
    }
}
