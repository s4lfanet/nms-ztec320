//! Endpoint HTTP CWMP untuk CPE.

use std::net::{IpAddr, SocketAddr};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use axum::Router;
use axum::body::Bytes;
use axum::extract::{ConnectInfo, State};
use axum::http::{HeaderMap, HeaderValue, StatusCode, header};
use axum::response::{IntoResponse, Response};
use axum::routing::post;
use base64::Engine;
use rand::Rng;
use tower::limit::ConcurrencyLimitLayer;
use tower_http::limit::RequestBodyLimitLayer;
use tower_http::timeout::TimeoutLayer;

use super::enrolment::{Enrolment, PendingList};
use super::limit::{LimitConfig, PeerLimiter, Verdict};
use super::model::{CpeEnvelope, CpeMessage};
use super::parse::parse_envelope;
use super::session::{EventSink, Reply, Session, WorkSource};
use super::store::SessionStore;

pub const COOKIE: &str = "acs_session";

#[derive(Clone)]
pub struct CwmpConfig {
    pub bind: SocketAddr,
    /// Basic auth CPE → ACS. `None` = tanpa autentikasi (hanya untuk jaringan manajemen tertutup).
    pub credentials: Option<(String, String)>,
    pub session_timeout: Duration,
    pub max_sessions: usize,
    pub max_rpcs_per_session: u32,
    pub max_body_bytes: usize,
    pub max_concurrent: usize,
    pub request_timeout: Duration,
    /// Batas per IP (Inform/menit, blokir brute force). `LimitConfig::off()` = mati.
    pub limits: LimitConfig,
    pub enrolment: Enrolment,
}

impl std::fmt::Debug for CwmpConfig {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("CwmpConfig")
            .field("bind", &self.bind)
            .field(
                "auth",
                &self.credentials.as_ref().map(|(u, _)| format!("{u}:***")),
            )
            .field("session_timeout", &self.session_timeout)
            .field("max_sessions", &self.max_sessions)
            .field("max_rpcs_per_session", &self.max_rpcs_per_session)
            .field("limits", &self.limits)
            .field("enrolment", &self.enrolment)
            .finish()
    }
}

#[derive(Default)]
pub struct CwmpMetrics {
    pub informs: AtomicU64,
    pub sessions_started: AtomicU64,
    pub sessions_expired: AtomicU64,
    pub rpcs_sent: AtomicU64,
    pub parse_errors: AtomicU64,
    pub auth_failures: AtomicU64,
    pub rejected_full: AtomicU64,
    pub orphan_requests: AtomicU64,
    pub rate_limited: AtomicU64,
    pub auth_blocked: AtomicU64,
    pub limiter_full: AtomicU64,
    pub enrolment_rejected: AtomicU64,
}

impl CwmpMetrics {
    pub fn render(&self, active: usize) -> String {
        let rows = [
            (
                "acs_cwmp_informs_total",
                "counter",
                "Inform diterima.",
                self.informs.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_sessions_started_total",
                "counter",
                "Sesi CWMP dibuka.",
                self.sessions_started.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_sessions_expired_total",
                "counter",
                "Sesi ditutup karena idle.",
                self.sessions_expired.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_rpcs_sent_total",
                "counter",
                "Permintaan ACS yang dikirim ke CPE.",
                self.rpcs_sent.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_parse_errors_total",
                "counter",
                "Pesan CPE yang gagal di-parse.",
                self.parse_errors.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_auth_failures_total",
                "counter",
                "Autentikasi CPE gagal.",
                self.auth_failures.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_rejected_full_total",
                "counter",
                "Inform ditolak karena batas sesi.",
                self.rejected_full.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_orphan_requests_total",
                "counter",
                "POST tanpa sesi yang dikenali.",
                self.orphan_requests.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_rate_limited_total",
                "counter",
                "Inform ditolak karena batas per IP.",
                self.rate_limited.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_auth_blocked_total",
                "counter",
                "Permintaan ditolak karena IP diblokir (gagal autentikasi berulang).",
                self.auth_blocked.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_limiter_full_total",
                "counter",
                "Inform tidak dibatasi karena tabel pembatas penuh.",
                self.limiter_full.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_enrolment_rejected_total",
                "counter",
                "Inform perangkat belum terdaftar ditolak (known_only).",
                self.enrolment_rejected.load(Ordering::Relaxed),
            ),
            (
                "acs_cwmp_sessions_active",
                "gauge",
                "Sesi CWMP aktif.",
                active as u64,
            ),
        ];
        let mut out = String::new();
        for (name, kind, help, v) in rows {
            out.push_str(&format!(
                "# HELP {name} {help}\n# TYPE {name} {kind}\n{name} {v}\n"
            ));
        }
        out
    }
}

pub struct CwmpState {
    pub cfg: CwmpConfig,
    pub store: SessionStore,
    pub work: Arc<dyn WorkSource>,
    pub sink: Arc<dyn EventSink>,
    pub metrics: CwmpMetrics,
    pub limiter: PeerLimiter,
    pub pending: PendingList,
}

