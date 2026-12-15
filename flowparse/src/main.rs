//! CLI uji banding & benchmark. Tidak dipakai NMS saat berjalan.
//!   salfanet-flowparse            → baca JSON per baris {"exp":"ip","hex":"..."} dari stdin,
//!                                   tulis {"ver":n,"flows":[...]} per baris (templat tersimpan antar baris)
//!   salfanet-flowparse --bench N HEX → urai paket HEX sebanyak N kali, cetak flow/detik
use flowparse::{Templates, parse_packet};
use serde::Deserialize;
use std::io::{self, BufRead, Write};

#[derive(Deserialize)]
struct In {
    exp: String,
    hex: String,
}

fn unhex(s: &str) -> Option<Vec<u8>> {
    if !s.len().is_multiple_of(2) {
        return None;
    }
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).ok())
        .collect()
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.get(1).map(String::as_str) == Some("--bench") {
        let n: u64 = args
            .get(2)
            .and_then(|s| s.parse().ok())
            .unwrap_or(1_000_000);
        let data = unhex(args.get(3).map(String::as_str).unwrap_or("")).unwrap_or_default();
        let mut t = Templates::new();
        let start = std::time::Instant::now();
        let mut flows = 0u64;
        for _ in 0..n {
            flows += parse_packet(std::hint::black_box(&data), &mut t, "1.1.1.1")
                .1
                .len() as u64;
        }
        let s = start.elapsed().as_secs_f64();
        println!(
            "{{\"packets\":{n},\"flows\":{flows},\"pps\":{:.0},\"fps\":{:.0}}}",
            n as f64 / s,
            flows as f64 / s
        );
        return;
    }
    let mut templates = Templates::new();
    let stdout = io::stdout();
    let mut out = stdout.lock();
    for line in io::stdin().lock().lines() {
        let Ok(line) = line else { break };
        let (ver, flows) = match serde_json::from_str::<In>(&line)
            .ok()
            .and_then(|i| unhex(&i.hex).map(|d| (i.exp, d)))
        {
            Some((exp, d)) => parse_packet(&d, &mut templates, &exp),
            None => (0, vec![]),
        };
        let line = serde_json::to_string(&serde_json::json!({"ver": ver, "flows": flows}))
            .unwrap_or_else(|_| "{\"ver\":0,\"flows\":[]}".to_string());
        let _ = writeln!(out, "{line}");
    }
}
