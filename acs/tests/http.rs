use std::sync::Arc;

use axum::body::Body;
use axum::http::{Request, StatusCode, header};
use http_body_util::BodyExt;
use salfanet_acs::app::{AppState, router};
use salfanet_acs::config::Config;
use salfanet_acs::db;
use salfanet_acs::metrics::Metrics;
use tower::ServiceExt;

const TOKEN: &str = "test-token-0123456789abcdef";

async fn state_for(db_url: &str) -> Arc<AppState> {
    let cfg = Config::from_lookup(|k| match k {
        "ACS_INTERNAL_TOKEN" => Some(TOKEN.into()),
        "DATABASE_URL" => Some(db_url.into()),
        "ACS_MAX_BODY_BYTES" => Some("2048".into()),
        _ => None,
    })
    .unwrap();
    let pool = db::connect(&cfg).await.unwrap();
    Arc::new(AppState {
        cfg,
        pool,
        metrics: Metrics::default(),
        cwmp: None,
        sink: None,
        tasks: None,
        connreq: Arc::new(salfanet_acs::connreq::ConnReq::new(None)),
    })
}

/// File SQLite nyata, seperti DB NMS (ACS tidak boleh membuat file baru).
fn sqlite_file() -> (tempfile::TempDir, String) {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("nms.db");
    std::fs::write(&path, b"").unwrap();
    let url = format!("sqlite:///{}", path.display()); // gaya SQLAlchemy: sqlite:////abs
    (dir, url)
}

async fn apply_schema(pool: &sqlx::AnyPool, ddl: &str) {
    for stmt in ddl.split(';') {
        let stmt: String = stmt
            .lines()
            .filter(|l| !l.trim_start().starts_with("--"))
            .collect::<Vec<_>>()
            .join("\n");
        if !stmt.trim().is_empty() {
            sqlx::query(sqlx::AssertSqlSafe(stmt))
                .execute(pool)
                .await
                .unwrap();
        }
    }
}

async fn call(s: &Arc<AppState>, req: Request<Body>) -> (StatusCode, String) {
    let resp = router(s.clone()).oneshot(req).await.unwrap();
    let status = resp.status();
    let body = resp.into_body().collect().await.unwrap().to_bytes();
    (status, String::from_utf8_lossy(&body).into_owned())
}

fn get(uri: &str) -> Request<Body> {
    Request::get(uri).body(Body::empty()).unwrap()
}

fn get_auth(uri: &str, token: &str) -> Request<Body> {
    Request::get(uri)
        .header(header::AUTHORIZATION, format!("Bearer {token}"))
        .body(Body::empty())
        .unwrap()
}

#[tokio::test]
async fn health_and_ready_with_sqlite() {
    let (_d, url) = sqlite_file();
    let s = state_for(&url).await;
    assert_eq!(
        call(&s, get("/healthz")).await,
        (StatusCode::OK, "ok".into())
    );
    // DB ada tetapi tabel ACS belum dibuat NMS → belum siap.
    let (st, body) = call(&s, get("/readyz")).await;
    assert_eq!(st, StatusCode::SERVICE_UNAVAILABLE);
    assert!(
        body.contains("\"reason\":\"schema\"") && body.contains("acs_devices"),
        "{body}"
    );
    apply_schema(&s.pool, include_str!("../schema/sqlite.sql")).await;
    let (st, body) = call(&s, get("/readyz")).await;
    assert_eq!(st, StatusCode::OK, "{body}");
}

#[tokio::test]
async fn ready_fails_when_db_file_missing_and_does_not_create_it() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("missing.db");
    let s = state_for(&format!("sqlite:///{}", path.display())).await;
    let (st, body) = call(&s, get("/readyz")).await;
    assert_eq!(st, StatusCode::SERVICE_UNAVAILABLE);
    assert!(
        !body.contains("missing.db"),
        "path DB bocor ke klien: {body}"
    );
    assert!(!path.exists(), "ACS membuat file DB baru");
    assert!(s.metrics.render().contains("acs_db_ready_failures_total 1"));
}

#[tokio::test]
async fn api_requires_token() {
    let (_d, url) = sqlite_file();
    let s = state_for(&url).await;
    assert_eq!(
        call(&s, get("/api/v1/status")).await.0,
        StatusCode::UNAUTHORIZED
    );
    assert_eq!(
        call(&s, get_auth("/api/v1/status", "wrong-token-0123456789abc"))
            .await
            .0,
        StatusCode::UNAUTHORIZED
    );
    let (st, body) = call(&s, get_auth("/api/v1/status", TOKEN)).await;
    assert_eq!(st, StatusCode::OK);
    let v: serde_json::Value = serde_json::from_str(&body).unwrap();
    assert_eq!(v["database"], "ok");
    assert_eq!(v["cwmp"]["enabled"], false);
}

#[tokio::test]
async fn metrics_require_token_and_count_requests() {
    let (_d, url) = sqlite_file();
    let s = state_for(&url).await;
    call(&s, get("/healthz")).await;
    assert_eq!(call(&s, get("/metrics")).await.0, StatusCode::UNAUTHORIZED);
    let (st, body) = call(&s, get_auth("/metrics", TOKEN)).await;
    assert_eq!(st, StatusCode::OK);
    assert!(
        body.contains("acs_http_requests_total{route=\"healthz\",status=\"2xx\"} 1"),
        "{body}"
    );
    assert!(
        body.contains("acs_http_requests_total{route=\"metrics\",status=\"4xx\"} 1"),
        "{body}"
    );
}