impl CwmpState {
    pub fn new(cfg: CwmpConfig, work: Arc<dyn WorkSource>, sink: Arc<dyn EventSink>) -> Arc<Self> {
        let store = SessionStore::new(cfg.max_sessions, cfg.session_timeout);
        let limiter = PeerLimiter::new(cfg.limits.clone());
        Arc::new(Self {
            cfg,
            store,
            work,
            sink,
            metrics: CwmpMetrics::default(),
            limiter,
            pending: PendingList::new(1000),
        })
    }

    /// Menutup sesi idle. Dipanggil berkala oleh `spawn_sweeper`.
    pub async fn sweep(&self) {
        self.limiter.sweep(Instant::now());
        for s in self.store.take_expired(Instant::now()) {
            self.metrics
                .sessions_expired
                .fetch_add(1, Ordering::Relaxed);
            let mut s = s.lock().await;
            tracing::info!(device = %s.device_key, "sesi CWMP timeout");
            s.abandon("sesi timeout").await;
        }
    }
}

pub fn spawn_sweeper(state: Arc<CwmpState>) -> tokio::task::JoinHandle<()> {
    tokio::spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(5));
        loop {
            tick.tick().await;
            state.sweep().await;
        }
    })
}

pub fn router(state: Arc<CwmpState>) -> Router {
    Router::new()
        .route("/", post(handle))
        .route("/{*path}", post(handle))
        .layer(RequestBodyLimitLayer::new(state.cfg.max_body_bytes))
        .layer(TimeoutLayer::with_status_code(
            StatusCode::REQUEST_TIMEOUT,
            state.cfg.request_timeout,
        ))
        .layer(ConcurrencyLimitLayer::new(state.cfg.max_concurrent))
        .with_state(state)
}

