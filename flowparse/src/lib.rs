//! Pengurai paket NetFlow v5/v9 + IPFIX. Padanan setia `backend/flow_collector.parse_packet`
//! (aturan, urutan pemeriksaan, dan bidang yang diambil sama; lihat `docs/RUST_MIGRATION.md`).
//! Hanya mengurai bytes → flow; tanpa jaringan, tanpa I/O, tidak pernah panic pada input aneh.

pub mod agg;

use serde::Serialize;
use std::collections::HashMap;
use std::net::{Ipv4Addr, Ipv6Addr};

const F_BYTES: i32 = 1;
const F_PKTS: i32 = 2;
const F_PROTO: i32 = 4;
const F_SRC4: i32 = 8;
const F_IN_IF: i32 = 10;
const F_DST4: i32 = 12;
const F_OUT_IF: i32 = 14;
const F_SRC6: i32 = 27;
const F_DST6: i32 = 28;

#[derive(Debug, Default, Clone, PartialEq, Serialize)]
pub struct Flow {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub src: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub dst: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bytes: Option<u128>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pkts: Option<u128>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub in_if: Option<u128>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub out_if: Option<u128>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub sport: Option<u16>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub dport: Option<u16>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub proto: Option<u128>,
}

/// (exporter, observation domain, template id) → [(tipe, panjang)]
pub type Templates = HashMap<(String, u32, u16), Vec<(i32, u16)>>;

fn be16(d: &[u8], o: usize) -> u16 {
    u16::from_be_bytes([d[o], d[o + 1]])
}
fn be32(d: &[u8], o: usize) -> u32 {
    u32::from_be_bytes([d[o], d[o + 1], d[o + 2], d[o + 3]])
}

/// Bilangan big-endian dari irisan berapa pun panjangnya (>16 byte: hanya 128 bit terendah).
fn be_num(raw: &[u8]) -> u128 {
    let start = raw.len().saturating_sub(16);
    raw[start..]
        .iter()
        .fold(0u128, |a, &b| (a << 8) | b as u128)
}

fn ip4(b: &[u8]) -> String {
    Ipv4Addr::new(b[0], b[1], b[2], b[3]).to_string()
}
fn ip6(b: &[u8]) -> String {
    let mut a = [0u8; 16];
    a.copy_from_slice(&b[..16]);
    Ipv6Addr::from(a).to_string()
}

fn parse_v5(d: &[u8]) -> Vec<Flow> {
    if d.len() < 24 {
        return vec![];
    }
    let count = be16(d, 2) as usize;
    let mut out = Vec::new();
    for i in 0..count {
        let o = 24 + i * 48;
        if o + 48 > d.len() {
            break;
        }
        out.push(Flow {
            src: Some(ip4(&d[o..o + 4])),
            dst: Some(ip4(&d[o + 4..o + 8])),
            in_if: Some(be16(d, o + 12) as u128),
            out_if: Some(be16(d, o + 14) as u128),
            pkts: Some(be32(d, o + 16) as u128),
            bytes: Some(be32(d, o + 20) as u128),
            sport: Some(be16(d, o + 32)),
            dport: Some(be16(d, o + 34)),
            proto: Some(d[o + 38] as u128),
        });
    }
    out
}

fn decode_records(buf: &[u8], fields: &[(i32, u16)]) -> Vec<Flow> {
    let rec_len: usize = fields.iter().map(|&(_, l)| l as usize).sum();
    if rec_len == 0 {
        return vec![];
    }
    let mut out = Vec::new();
    let mut o = 0usize;
    while o + rec_len <= buf.len() {
        let mut f = Flow::default();
        let mut p = o;
        for &(t, l) in fields {
            let l = l as usize;
            let raw = &buf[p..p + l];
            p += l;
            match t {
                F_BYTES => f.bytes = Some(be_num(raw)),
                F_PKTS => f.pkts = Some(be_num(raw)),
                F_SRC4 if l == 4 => f.src = Some(ip4(raw)),
                F_DST4 if l == 4 => f.dst = Some(ip4(raw)),
                F_SRC6 if l == 16 => f.src = Some(ip6(raw)),
                F_DST6 if l == 16 => f.dst = Some(ip6(raw)),
                F_IN_IF => f.in_if = Some(be_num(raw)),
                F_OUT_IF => f.out_if = Some(be_num(raw)),
                F_PROTO => f.proto = Some(be_num(raw)),
                _ => {}
            }
        }
        if f.src.is_some() && f.dst.is_some() {
            out.push(f);
        }
        o += rec_len;
    }
    out
}

fn parse_templated(d: &[u8], templates: &mut Templates, exporter: &str, ipfix: bool) -> Vec<Flow> {
    let (domain, mut pos, tmpl_id) = if ipfix {
        if d.len() < 16 {
            return vec![];
        }
        (be32(d, 12), 16usize, 2u16)
    } else {
        if d.len() < 20 {
            return vec![];
        }
        (be32(d, 16), 20usize, 0u16)
    };
    let mut flows = Vec::new();
    while pos + 4 <= d.len() {
        let set_id = be16(d, pos);
        let length = be16(d, pos + 2) as usize;
        if length < 4 || pos + length > d.len() {
            break;
        }
        let body = &d[pos + 4..pos + length];
        if set_id == tmpl_id {
            let mut o = 0usize;
            while o + 4 <= body.len() {
                let tid = be16(body, o);
                let nfields = be16(body, o + 2);
                o += 4;
                let mut fields: Vec<(i32, u16)> = Vec::new();
                let mut ok = true;
                for _ in 0..nfields {
                    if o + 4 > body.len() {
                        ok = false;
                        break;
                    }
                    let mut ftype = be16(body, o) as i32;
                    let flen = be16(body, o + 2);
                    o += 4;
                    if ipfix && (ftype & 0x8000) != 0 {
                        o += 4; // PEN menyusul
                        ftype = -1;
                    }
                    if flen == 0xFFFF {
                        ok = false; // panjang variabel: tidak didukung
                    }
                    fields.push((ftype, flen));
                }
                let key = (exporter.to_string(), domain, tid);
                if ok && tid >= 256 {
                    templates.insert(key, fields);
                } else if tid >= 256 {
                    templates.remove(&key);
                }
            }
        } else if set_id >= 256 {
            let key = (exporter.to_string(), domain, set_id);
            if let Some(fields) = templates.get(&key)
                && !fields.is_empty()
            {
                flows.extend(decode_records(body, fields));
            }
        }
        pos += length;
    }
    flows
}

/// → (versi, flow). Paket tak dikenal/rusak → (0, []). Sama dengan `flow_collector.parse_packet`.
pub fn parse_packet(data: &[u8], templates: &mut Templates, exporter: &str) -> (u16, Vec<Flow>) {
    if data.len() < 4 {
        return (0, vec![]);
    }
    match be16(data, 0) {
        5 => (5, parse_v5(data)),
        9 => (9, parse_templated(data, templates, exporter, false)),
        10 => (10, parse_templated(data, templates, exporter, true)),
        _ => (0, vec![]),
    }
}
