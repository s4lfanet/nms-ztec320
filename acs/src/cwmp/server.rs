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
}

impl CwmpState {
    pub fn new(cfg: CwmpConfig, work: Arc<dyn WorkSource>, sink: Arc<dyn EventSink>) -> Arc<Self> {
        let store = SessionStore::new(cfg.max_sessions, cfg.session_timeout);
        Arc::new(Self {
            cfg,
            store,
            work,
            sink,
            metrics: CwmpMetrics::default(),
        })
    }

    /// Menutup sesi idle. Dipanggil berkala oleh `spawn_sweeper`.
    pub async fn sweep(&self) {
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
    if let Some(creds) = &st.cfg.credentials
        && !auth_ok(&headers, creds)
    {
        st.metrics.auth_failures.fetch_add(1, Ordering::Relaxed);
        let mut r = StatusCode::UNAUTHORIZED.into_response();
        r.headers_mut().insert(
            header::WWW_AUTHENTICATE,
            HeaderValue::from_static("Basic realm=\"salfanet-acs\""),
        );
        return r;
    }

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
