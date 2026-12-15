//! salfanet-flowd — kolektor NetFlow v5/v9/IPFIX untuk NMS (proses anak, lihat `backend/flow_rust.py`).
//!
//! Konfigurasi lewat environment: FLOWD_PORT (wajib), FLOWD_NETS (CIDR lokal, koma), FLOWD_FLUSH_SECS (1-60, bawaan 10).
//! Keluaran: satu objek JSON per baris di stdout —
//!   {"type":"hello","port":2055,"version":"0.1.0"}
//!   {"type":"batch","svc":[[bucket,exporter,ifx,remote,down,up]],"cli":[[hour,exporter,client,remote,down,up]],
//!    "exp":{"<ip>":[versi,paket,flow]}}      (tiap FLOWD_FLUSH_SECS; selalu dikirim sebagai detak jantung)
//!   {"type":"error","msg":"..."}              (lalu keluar dengan kode 3)
//! Keluar sendiri bila stdin ditutup (NMS mati) atau stdout rusak. Hanya MENERIMA data.
use flowparse::agg::{Agg, parse_nets};
use flowparse::{Templates, parse_packet};
use socket2::{Domain, Socket, Type};
use std::io::{Read, Write};
use std::net::{SocketAddr, UdpSocket};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

fn fail(msg: &str) -> ! {
    println!("{}", serde_json::json!({"type": "error", "msg": msg}));
    std::process::exit(3);
}

fn main() {
    let port: u16 = std::env::var("FLOWD_PORT")
        .ok()
        .and_then(|v| v.parse().ok())
        .filter(|p| *p >= 1024)
        .unwrap_or_else(|| fail("FLOWD_PORT tidak valid"));
    let nets = parse_nets(&std::env::var("FLOWD_NETS").unwrap_or_default());
    if nets.is_empty() {
        fail("FLOWD_NETS kosong/tidak valid");
    }
    let flush = Duration::from_secs(
        std::env::var("FLOWD_FLUSH_SECS")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(10)
            .clamp(1, 60),
    );

    let sock = Socket::new(Domain::IPV4, Type::DGRAM, None)
        .unwrap_or_else(|e| fail(&format!("socket: {e}")));
    let _ = sock.set_recv_buffer_size(4 * 1024 * 1024);
    let addr: SocketAddr = ([0, 0, 0, 0], port).into();
    sock.bind(&addr.into())
        .unwrap_or_else(|e| fail(&format!("tidak bisa bind udp/{port}: {e}")));
    let sock: UdpSocket = sock.into();
    let _ = sock.set_read_timeout(Some(Duration::from_secs(1)));

    // NMS mati/menghentikan → stdin tertutup → kirim batch terakhir lalu berhenti (tidak meninggalkan
    // proses yatim yang memegang port).
    let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let stop2 = stop.clone();
    std::thread::spawn(move || {
        let mut b = [0u8; 256];
        let mut i = std::io::stdin();
        while matches!(i.read(&mut b), Ok(n) if n > 0) {}
        stop2.store(true, std::sync::atomic::Ordering::SeqCst);
    });

    let out = std::io::stdout();
    let emit = |v: serde_json::Value| {
        let mut o = out.lock();
        if writeln!(o, "{v}").and_then(|_| o.flush()).is_err() {
            std::process::exit(0);
        }
    };
    emit(serde_json::json!({"type": "hello", "port": port, "version": env!("CARGO_PKG_VERSION")}));

    let mut agg = Agg::new(nets);
    let mut templates = Templates::new();
    let mut buf = vec![0u8; 65535];
    let mut last = Instant::now();
    loop {
        if let Ok((n, from)) = sock.recv_from(&mut buf) {
            let exp = from.ip().to_string();
            let (ver, flows) = parse_packet(&buf[..n], &mut templates, &exp);
            if ver != 0 {
                let now = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .map(|d| d.as_secs() as i64)
                    .unwrap_or(0);
                agg.add(&exp, ver, &flows, now);
            }
        }
        let stopping = stop.load(std::sync::atomic::Ordering::SeqCst);
        if stopping || last.elapsed() >= flush {
            last = Instant::now();
            let d = agg.drain();
            emit(serde_json::json!({"type": "batch", "svc": d.svc, "cli": d.cli, "exp": d.exp}));
        }
        if stopping {
            return;
        }
    }
}
