//! Router HTTP internal: health, readiness, metrik, dan API internal ber-token.
//! Endpoint CWMP untuk modem dilayani router terpisah (`cwmp::server`) di port sendiri.

use std::sync::Arc;

use axum::extract::{Request, State};
use axum::http::{HeaderMap, StatusCode, header};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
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

pub struct AppState {
    pub cfg: Config,
    pub pool: AnyPool,
    pub metrics: Metrics,
    /// Ada bila endpoint CWMP diaktifkan (`ACS_CWMP_BIND`).
    pub cwmp: Option<Arc<CwmpState>>,
    /// Penyimpan Inform (ada bila CWMP aktif).
    pub sink: Option<Arc<DbEventSink>>,
}

pub type Shared = Arc<AppState>;

pub fn router(state: Shared) -> Router {
    let api = Router::new()
        .route("/status", get(status))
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
        "task_queue": "not_implemented",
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