#[tokio::test]
async fn oversized_body_rejected() {
    let (_d, url) = sqlite_file();
    let s = state_for(&url).await;
    let req = Request::get("/api/v1/status")
        .header(header::AUTHORIZATION, format!("Bearer {TOKEN}"))
        .header(header::CONTENT_LENGTH, "4096")
        .body(Body::from(vec![b'a'; 4096]))
        .unwrap();
    assert_eq!(call(&s, req).await.0, StatusCode::PAYLOAD_TOO_LARGE);
}

#[tokio::test]
async fn unknown_route_404() {
    let (_d, url) = sqlite_file();
    let s = state_for(&url).await;
    assert_eq!(call(&s, get("/cwmp")).await.0, StatusCode::NOT_FOUND);
}

/// Dijalankan bila `ACS_TEST_POSTGRES_URL` diset (CI memakai container Postgres 16).
/// Format SQLAlchemy (`postgresql://…`) sengaja dipakai, seperti `DATABASE_URL` NMS.
#[tokio::test]
async fn ready_with_postgres_when_configured() {
    let Ok(url) = std::env::var("ACS_TEST_POSTGRES_URL") else {
        eprintln!("ACS_TEST_POSTGRES_URL tidak diset — tes PostgreSQL dilewati");
        return;
    };
    let s = state_for(&url).await;
    for t in [
        "acs_task_attempts",
        "acs_tasks",
        "acs_device_state",
        "acs_parameters",
        "acs_device_events",
        "acs_devices",
    ] {
        sqlx::query(sqlx::AssertSqlSafe(format!("DROP TABLE IF EXISTS {t}")))
            .execute(&s.pool)
            .await
            .unwrap();
    }
    apply_schema(&s.pool, include_str!("../schema/postgres.sql")).await;
    let (st, body) = call(&s, get("/readyz")).await;
    assert_eq!(st, StatusCode::OK, "{body}");
    let (st, body) = call(&s, get_auth("/api/v1/status", TOKEN)).await;
    assert_eq!(st, StatusCode::OK);
    assert!(body.contains("\"database\":\"ok\""), "{body}");
}

#[tokio::test]
async fn metrics_include_cwmp_when_enabled() {
    use salfanet_acs::cwmp::server::{CwmpConfig, CwmpState};
    use salfanet_acs::cwmp::session::{LogSink, NoWork};
    let (_d, url) = sqlite_file();
    let base = state_for(&url).await;
    let cwmp = CwmpState::new(
        CwmpConfig {
            bind: "127.0.0.1:0".parse().unwrap(),
            credentials: None,
            session_timeout: std::time::Duration::from_secs(30),
            max_sessions: 10,
            max_rpcs_per_session: 10,
            max_body_bytes: 1024,
            max_concurrent: 10,
            request_timeout: std::time::Duration::from_secs(5),
            limits: salfanet_acs::cwmp::limit::LimitConfig::off(),
            enrolment: Default::default(),
        },
        Arc::new(NoWork),
        Arc::new(LogSink),
    );
    let s = Arc::new(AppState {
        cfg: base.cfg.clone(),
        pool: base.pool.clone(),
        metrics: Metrics::default(),
        cwmp: Some(cwmp),
        sink: None,
        tasks: None,
        connreq: Arc::new(salfanet_acs::connreq::ConnReq::new(None)),
    });
    let (_, body) = call(&s, get_auth("/metrics", TOKEN)).await;
    assert!(body.contains("acs_cwmp_sessions_active 0"), "{body}");
    let (_, body) = call(&s, get_auth("/api/v1/status", TOKEN)).await;
    assert!(body.contains("\"enabled\":true"), "{body}");
}

#[tokio::test]
async fn profiles_api_lists_builtin_profiles_behind_token() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("nms.db");
    std::fs::write(&path, b"").unwrap();
    let s = state_for(&format!("sqlite:///{}", path.display())).await;
    assert_eq!(
        call(&s, get("/api/v1/profiles")).await.0,
        StatusCode::UNAUTHORIZED
    );
    let (st, body) = call(&s, get_auth("/api/v1/profiles", TOKEN)).await;
    assert_eq!(st, StatusCode::OK);
    let v: serde_json::Value = serde_json::from_str(&body).unwrap();
    let keys: Vec<&str> = v["profiles"]
        .as_array()
        .unwrap()
        .iter()
        .map(|p| p["key"].as_str().unwrap())
        .collect();
    assert!(keys.contains(&"generic-tr098") && keys.contains(&"zte-tr098"));
    let (st, body) = call(&s, get_auth("/api/v1/profiles/huawei-tr098", TOKEN)).await;
    assert_eq!(st, StatusCode::OK);
    let v: serde_json::Value = serde_json::from_str(&body).unwrap();
    // Parameter efektif memuat warisan dari generic-tr098.
    assert!(
        v["params"]["optical.rx_power"]["paths"][0]
            .as_str()
            .unwrap()
            .contains("X_GponInterafceConfig")
    );
    assert!(v["params"]["wifi.ssid_24"].is_object());
    assert_eq!(v["status"], "unverified");
    assert_eq!(
        call(&s, get_auth("/api/v1/profiles/tidak-ada", TOKEN))
            .await
            .0,
        StatusCode::NOT_FOUND
    );
}
