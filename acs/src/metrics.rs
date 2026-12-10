//! Metrik minimal format teks Prometheus, tanpa dependensi tambahan.
//! Label dibatasi (rute terdaftar + kelas status) agar kardinalitas tetap kecil.

use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

const ROUTES: [&str; 4] = ["healthz", "readyz", "metrics", "api"];
const CLASSES: [&str; 5] = ["2xx", "3xx", "4xx", "5xx", "other"];

pub struct Metrics {
    started: Instant,
    requests: [[AtomicU64; CLASSES.len()]; ROUTES.len()],
    db_ready_failures: AtomicU64,
}

impl Default for Metrics {
    fn default() -> Self {
        Self {
            started: Instant::now(),
            requests: Default::default(),
            db_ready_failures: AtomicU64::new(0),
        }
    }
}

impl Metrics {
    pub fn record(&self, route: &str, status: u16) {
        let Some(r) = ROUTES.iter().position(|x| *x == route) else {
            return;
        };
        let c = match status {
            200..=299 => 0,
            300..=399 => 1,
            400..=499 => 2,
            500..=599 => 3,
            _ => 4,
        };
        self.requests[r][c].fetch_add(1, Ordering::Relaxed);
    }

    pub fn db_ready_failed(&self) {
        self.db_ready_failures.fetch_add(1, Ordering::Relaxed);
    }

    pub fn render(&self) -> String {
        let mut out = String::with_capacity(1024);
        out.push_str("# HELP acs_build_info Versi layanan ACS.\n# TYPE acs_build_info gauge\n");
        out.push_str(&format!(
            "acs_build_info{{version=\"{}\"}} 1\n",
            env!("CARGO_PKG_VERSION")
        ));
        out.push_str(
            "# HELP acs_uptime_seconds Lama layanan berjalan.\n# TYPE acs_uptime_seconds gauge\n",
        );
        out.push_str(&format!(
            "acs_uptime_seconds {}\n",
            self.started.elapsed().as_secs()
        ));
        out.push_str("# HELP acs_http_requests_total Permintaan HTTP per rute dan kelas status.\n# TYPE acs_http_requests_total counter\n");
        for (ri, route) in ROUTES.iter().enumerate() {
            for (ci, class) in CLASSES.iter().enumerate() {
                let n = self.requests[ri][ci].load(Ordering::Relaxed);
                if n > 0 {
                    out.push_str(&format!(
                        "acs_http_requests_total{{route=\"{route}\",status=\"{class}\"}} {n}\n"
                    ));
                }
            }
        }
        out.push_str("# HELP acs_db_ready_failures_total Pemeriksaan kesiapan database yang gagal.\n# TYPE acs_db_ready_failures_total counter\n");
        out.push_str(&format!(
            "acs_db_ready_failures_total {}\n",
            self.db_ready_failures.load(Ordering::Relaxed)
        ));
        out
    }

    pub fn uptime_secs(&self) -> u64 {
        self.started.elapsed().as_secs()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_by_class_and_ignores_unknown_routes() {
        let m = Metrics::default();
        m.record("healthz", 200);
        m.record("healthz", 204);
        m.record("api", 401);
        m.record("/random/path", 200);
        let t = m.render();
        assert!(t.contains("acs_http_requests_total{route=\"healthz\",status=\"2xx\"} 2"));
        assert!(t.contains("acs_http_requests_total{route=\"api\",status=\"4xx\"} 1"));
        assert!(!t.contains("random"));
        assert!(t.contains("acs_build_info{version="));
    }
}
