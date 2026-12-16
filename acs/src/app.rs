//! Router HTTP internal: health, readiness, metrik, dan API internal ber-token.
//! Endpoint CWMP untuk modem dilayani router terpisah (`cwmp::server`) di port sendiri.

use std::sync::Arc;

use axum::extract::{Path, Query};
use axum::extract::{Request, State};
use axum::http::{HeaderMap, StatusCode, header};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::json;
use sqlx::AnyPool;
use tower::limit::ConcurrencyLimitLayer;
use tower_http::limit::RequestBodyLimitLayer;
use tower_http::timeout::TimeoutLayer;

use crate::config::Config;
use crate::cwmp::server::CwmpState;
use crate::db;
use crate::metrics::Metrics;
use crate::persist::DbEventSink;
use crate::tasks::{NewTask, TaskError, TaskQueue};

pub struct AppState {
    pub cfg: Config,
    pub pool: AnyPool,
    pub metrics: Metrics,
    /// Ada bila endpoint CWMP diaktifkan (`ACS_CWMP_BIND`).
    pub cwmp: Option<Arc<CwmpState>>,
    /// Penyimpan Inform (ada bila CWMP aktif).
    pub sink: Option<Arc<DbEventSink>>,
    /// Antrean tugas persisten.
    pub tasks: Option<Arc<TaskQueue>>,
    pub connreq: Arc<crate::connreq::ConnReq>,
}

pub type Shared = Arc<AppState>;

pub fn router(state: Shared) -> Router {
    let api = Router::new()
        .route("/status", get(status))
        .route("/tasks", get(list_tasks).post(create_task))
        .route("/tasks/{id}", get(get_task))
        .route("/tasks/{id}/cancel", post(cancel_task))
        .route("/profiles", get(list_profiles))
        .route("/profiles/{key}", get(get_profile))
        .route("/devices/{id}/connection-request", post(connection_request))
        .route("/enrolment", get(list_enrolment))
        .route("/enrolment/approve", post(approve_enrolment))
        .route("/enrolment/dismiss", post(dismiss_enrolment))
        .route_layer(middleware::from_fn_with_state(state.clone(), require_token));

    Router::new()
        .route("/healthz", get(healthz))
        .route("/readyz", get(readyz))
        .route("/metrics", get(metrics))
        .nest("/api/v1", api)
        .layer(middleware::from_fn_with_state(state.clone(), count))
        .layer(RequestBodyLimitLayer::new(state.cfg.max_body_bytes))
        .layer(TimeoutLayer::with_status_code(
            StatusCode::REQUEST_TIMEOUT,
            state.cfg.request_timeout,
        ))
        .layer(ConcurrencyLimitLayer::new(
            state.cfg.max_concurrent_requests,
        ))
        .with_state(state)
}

async fn healthz() -> &'static str {
    "ok"
}

async fn readyz(State(s): State<Shared>) -> Response {
    if let Err(e) = db::ping(&s.pool).await {
        s.metrics.db_ready_failed();
        tracing::warn!(error = %e, "database belum siap");
        // Pesan error DB tidak dikirim ke klien (bisa memuat path/host).
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(json!({ "ready": false, "reason": "database" })),
        )
            .into_response();
    }
    if let Err(table) = db::check_schema(&s.pool).await {
        s.metrics.db_ready_failed();
        tracing::warn!(%table, "tabel ACS belum ada — jalankan/perbarui NMS agar db.create_all() membuatnya");
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(json!({ "ready": false, "reason": "schema", "missing": table })),
        )
            .into_response();
    }
    (StatusCode::OK, Json(json!({ "ready": true }))).into_response()
}

async fn metrics(State(s): State<Shared>, headers: HeaderMap) -> Response {
    if !token_ok(&headers, &s.cfg.internal_token) {
        return StatusCode::UNAUTHORIZED.into_response();
    }
    let mut body = s.metrics.render();
    if let Some(c) = &s.cwmp {
        body.push_str(&c.metrics.render(c.store.len()));
    }
    if let Some(q) = &s.tasks {
        body.push_str(&q.render_metrics());
    }
    {
        let m = &s.connreq.metrics;
        use std::sync::atomic::Ordering::Relaxed;
        body.push_str(&format!(
            "# HELP acs_connreq_total Connection Request ke CPE menurut hasil.\n# TYPE acs_connreq_total counter\nacs_connreq_total{{result=\"sent\"}} {}\nacs_connreq_total{{result=\"failed\"}} {}\nacs_connreq_total{{result=\"blocked\"}} {}\n",
            m.sent.load(Relaxed), m.failed.load(Relaxed), m.blocked.load(Relaxed)
        ));
    }
    if let Some(k) = &s.sink {
        let n = k.failures.load(std::sync::atomic::Ordering::Relaxed);
        body.push_str(&format!("# HELP acs_db_write_failures_total Penulisan Inform/event ke DB yang gagal.\n# TYPE acs_db_write_failures_total counter\nacs_db_write_failures_total {n}\n"));
    }
    ([(header::CONTENT_TYPE, "text/plain; version=0.0.4")], body).into_response()
}