fn auth_ok(headers: &HeaderMap, creds: &(String, String)) -> bool {
    let Some(b64) = headers
        .get(header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Basic "))
    else {
        return false;
    };
    let Ok(raw) = base64::engine::general_purpose::STANDARD.decode(b64.trim()) else {
        return false;
    };
    let expected = format!("{}:{}", creds.0, creds.1);
    raw.len() == expected.len()
        && raw
            .iter()
            .zip(expected.as_bytes())
            .fold(0u8, |a, (x, y)| a | (x ^ y))
            == 0
}

fn cookie_value(headers: &HeaderMap) -> Option<String> {
    headers
        .get_all(header::COOKIE)
        .iter()
        .filter_map(|v| v.to_str().ok())
        .flat_map(|v| v.split(';'))
        .find_map(|kv| {
            let (k, v) = kv.trim().split_once('=')?;
            (k == COOKIE && !v.is_empty() && v.len() <= 64).then(|| v.to_string())
        })
}

fn new_cookie() -> String {
    let b: [u8; 16] = rand::rng().random();
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn xml_response(xml: String, cookie: Option<&str>) -> Response {
    let mut r = (StatusCode::OK, xml).into_response();
    r.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("text/xml; charset=\"utf-8\""),
    );
    if let Some(c) = cookie
        && let Ok(v) = HeaderValue::from_str(&format!("{COOKIE}={c}; Path=/; HttpOnly"))
    {
        r.headers_mut().insert(header::SET_COOKIE, v);
    }
    r
}

fn end_response() -> Response {
    StatusCode::NO_CONTENT.into_response()
}

async fn handle(
    State(st): State<Arc<CwmpState>>,
    ConnectInfo(addr): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let peer = addr.ip();
    if let Verdict::Limited(secs) = st.limiter.blocked(peer, Instant::now()) {
        st.metrics.auth_blocked.fetch_add(1, Ordering::Relaxed);
        return too_many(secs);
    }
    if let Some(creds) = &st.cfg.credentials {
        if !auth_ok(&headers, creds) {
            return auth_failed(&st, &headers, peer);
        }
        st.limiter.auth_succeeded(peer);
    }
    handle_authed(st, peer, headers, body).await
}

fn too_many(secs: u64) -> Response {
    let mut r = (StatusCode::TOO_MANY_REQUESTS, "terlalu banyak permintaan").into_response();
    if let Ok(v) = HeaderValue::from_str(&secs.to_string()) {
        r.headers_mut().insert(header::RETRY_AFTER, v);
    }
    r
}

fn auth_failed(st: &Arc<CwmpState>, headers: &HeaderMap, peer: IpAddr) -> Response {
    st.metrics.auth_failures.fetch_add(1, Ordering::Relaxed);
    // CPE pertama kali biasanya mengirim tanpa header Authorization lalu mengulang setelah 401;
    // itu bukan percobaan menebak, jadi hanya kredensial SALAH yang dihitung.
    if headers.contains_key(header::AUTHORIZATION) && st.limiter.auth_failed(peer, Instant::now()) {
        tracing::warn!(%peer, block_secs = st.cfg.limits.auth_block.as_secs(), "IP diblokir sementara: autentikasi CWMP gagal berulang");
    }
    let mut r = StatusCode::UNAUTHORIZED.into_response();
    r.headers_mut().insert(
        header::WWW_AUTHENTICATE,
        HeaderValue::from_static("Basic realm=\"salfanet-acs\""),
    );
    r
}

async fn handle_authed(
    st: Arc<CwmpState>,
    peer: IpAddr,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let Ok(text) = std::str::from_utf8(&body) else {
        st.metrics.parse_errors.fetch_add(1, Ordering::Relaxed);
        return (StatusCode::BAD_REQUEST, "body bukan UTF-8").into_response();
    };
    let env: Option<CpeEnvelope> = if text.trim().is_empty() {
        None
    } else {
        match parse_envelope(text) {
            Ok(e) => Some(e),
            Err(e) => {
                st.metrics.parse_errors.fetch_add(1, Ordering::Relaxed);
                tracing::warn!(%peer, error = %e, "pesan CWMP tidak valid");
                return (StatusCode::BAD_REQUEST, "pesan CWMP tidak valid").into_response();
            }
        }
    };

    if let Some(env) = &env
        && let CpeMessage::Inform(inform) = &env.message
    {
        return start_session(&st, &headers, peer, env, inform).await;
    }

    // Pesan lanjutan: cookie, atau cadangan per IP untuk CPE tanpa dukungan cookie.
    let found = match cookie_value(&headers) {
        Some(c) => st.store.get(&c).map(|s| (c, s)),
        None => st.store.find_by_peer(peer),
    };
    let Some((cookie, session)) = found else {
        st.metrics.orphan_requests.fetch_add(1, Ordering::Relaxed);
        if env.is_none() {
            return end_response();
        }
        tracing::warn!(%peer, "pesan CWMP tanpa sesi (harus diawali Inform)");
        return (
            StatusCode::BAD_REQUEST,
            "sesi tidak ditemukan; kirim Inform",
        )
            .into_response();
    };

    let mut s = session.lock().await;
    let reply = s.handle(env).await;
    if let Reply::Xml(_) = &reply
        && s.awaiting()
    {
        st.metrics.rpcs_sent.fetch_add(1, Ordering::Relaxed);
    }
    let ended = s.ended();
    drop(s);
    if ended {
        st.store.remove(&cookie);
    }
    match reply {
        Reply::Xml(x) => xml_response(x, Some(&cookie)),
        Reply::End => end_response(),
    }
}

async fn start_session(
    st: &Arc<CwmpState>,
    headers: &HeaderMap,
    peer: IpAddr,
    env: &CpeEnvelope,
    inform: &super::model::Inform,
) -> Response {
    st.metrics.informs.fetch_add(1, Ordering::Relaxed);
    match st.limiter.inform(peer, Instant::now()) {
        Some(Verdict::Allow) => {}
        Some(Verdict::Limited(secs)) => {
            st.metrics.rate_limited.fetch_add(1, Ordering::Relaxed);
            tracing::debug!(%peer, device = %inform.device.key(), "Inform dibatasi (per IP)");
            return too_many(secs);
        }
        None => {
            st.metrics.limiter_full.fetch_add(1, Ordering::Relaxed);
        }
    }
    if st.cfg.enrolment == Enrolment::KnownOnly {
        match st.sink.is_known(&inform.device.key()).await {
            Ok(true) => {}
            Ok(false) => {
                st.metrics
                    .enrolment_rejected
                    .fetch_add(1, Ordering::Relaxed);
                st.pending.record(&inform.device, peer);
                tracing::info!(%peer, device = %inform.device.key(), "perangkat belum terdaftar ditolak (known_only); setujui dari NMS");
                return (StatusCode::FORBIDDEN, "perangkat belum disetujui").into_response();
            }
            Err(()) => return StatusCode::SERVICE_UNAVAILABLE.into_response(),
        }
    }
    // Inform baru menggantikan sesi lama dengan cookie yang sama.
    if let Some(old) = cookie_value(headers).and_then(|c| st.store.remove(&c)) {
        old.lock().await.abandon("Inform baru").await;
    }
    if !st.store.has_capacity() {
        st.metrics.rejected_full.fetch_add(1, Ordering::Relaxed);
        tracing::warn!(device = %inform.device.key(), "batas sesi CWMP tercapai; Inform ditolak");
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    }
    let (session, reply) = Session::start(
        env,
        inform,
        Some(peer),
        st.cfg.max_rpcs_per_session,
        st.work.clone(),
        st.sink.clone(),
    )
    .await;
    let cookie = new_cookie();
    match st
        .store
        .insert(cookie.clone(), inform.device.key(), Some(peer), session)
    {
        Ok((_, old)) => {
            if let Some(old) = old {
                old.lock()
                    .await
                    .abandon("Inform baru dari perangkat yang sama")
                    .await;
            }
        }
        Err(_) => {
            st.metrics.rejected_full.fetch_add(1, Ordering::Relaxed);
            return StatusCode::SERVICE_UNAVAILABLE.into_response();
        }
    }
    st.metrics.sessions_started.fetch_add(1, Ordering::Relaxed);
    match reply {
        Reply::Xml(x) => xml_response(x, Some(&cookie)),
        Reply::End => end_response(),
    }
}
