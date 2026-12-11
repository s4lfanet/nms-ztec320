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
            Some(c) => json!({ "enabled": true, "bind": c.cfg.bind.to_string(), "active_sessions": c.store.len(), "auth": c.cfg.credentials.is_some() }),
        },
        "task_queue": match &s.tasks {
            None => json!({ "enabled": false }),
            Some(_) => json!({ "enabled": true, "secret_encryption": s.cfg.field_cipher.is_some(), "delivery": "next_inform" }),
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