async fn status(State(s): State<Shared>) -> Json<serde_json::Value> {
    let db_ok = db::ping(&s.pool).await.is_ok();
    let schema_ok = db_ok && db::check_schema(&s.pool).await.is_ok();
    Json(json!({
        "service": "salfanet-acs",
        "version": env!("CARGO_PKG_VERSION"),
        "uptime_seconds": s.metrics.uptime_secs(),
        "database": if db_ok { "ok" } else { "unavailable" },
        "schema": if schema_ok { "ok" } else { "missing" },
        "cwmp": match &s.cwmp {
            None => json!({ "enabled": false }),
            Some(c) => json!({
                "enabled": true,
                "bind": c.cfg.bind.to_string(),
                "active_sessions": c.store.len(),
                "auth": c.cfg.credentials.is_some(),
                "enrolment": c.cfg.enrolment.as_str(),
                "pending_enrolment": c.pending.len(),
                "informs_per_min": c.cfg.limits.informs_per_min,
                "auth_fail_max": c.cfg.limits.auth_fail_max,
                "blocked_ips": c.limiter.blocked_count(std::time::Instant::now()),
            }),
        },
        "task_queue": match &s.tasks {
            None => json!({ "enabled": false }),
            Some(_) => json!({
                "enabled": true,
                "secret_encryption": s.cfg.field_cipher.is_some(),
                "delivery": if s.connreq.cfg.is_some() { "connection_request" } else { "next_inform" },
            }),
        },
        "connection_request": match &s.connreq.cfg {
            None => json!({ "enabled": false }),
            Some(c) => json!({
                "enabled": true,
                "require_peer_match": c.require_peer_match,
                "allow_cidrs": c.allow.len(),
                "deny_cidrs": c.deny.len(),
            }),
        },
    }))
}

async fn require_token(State(s): State<Shared>, req: Request, next: Next) -> Response {
    if token_ok(req.headers(), &s.cfg.internal_token) {
        next.run(req).await
    } else {
        StatusCode::UNAUTHORIZED.into_response()
    }
}

async fn count(State(s): State<Shared>, req: Request, next: Next) -> Response {
    let path = req.uri().path();
    let route = match path {
        "/healthz" => "healthz",
        "/readyz" => "readyz",
        "/metrics" => "metrics",
        p if p.starts_with("/api/") => "api",
        _ => "",
    };
    let resp = next.run(req).await;
    s.metrics.record(route, resp.status().as_u16());
    resp
}

/// `Authorization: Bearer <token>`, dibandingkan waktu-konstan.
fn token_ok(headers: &HeaderMap, expected: &str) -> bool {
    let Some(got) = headers
        .get(header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
    else {
        return false;
    };
    constant_time_eq(got.as_bytes(), expected.as_bytes())
}

fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    a.iter().zip(b).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn constant_time_compare() {
        assert!(constant_time_eq(b"abc", b"abc"));
        assert!(!constant_time_eq(b"abc", b"abd"));
        assert!(!constant_time_eq(b"abc", b"abcd"));
    }

    #[test]
    fn bearer_parsing() {
        let mut h = HeaderMap::new();
        assert!(!token_ok(&h, "t"));
        h.insert(header::AUTHORIZATION, "Basic t".parse().unwrap());
        assert!(!token_ok(&h, "t"));
        h.insert(header::AUTHORIZATION, "Bearer t".parse().unwrap());
        assert!(token_ok(&h, "t"));
    }
}

fn task_error(e: TaskError) -> Response {
    let code = match &e {
        TaskError::Invalid(_) => StatusCode::BAD_REQUEST,
        TaskError::NoKey => StatusCode::UNPROCESSABLE_ENTITY,
        TaskError::NotFound => StatusCode::NOT_FOUND,
        TaskError::Conflict(_) => StatusCode::CONFLICT,
        TaskError::Full(_) => StatusCode::TOO_MANY_REQUESTS,
        TaskError::Db(err) => {
            tracing::error!(error = %err, "galat database pada API tugas");
            return (
                StatusCode::SERVICE_UNAVAILABLE,
                Json(json!({ "error": "database" })),
            )
                .into_response();
        }
    };
    (code, Json(json!({ "error": e.to_string() }))).into_response()
}

fn queue(s: &Shared) -> Result<&Arc<TaskQueue>, Response> {
    s.tasks.as_ref().ok_or_else(|| {
        (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(json!({ "error": "antrean tugas tidak aktif" })),
        )
            .into_response()
    })
}

