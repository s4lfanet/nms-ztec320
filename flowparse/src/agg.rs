//! Agregasi flow di memori: padanan `flow_collector.Aggregator.add`, tetapi kunci memakai IP tujuan
//! (remote), bukan nama layanan — pengenalan layanan (DNS cache, aturan domain) tetap di Python
//! (`flow_names`) dan diterapkan saat batch digabung. Lihat `docs/RUST_MIGRATION.md`.

use crate::Flow;
use std::collections::HashMap;
use std::net::IpAddr;

/// Batas jumlah kunci (sama dengan `flow_collector.MAX_KEYS`); lewat batas → remote "" (= "Lainnya").
pub const MAX_KEYS: usize = 200_000;
const LOCAL_CACHE_MAX: usize = 100_000;

#[derive(Debug, Clone, PartialEq)]
pub struct Net {
    addr: u128,
    mask: u128,
    v6: bool,
}

fn v4_bits(a: std::net::Ipv4Addr) -> u128 {
    u32::from(a) as u128
}

/// "10.0.0.0/8,fc00::/7" → daftar jaringan; entri tak valid dilewati. Tanpa "/n" = host penuh.
pub fn parse_nets(csv: &str) -> Vec<Net> {
    let mut out = Vec::new();
    for part in csv.replace([';', '\n'], ",").split(',') {
        let part = part.trim();
        if part.is_empty() {
            continue;
        }
        let (ip, plen) = match part.split_once('/') {
            Some((i, p)) => (i.trim(), p.trim().parse::<u32>().ok()),
            None => (part, None),
        };
        let Ok(ip) = ip.parse::<IpAddr>() else {
            continue;
        };
        let (bits, width, v6) = match ip {
            IpAddr::V4(a) => (v4_bits(a), 32u32, false),
            IpAddr::V6(a) => (u128::from(a), 128u32, true),
        };
        let plen = plen.unwrap_or(width);
        if plen > width {
            continue;
        }
        let host_bits = width - plen;
        let width_mask: u128 = if width == 128 {
            u128::MAX
        } else {
            (1u128 << width) - 1
        };
        let mask = if plen == 0 {
            0
        } else {
            (width_mask << host_bits) & width_mask
        };
        out.push(Net {
            addr: bits & mask,
            mask,
            v6,
        });
    }
    out
}

pub fn is_local_ip(ip: &IpAddr, nets: &[Net]) -> bool {
    let (bits, v6) = match ip {
        IpAddr::V4(a) => (v4_bits(*a), false),
        IpAddr::V6(a) => (u128::from(*a), true),
    };
    nets.iter().any(|n| n.v6 == v6 && (bits & n.mask) == n.addr)
}

/// Satu baris hasil: (jendela waktu epoch detik, exporter, if_index|klien, remote, down, up)
pub type SvcRow = (i64, String, u64, String, u64, u64);
pub type CliRow = (i64, String, String, String, u64, u64);

#[derive(Default)]
pub struct Drained {
    pub svc: Vec<SvcRow>,
    pub cli: Vec<CliRow>,
    /// exporter → (versi, paket, flow yang dipakai)
    pub exp: HashMap<String, (u16, u64, u64)>,
}

#[derive(Default)]
pub struct Agg {
    nets: Vec<Net>,
    local: HashMap<String, bool>,
    svc: HashMap<(i64, String, u64, String), [u64; 2]>,
    cli: HashMap<(i64, String, String, String), [u64; 2]>,
    exp: HashMap<String, (u16, u64, u64)>,
}

fn sat(v: u128) -> u64 {
    u64::try_from(v).unwrap_or(u64::MAX)
}

impl Agg {
    pub fn new(nets: Vec<Net>) -> Self {
        Agg {
            nets,
            ..Default::default()
        }
    }

    fn is_local(&mut self, s: &str) -> bool {
        if let Some(&v) = self.local.get(s) {
            return v;
        }
        let v = s
            .parse::<IpAddr>()
            .map(|ip| is_local_ip(&ip, &self.nets))
            .unwrap_or(false);
        if self.local.len() > LOCAL_CACHE_MAX {
            self.local.clear();
        }
        self.local.insert(s.to_string(), v);
        v
    }