async fn create_task(State(s): State<Shared>, Json(t): Json<NewTask>) -> Response {
    let q = match queue(&s) {
        Ok(q) => q,
        Err(r) => return r,
    };
    match q.create(t).await {
        Ok((v, true)) => (StatusCode::CREATED, Json(v)).into_response(),
        Ok((v, false)) => (StatusCode::OK, Json(v)).into_response(),
        Err(e) => task_error(e),
    }
}

#[derive(serde::Deserialize)]
struct ListQuery {
    device_key: Option<String>,
    status: Option<String>,
    limit: Option<i64>,
}

async fn list_tasks(State(s): State<Shared>, Query(lq): Query<ListQuery>) -> Response {
    let q = match queue(&s) {
        Ok(q) => q,
        Err(r) => return r,
    };
    match q
        .list(
            lq.device_key.as_deref(),
            lq.status.as_deref(),
            lq.limit.unwrap_or(50),
        )
        .await
    {
        Ok(v) => Json(json!({ "tasks": v })).into_response(),
        Err(e) => task_error(e),
    }
}

async fn get_task(State(s): State<Shared>, Path(id): Path<i64>) -> Response {
    let q = match queue(&s) {
        Ok(q) => q,
        Err(r) => return r,
    };
    match q.get(id).await {
        Ok(Some(v)) => Json(v).into_response(),
        Ok(None) => task_error(TaskError::NotFound),
        Err(e) => task_error(e),
    }
}

#[derive(serde::Deserialize, Default)]
struct CancelBody {
    by: Option<String>,
}

async fn cancel_task(
    State(s): State<Shared>,
    Path(id): Path<i64>,
    body: Option<Json<CancelBody>>,
) -> Response {
    let q = match queue(&s) {
        Ok(q) => q,
        Err(r) => return r,
    };
    let by = body.map(|b| b.0).unwrap_or_default().by;
    match q.cancel(id, by.as_deref()).await {
        Ok(v) => Json(v).into_response(),
        Err(e) => task_error(e),
    }
}

/// Profil vendor bawaan (Phase 3). Isi path tidak rahasia; tetap di balik token.
async fn list_profiles() -> Response {
    match crate::profiles::builtin() {
        Ok(set) => Json(json!({
            "profiles": set.all().map(|p| crate::profiles::summary(set, p)).collect::<Vec<_>>()
        }))
        .into_response(),
        Err(_) => StatusCode::SERVICE_UNAVAILABLE.into_response(),
    }
}

async fn get_profile(Path(key): Path<String>) -> Response {
    let Ok(set) = crate::profiles::builtin() else {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    };
    match set.get(&key) {
        None => (
            StatusCode::NOT_FOUND,
            Json(json!({ "error": "profil tidak ditemukan" })),
        )
            .into_response(),
        Some(p) => {
            let mut v = crate::profiles::summary(set, p);
            v["params"] = json!(set.params(&p.key));
            Json(v).into_response()
        }
    }
}

// ------------------------------------------------------------------ pendaftaran (Phase 13)

async fn list_enrolment(State(s): State<Shared>) -> Response {
    let Some(c) = &s.cwmp else {
        return Json(json!({ "policy": "disabled", "pending": [] })).into_response();
    };
    Json(json!({
        "policy": c.cfg.enrolment.as_str(),
        "pending": c.pending.list(),
    }))
    .into_response()
}

#[derive(serde::Deserialize, Default)]
struct ApproveBody {
    /// Setujui entri daftar tunggu…
    device_key: Option<String>,
    /// …atau daftarkan lebih dulu dengan identitas lengkap (sebelum modem pertama kali Inform).
    oui: Option<String>,
    product_class: Option<String>,
    serial_number: Option<String>,
    manufacturer: Option<String>,
    by: Option<String>,
}

fn valid_ident(v: &str, max: usize) -> bool {
    !v.is_empty()
        && v.len() <= max
        && v.chars()
            .all(|c| c.is_ascii_alphanumeric() || "-_.:/ ".contains(c))
}

async fn approve_enrolment(State(s): State<Shared>, Json(b): Json<ApproveBody>) -> Response {
    use crate::cwmp::model::DeviceId;
    let bad = |m: &str| (StatusCode::BAD_REQUEST, Json(json!({ "error": m }))).into_response();
    let pending = s.cwmp.as_ref().map(|c| &c.pending);
    let id = match (&b.device_key, &b.oui, &b.serial_number) {
        (Some(k), _, _) => match pending.and_then(|p| p.get(k)) {
            Some(p) => DeviceId {
                manufacturer: p.manufacturer,
                oui: p.oui,
                product_class: p.product_class,
                serial_number: p.serial_number,
            },
            None => {
                return (
                    StatusCode::NOT_FOUND,
                    Json(json!({ "error": "perangkat tidak ada di daftar tunggu" })),
                )
                    .into_response();
            }
        },
        (None, Some(oui), Some(sn)) => {
            let pc = b.product_class.clone().unwrap_or_default();
            if !valid_ident(oui, 16)
                || !valid_ident(sn, 64)
                || (!pc.is_empty() && !valid_ident(&pc, 64))
            {
                return bad("OUI/ProductClass/Serial tidak valid");
            }
            DeviceId {
                manufacturer: b
                    .manufacturer
                    .clone()
                    .unwrap_or_default()
                    .chars()
                    .take(128)
                    .collect(),
                oui: oui.clone(),
                product_class: pc,
                serial_number: sn.clone(),
            }
        }
        _ => return bad("isi device_key, atau oui + serial_number"),
    };
    let d = crate::persist::Dialect::from_url(&s.cfg.database_url);
    match crate::persist::approve_device(&s.pool, d, &id, b.by.as_deref()).await {
        Ok(created) => {
            if let Some(p) = pending {
                p.remove(&id.key());
            }
            tracing::info!(device = %id.key(), by = ?b.by, created = created.is_some(), "perangkat disetujui");
            Json(json!({ "device_key": id.key(), "device_id": created, "created": created.is_some() })).into_response()
        }
        Err(e) => {
            tracing::error!(error = %e, "gagal menyetujui perangkat");
            StatusCode::SERVICE_UNAVAILABLE.into_response()
        }
    }
}

async fn dismiss_enrolment(State(s): State<Shared>, Json(b): Json<ApproveBody>) -> Response {
    let removed = match (&s.cwmp, &b.device_key) {
        (Some(c), Some(k)) => c.pending.remove(k).is_some(),
        _ => false,
    };
    Json(json!({ "removed": removed })).into_response()
}

// ------------------------------------------------------------------ Connection Request (Phase 13)

#[derive(serde::Deserialize, Default)]
struct CrBody {
    by: Option<String>,
    /// Kredensial khusus perangkat (dicoba sebelum kredensial global), maks 4.
    #[serde(default)]
    credentials: Vec<CrCred>,
}

#[derive(serde::Deserialize)]
struct CrCred {
    username: String,
    password: String,
}

fn cred_ok(c: &CrCred) -> bool {
    c.username.len() <= 128
        && c.password.len() <= 128
        && !format!("{}{}", c.username, c.password)
            .chars()
            .any(|ch| ch.is_control() || ch == '"' || ch == '\\')
}

async fn connection_request(
    State(s): State<Shared>,
    Path(id): Path<i64>,
    body: Option<Json<CrBody>>,
) -> Response {
    use sqlx::{AssertSqlSafe, Row};
    let d = crate::persist::Dialect::from_url(&s.cfg.database_url);
    let row = sqlx::query(AssertSqlSafe(
        d.sql("SELECT conn_req_url, last_ip FROM acs_devices WHERE id = $1"),
    ))
    .bind(id)
    .fetch_optional(&s.pool)
    .await;
    let row = match row {
        Ok(Some(r)) => r,
        Ok(None) => {
            return (
                StatusCode::NOT_FOUND,
                Json(json!({ "error": "perangkat tidak ditemukan" })),
            )
                .into_response();
        }
        Err(e) => {
            tracing::error!(error = %e, "gagal membaca perangkat");
            return StatusCode::SERVICE_UNAVAILABLE.into_response();
        }
    };
    let url: Option<String> = row.try_get(0).ok().flatten();
    let last_ip: Option<String> = row.try_get(1).ok().flatten();
    let (by, extra): (String, Vec<(String, String)>) = match body {
        Some(Json(b)) => (
            b.by.unwrap_or_default(),
            b.credentials
                .into_iter()
                .filter(cred_ok)
                .take(4)
                .map(|c| (c.username, c.password))
                .collect(),
        ),
        None => (String::new(), Vec::new()),
    };
    let out = s
        .connreq
        .send_with(id, url.as_deref(), last_ip.as_deref(), &extra)
        .await;
    if !matches!(out.status, "throttled" | "not_configured") {
        let detail = format!(
            "{}{}",
            out.status,
            if by.is_empty() {
                String::new()
            } else {
                format!(" oleh {by}")
            }
        );
        if let Err(e) =
            crate::persist::record_event(&s.pool, d, id, "CONNECTION REQUEST", &detail).await
        {
            tracing::warn!(error = %e, "gagal mencatat event connection request");
        }
    }
    tracing::info!(device_id = id, status = out.status, http = ?out.http_status, "connection request");
    Json(out).into_response()
}