    /// Catat satu paket; `now` = epoch detik (UTC). Mengembalikan jumlah flow yang dipakai.
    pub fn add(&mut self, exporter: &str, ver: u16, flows: &[Flow], now: i64) -> u64 {
        let bucket = now - now.rem_euclid(300);
        let hour = now - now.rem_euclid(3600);
        let mut n = 0u64;
        for f in flows {
            let b = f.bytes.unwrap_or(0);
            if b == 0 {
                continue;
            }
            let (Some(src), Some(dst)) = (f.src.as_deref(), f.dst.as_deref()) else {
                continue;
            };
            let (s_loc, d_loc) = (self.is_local(src), self.is_local(dst));
            if s_loc == d_loc {
                continue; // lokal↔lokal atau transit
            }
            let b = sat(b);
            let (client, remote, ifx, down) = if d_loc {
                (dst, src, sat(f.in_if.unwrap_or(0)), true)
            } else {
                (src, dst, sat(f.out_if.unwrap_or(0)), false)
            };
            let mut k1 = (bucket, exporter.to_string(), ifx, remote.to_string());
            let mut k2 = (
                hour,
                exporter.to_string(),
                client.to_string(),
                remote.to_string(),
            );
            if (!self.svc.contains_key(&k1) || !self.cli.contains_key(&k2))
                && self.svc.len() + self.cli.len() > MAX_KEYS
            {
                k1.3 = String::new();
                k2.3 = String::new();
            }
            let i = if down { 0 } else { 1 };
            let v = self.svc.entry(k1).or_insert([0, 0]);
            v[i] = v[i].saturating_add(b);
            let v = self.cli.entry(k2).or_insert([0, 0]);
            v[i] = v[i].saturating_add(b);
            n += 1;
        }
        let e = self.exp.entry(exporter.to_string()).or_insert((ver, 0, 0));
        e.0 = if ver != 0 { ver } else { e.0 };
        e.1 += 1;
        e.2 += n;
        n
    }

    pub fn drain(&mut self) -> Drained {
        Drained {
            svc: self
                .svc
                .drain()
                .map(|((t, e, i, r), v)| (t, e, i, r, v[0], v[1]))
                .collect(),
            cli: self
                .cli
                .drain()
                .map(|((t, e, c, r), v)| (t, e, c, r, v[0], v[1]))
                .collect(),
            exp: std::mem::take(&mut self.exp),
        }
    }

    pub fn set_nets(&mut self, nets: Vec<Net>) {
        self.nets = nets;
        self.local.clear();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn flow(src: &str, dst: &str, bytes: u128, in_if: u128, out_if: u128) -> Flow {
        Flow {
            src: Some(src.into()),
            dst: Some(dst.into()),
            bytes: Some(bytes),
            in_if: Some(in_if),
            out_if: Some(out_if),
            ..Default::default()
        }
    }

    #[test]
    fn nets_dan_klasifikasi() {
        let n = parse_nets("10.0.0.0/8; 192.168.1.5 ,fc00::/7,bukan-ip, 10.0.0.0/99");
        assert_eq!(n.len(), 3);
        assert!(is_local_ip(&"10.200.1.1".parse().unwrap(), &n));
        assert!(is_local_ip(&"192.168.1.5".parse().unwrap(), &n));
        assert!(!is_local_ip(&"192.168.1.6".parse().unwrap(), &n));
        assert!(is_local_ip(&"fd00::1".parse().unwrap(), &n));
        assert!(!is_local_ip(&"2001:db8::1".parse().unwrap(), &n));
        assert!(is_local_ip(
            &"1.2.3.4".parse().unwrap(),
            &parse_nets("0.0.0.0/0")
        ));
    }

    #[test]
    fn arah_dan_kunci() {
        let mut a = Agg::new(parse_nets("10.0.0.0/8"));
        let now = 1_700_000_123;
        let fl = vec![
            flow("8.8.8.8", "10.0.0.5", 100, 7, 9), // download → if_index = in_if
            flow("10.0.0.5", "8.8.8.8", 40, 7, 9),  // upload → if_index = out_if
            flow("10.0.0.1", "10.0.0.2", 500, 1, 1), // lokal↔lokal: dibuang
            flow("1.1.1.1", "8.8.8.8", 500, 1, 1),  // transit: dibuang
            flow("8.8.8.8", "10.0.0.5", 0, 1, 1),   // 0 byte: dibuang
        ];
        assert_eq!(a.add("r1", 5, &fl, now), 2);
        let d = a.drain();
        let bucket = now - now % 300;
        assert!(
            d.svc
                .contains(&(bucket, "r1".into(), 7, "8.8.8.8".into(), 100, 0))
        );
        assert!(
            d.svc
                .contains(&(bucket, "r1".into(), 9, "8.8.8.8".into(), 0, 40))
        );
        assert!(d.cli.contains(&(
            now - now % 3600,
            "r1".into(),
            "10.0.0.5".into(),
            "8.8.8.8".into(),
            100,
            40
        )));
        assert_eq!(d.exp["r1"], (5, 1, 2));
        assert!(a.drain().svc.is_empty());
    }
}
