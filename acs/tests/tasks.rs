//! Antrean tugas persisten: pembuatan, enkripsi rahasia, pengiriman lewat sesi
//! CWMP sungguhan, kebijakan retry/unknown, kedaluwarsa, pemulihan restart.

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use axum::body::Body;
use axum::extract::ConnectInfo;
use axum::http::{Request, StatusCode, header};
use http_body_util::BodyExt;
use salfanet_acs::config::normalize_database_url;
use salfanet_acs::crypto::FieldCipher;
use salfanet_acs::cwmp::model::*;
use salfanet_acs::cwmp::server::{self, CwmpConfig, CwmpState};
use salfanet_acs::persist::{DbEventSink, DbSink, Dialect};
use salfanet_acs::tasks::{NewTask, TaskError, TaskQueue};
use serde_json::Value;
use sqlx::any::AnyPoolOptions;
use sqlx::{AnyPool, AssertSqlSafe, Row};
use tower::ServiceExt;

const PSK: &str =
    "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1.KeyPassphrase";
const DEV: &str = "00259E-EG8145V5-HWTC00000001";

async fn apply_schema(pool: &AnyPool, ddl: &str) {
    for stmt in ddl.split(';') {
        let stmt: String = stmt
            .lines()
            .filter(|l| !l.trim_start().starts_with("--"))
            .collect::<Vec<_>>()
            .join("\n");
        if !stmt.trim().is_empty() {
            sqlx::query(AssertSqlSafe(stmt))
                .execute(pool)
                .await
                .unwrap();
        }
    }
}

struct Env {
    _dir: Option<tempfile::TempDir>,
    pool: AnyPool,
    dialect: Dialect,
}

async fn sqlite_env() -> Env {
    sqlx::any::install_default_drivers();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("nms.db");
    std::fs::write(&path, b"").unwrap();
    let url = normalize_database_url(&format!("sqlite:///{}", path.display())).unwrap();
    let pool = AnyPoolOptions::new()
        .max_connections(1)
        .connect(&url)
        .await
        .unwrap();
    apply_schema(&pool, include_str!("../schema/sqlite.sql")).await;
    Env {
        _dir: Some(dir),
        pool,
        dialect: Dialect::Sqlite,
    }
}

async fn pg_env() -> Option<Env> {
    let raw = std::env::var("ACS_TEST_POSTGRES_URL").ok()?;
    sqlx::any::install_default_drivers();
    let pool = AnyPoolOptions::new()
        .max_connections(2)
        .connect(&normalize_database_url(&raw).unwrap())
        .await
        .unwrap();
    for t in [
        "acs_task_attempts",
        "acs_tasks",
        "acs_device_state",
        "acs_parameters",
        "acs_device_events",
        "acs_devices",
    ] {
        sqlx::query(AssertSqlSafe(format!("DROP TABLE IF EXISTS {t}")))
            .execute(&pool)
            .await
            .unwrap();
    }
    apply_schema(&pool, include_str!("../schema/postgres.sql")).await;
    Some(Env {
        _dir: None,
        pool,
        dialect: Dialect::Postgres,
    })
}

fn secret_value() -> String {
    ["nilai", "psk", "uji"].join("-")
}

fn task(req: AcsRequest) -> NewTask {
    NewTask {
        device_key: DEV.into(),
        request: req,
        priority: 0,
        expires_in_secs: None,
        max_attempts: None,
        idempotency_key: None,
        created_by: Some("uji".into()),
    }
}

fn spv_psk() -> AcsRequest {
    AcsRequest::SetParameterValues {
        params: vec![
            ParamValue {
                name: PSK.into(),
                value: secret_value(),
                xsd_type: "string".into(),
            },
            ParamValue {
                name: "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID".into(),
                value: "Rumah".into(),
                xsd_type: "string".into(),
            },
        ],
        parameter_key: "k1".into(),
    }
}

async fn raw(pool: &AnyPool, sql: &str) -> sqlx::any::AnyRow {
    sqlx::query(AssertSqlSafe(sql.to_string()))
        .fetch_one(pool)
        .await
        .unwrap()
}

fn int(row: &sqlx::any::AnyRow, i: usize) -> i64 {
    row.try_get::<i64, _>(i)
        .or_else(|_| row.try_get::<i32, _>(i).map(i64::from))
        .unwrap()
}

async fn exec(pool: &AnyPool, sql: &str) {
    sqlx::query(AssertSqlSafe(sql.to_string()))
        .execute(pool)
        .await
        .unwrap();
}

fn cwmp(env: &Env, q: Arc<TaskQueue>) -> Arc<CwmpState> {
    cwmp_with(env, q, Default::default())
}

fn cwmp_with(
    env: &Env,
    q: Arc<TaskQueue>,
    enrolment: salfanet_acs::cwmp::enrolment::Enrolment,
) -> Arc<CwmpState> {
    CwmpState::new(
        CwmpConfig {
            bind: "127.0.0.1:0".parse().unwrap(),
            credentials: None,
            session_timeout: Duration::from_secs(30),
            max_sessions: 100,
            max_rpcs_per_session: 16,
            max_body_bytes: 64 * 1024,
            max_concurrent: 16,
            request_timeout: Duration::from_secs(5),
            limits: salfanet_acs::cwmp::limit::LimitConfig::off(),
            enrolment,
        },
        q,
        Arc::new(DbEventSink::new(DbSink::new(env.pool.clone(), env.dialect))),
    )
}

async fn post(
    st: &Arc<CwmpState>,
    cookie: Option<&str>,
    body: &str,
) -> (StatusCode, Option<String>, String) {
    let mut req = Request::post("/");
    if let Some(c) = cookie {
        req = req.header(header::COOKIE, format!("{}={c}", server::COOKIE));
    }
    let mut req = req.body(Body::from(body.to_string())).unwrap();
    req.extensions_mut()
        .insert(ConnectInfo("10.9.9.9:1000".parse::<SocketAddr>().unwrap()));
    let r = server::router(st.clone()).oneshot(req).await.unwrap();
    let status = r.status();
    let c = r
        .headers()
        .get(header::SET_COOKIE)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.split(';').next())
        .and_then(|kv| kv.split_once('='))
        .map(|(_, v)| v.to_string());
    (
        status,
        c,
        String::from_utf8_lossy(&r.into_body().collect().await.unwrap().to_bytes()).into_owned(),
    )
}

fn inform() -> String {
    r#"<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:cwmp="urn:dslforum-org:cwmp-1-0"><soap:Header><cwmp:ID>1</cwmp:ID></soap:Header><soap:Body><cwmp:Inform><DeviceId><Manufacturer>Huawei</Manufacturer><OUI>00259E</OUI><ProductClass>EG8145V5</ProductClass><SerialNumber>HWTC00000001</SerialNumber></DeviceId><Event><EventStruct><EventCode>2 PERIODIC</EventCode><CommandKey></CommandKey></EventStruct></Event><MaxEnvelopes>1</MaxEnvelopes><CurrentTime>2026-12-11T00:00:00Z</CurrentTime><RetryCount>0</RetryCount><ParameterList/></cwmp:Inform></soap:Body></soap:Envelope>"#.to_string()
}

/// Inform dengan parameter TR-098 (seperti modem nyata) agar data model terdeteksi.
fn inform_tr098() -> String {
    inform().replace(
        "<ParameterList/>",
        r#"<ParameterList><ParameterValueStruct><Name>InternetGatewayDevice.DeviceInfo.SoftwareVersion</Name><Value>V1</Value></ParameterValueStruct></ParameterList>"#,
    )
}

fn soap(id: &str, body: &str) -> String {
    format!(
        r#"<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" xmlns:cwmp="urn:dslforum-org:cwmp-1-0"><soap:Header><cwmp:ID>{id}</cwmp:ID></soap:Header><soap:Body>{body}</soap:Body></soap:Envelope>"#
    )
}

fn header_id(xml: &str) -> String {
    salfanet_acs::cwmp::xml::parse(xml)
        .unwrap()
        .child("Header")
        .unwrap()
        .child("ID")
        .unwrap()
        .text
        .clone()
}

async fn status_of(q: &TaskQueue, id: i64) -> String {
    q.get(id).await.unwrap().unwrap()["status"]
        .as_str()
        .unwrap()
        .to_string()
}

async fn suite(env: Env) {
    let key = FieldCipher::from_secret(&["kunci", "uji", "tugas"].join("-"));

    // Tanpa kunci: tugas berisi rahasia ditolak; tanpa rahasia tetap boleh.
    let no_key = TaskQueue::new(env.pool.clone(), env.dialect, None);
    assert!(matches!(
        no_key.create(task(spv_psk())).await,
        Err(TaskError::NoKey)
    ));
    assert!(matches!(
        no_key
            .create(task(AcsRequest::AddObject {
                object: "tanpa-titik".into(),
                parameter_key: String::new()
            }))
            .await,
        Err(TaskError::Invalid(_))
    ));

    let q = Arc::new(TaskQueue::new(
        env.pool.clone(),
        env.dialect,
        Some(key.clone()),
    ));

    // Enkripsi: rahasia tidak ada di DB sebagai teks biasa; API menyamarkan.
    let (v, created) = q.create(task(spv_psk())).await.unwrap();
    assert!(created);
    let spv_id = v["id"].as_i64().unwrap();
    assert_eq!(v["status"], "queued");
    assert_eq!(v["delivery"], "next_inform");
    assert_eq!(v["request"]["params"][0]["value"], "***");
    assert_eq!(v["request"]["params"][1]["value"], "Rumah");
    let row = raw(&env.pool, &format!("SELECT payload, CASE WHEN payload_encrypted THEN 1 ELSE 0 END FROM acs_tasks WHERE id = {spv_id}")).await;
    let stored: String = row.try_get(0).unwrap();
    assert_eq!(int(&row, 1), 1);
    assert!(!stored.contains(&secret_value()) && !stored.contains("Rumah"));

    // Idempotensi.
    let mut t = task(AcsRequest::GetParameterValues {
        names: vec!["InternetGatewayDevice.DeviceInfo.".into()],
    });
    t.idempotency_key = Some("gpv-1".into());
    t.priority = -5;
    let (a, c1) = q.create(t).await.unwrap();
    let mut t = task(AcsRequest::GetParameterValues {
        names: vec!["X.".into()],
    });
    t.idempotency_key = Some("gpv-1".into());
    let (b, c2) = q.create(t).await.unwrap();
    assert!(c1 && !c2);
    assert_eq!(a["id"], b["id"]);
    let gpv_id = a["id"].as_i64().unwrap();

    // Tugas reboot prioritas tinggi lalu dibatalkan.
    let mut t = task(AcsRequest::Reboot {
        command_key: "rb".into(),
    });
    t.priority = 50;
    let rb_id = q.create(t).await.unwrap().0["id"].as_i64().unwrap();
    assert_eq!(
        q.cancel(rb_id, Some("admin")).await.unwrap()["status"],
        "cancelled"
    );
    assert!(matches!(
        q.cancel(rb_id, None).await,
        Err(TaskError::Conflict(_))
    ));

    // Sesi CWMP: SPV (prioritas 0) dikirim sebelum GPV (prioritas -5), dengan rahasia asli.
    let st = cwmp(&env, q.clone());
    let (_, cookie, _) = post(&st, None, &inform()).await;
    let cookie = cookie.unwrap();
    let (_, _, body) = post(&st, Some(&cookie), "").await;
    assert!(body.contains("<cwmp:SetParameterValues>"), "{body}");
    assert!(
        body.contains(&secret_value()),
        "CPE harus menerima nilai asli"
    );
    assert_eq!(status_of(&q, spv_id).await, "running");
    let id1 = header_id(&body);
    let (_, _, body) = post(
        &st,
        Some(&cookie),
        &soap(
            &id1,
            "<cwmp:SetParameterValuesResponse><Status>0</Status></cwmp:SetParameterValuesResponse>",
        ),
    )
    .await;
    assert!(body.contains("<cwmp:GetParameterValues>"), "{body}");
    let done = q.get(spv_id).await.unwrap().unwrap();
    assert_eq!(done["status"], "completed");
    assert_eq!(done["result"]["status"], 0);
    // Setelah selesai payload disamarkan permanen (bukan lagi terenkripsi).
    let row = raw(&env.pool, &format!("SELECT payload, CASE WHEN payload_encrypted THEN 1 ELSE 0 END FROM acs_tasks WHERE id = {spv_id}")).await;
    let stored: String = row.try_get(0).unwrap();
    assert_eq!(int(&row, 1), 0);
    assert!(stored.contains("***") && !stored.contains(&secret_value()));

    // GPV dijawab fault 9002 → diantre ulang dengan jeda; tidak dikirim lagi di sesi ini.
    let id2 = header_id(&body);
    let (st2, _, _) = post(&st, Some(&cookie), &soap(&id2, "<soap:Fault><faultcode>Server</faultcode><faultstring>CWMP fault</faultstring><detail><cwmp:Fault><FaultCode>9002</FaultCode><FaultString>Internal error</FaultString></cwmp:Fault></detail></soap:Fault>")).await;
    assert_eq!(st2, StatusCode::NO_CONTENT);
    let g = q.get(gpv_id).await.unwrap().unwrap();
    assert_eq!(g["status"], "queued");
    assert_eq!(g["attempts"], 1);
    assert_eq!(g["fault_code"], 9002);
    assert!(g["not_before"].is_string());
    let row = raw(&env.pool, &format!("SELECT COUNT(*) FROM acs_task_attempts WHERE task_id = {gpv_id} AND outcome = 'fault_retry' AND ended_at IS NOT NULL")).await;
    assert_eq!(int(&row, 0), 1);

    // Jeda habis → dikirim lagi; sesi putus (Inform baru) → baca-saja diulang lagi.
    exec(
        &env.pool,
        &format!("UPDATE acs_tasks SET not_before = NULL WHERE id = {gpv_id}"),
    )
    .await;
    let (_, cookie, _) = post(&st, None, &inform()).await;
    let (_, _, body) = post(&st, cookie.as_deref(), "").await;
    assert!(body.contains("<cwmp:GetParameterValues>"));
    post(&st, None, &inform()).await; // menggantikan sesi → Unknown
    assert_eq!(status_of(&q, gpv_id).await, "queued");

    // GPV sukses → nilai masuk acs_parameters, result hanya ringkasan.
    exec(
        &env.pool,
        &format!("UPDATE acs_tasks SET status = 'cancelled' WHERE id = {gpv_id}"),
    )
    .await;
    let gpv2 = q
        .create(task(AcsRequest::GetParameterValues {
            names: vec!["InternetGatewayDevice.DeviceInfo.".into()],
        }))
        .await
        .unwrap()
        .0["id"]
        .as_i64()
        .unwrap();
    let (_, cookie, _) = post(&st, None, &inform()).await;
    let (_, _, body) = post(&st, cookie.as_deref(), "").await;
    assert!(body.contains("<cwmp:GetParameterValues>"), "{body}");
    let gid = header_id(&body);
    let psk_resp = format!(
        "<ParameterValueStruct><Name>{PSK}</Name><Value>bocor</Value></ParameterValueStruct>"
    );
    post(&st, cookie.as_deref(), &soap(&gid, &format!("<cwmp:GetParameterValuesResponse><ParameterList><ParameterValueStruct><Name>InternetGatewayDevice.DeviceInfo.SoftwareVersion</Name><Value>V9.9</Value></ParameterValueStruct>{psk_resp}</ParameterList></cwmp:GetParameterValuesResponse>"))).await;
    let g = q.get(gpv2).await.unwrap().unwrap();
    assert_eq!(g["status"], "completed");
    assert_eq!(g["result"]["count"], 2);
    let row = raw(&env.pool, "SELECT value FROM acs_parameters WHERE path = 'InternetGatewayDevice.DeviceInfo.SoftwareVersion'").await;
    assert_eq!(row.try_get::<String, _>(0).unwrap(), "V9.9");
    let row = raw(
        &env.pool,
        &format!("SELECT value FROM acs_parameters WHERE path = '{PSK}'"),
    )
    .await;
    assert_eq!(
        row.try_get::<String, _>(0).unwrap(),
        "",
        "nilai rahasia dari GPV tidak boleh disimpan"
    );

    // Reboot: sesi putus setelah dikirim → unknown, tidak diulang.
    let rb2 = q
        .create(task(AcsRequest::Reboot {
            command_key: "rb2".into(),
        }))
        .await
        .unwrap()
        .0["id"]
        .as_i64()
        .unwrap();
    exec(
        &env.pool,
        &format!("UPDATE acs_tasks SET status = 'cancelled' WHERE id = {gpv_id}"),
    )
    .await;
    let (_, cookie, _) = post(&st, None, &inform()).await;
    let (_, _, body) = post(&st, cookie.as_deref(), "").await;
    assert!(body.contains("<cwmp:Reboot>"));
    let (s204, _, _) = post(&st, cookie.as_deref(), "").await; // CPE mengakhiri tanpa jawaban
    assert_eq!(s204, StatusCode::NO_CONTENT);
    let r = q.get(rb2).await.unwrap().unwrap();
    assert_eq!(r["status"], "unknown");
    assert_eq!(r["attempts"], 1);

    // Pemulihan setelah restart: tugas 'running' yatim.
    let fr = q.create(task(AcsRequest::FactoryReset)).await.unwrap().0["id"]
        .as_i64()
        .unwrap();
    let gpn = q
        .create(task(AcsRequest::GetParameterNames {
            path: "InternetGatewayDevice.".into(),
            next_level: true,
        }))
        .await
        .unwrap()
        .0["id"]
        .as_i64()
        .unwrap();
    exec(
        &env.pool,
        &format!("UPDATE acs_tasks SET status = 'running', attempts = 1 WHERE id IN ({fr}, {gpn})"),
    )
    .await;
    let q2 = TaskQueue::new(env.pool.clone(), env.dialect, Some(key.clone()));
    assert_eq!(q2.recover_running().await.unwrap(), 2);
    assert_eq!(status_of(&q2, fr).await, "unknown");
    assert_eq!(status_of(&q2, gpn).await, "queued");

    // Kedaluwarsa: tugas dengan rahasia yang kedaluwarsa juga disamarkan.
    let ex = q.create(task(spv_psk())).await.unwrap().0["id"]
        .as_i64()
        .unwrap();
    exec(
        &env.pool,
        &format!(
            "UPDATE acs_tasks SET expires_at = '2000-01-01 00:00:00' WHERE id IN ({ex}, {gpn})"
        ),
    )
    .await;
    let (expired, _) = q.maintain().await.unwrap();
    assert_eq!(expired, 2);
    assert_eq!(status_of(&q, ex).await, "expired");
    let row = raw(
        &env.pool,
        &format!(
            "SELECT CASE WHEN payload_encrypted THEN 1 ELSE 0 END FROM acs_tasks WHERE id = {ex}"
        ),
    )
    .await;
    assert_eq!(int(&row, 0), 0);

    // Tugas `running` yang lama tanpa hasil (sesi putus / penyimpanan gagal) tidak boleh tersangkut.
    let stuck = q
        .create(task(AcsRequest::Reboot {
            command_key: "k".into(),
        }))
        .await
        .unwrap()
        .0["id"]
        .as_i64()
        .unwrap();
    exec(
        &env.pool,
        &format!(
            "UPDATE acs_tasks SET status = 'running', attempts = 1, claimed_at = '2000-01-01 00:00:00' WHERE id = {stuck}"
        ),
    )
    .await;
    q.maintain().await.unwrap();
    assert_eq!(status_of(&q, stuck).await, "unknown");

    // Pemangkasan tugas selesai > 90 hari.
    exec(
        &env.pool,
        &format!("UPDATE acs_tasks SET finished_at = '2000-01-01 00:00:00' WHERE id = {spv_id}"),
    )
    .await;
    let (_, pruned) = q.maintain().await.unwrap();
    assert_eq!(pruned, 1);
    assert!(q.get(spv_id).await.unwrap().is_none());

    // Daftar & filter.
    let list = q.list(Some(DEV), Some("unknown"), 50).await.unwrap();
    // rb2 (sesi putus), fr (pemulihan restart), stuck (running terlalu lama).
    assert!(list.iter().all(|t| t["status"] == "unknown") && list.len() == 3);
    let none: Vec<Value> = q.list(Some("tidak-ada"), None, 50).await.unwrap();
    assert!(none.is_empty());
    assert!(q.render_metrics().contains("acs_tasks_completed_total 2"));
}

#[tokio::test]
async fn task_queue_sqlite() {
    suite(sqlite_env().await).await;
}

#[tokio::test]
async fn task_queue_postgres_when_configured() {
    match pg_env().await {
        Some(env) => {
            suite(env).await;
            // Satu skema PG bersama → dijalankan berurutan di tes yang sama.
            known_only_suite(pg_env().await.unwrap()).await;
        }
        None => eprintln!("ACS_TEST_POSTGRES_URL tidak diset — dilewati"),
    }
}

// ---------- Phase 13: kebijakan pendaftaran ----------

async fn known_only_suite(env: Env) {
    use salfanet_acs::cwmp::enrolment::Enrolment;
    use salfanet_acs::cwmp::model::DeviceId;
    let q = Arc::new(TaskQueue::new(env.pool.clone(), env.dialect, None));
    let st = cwmp_with(&env, q, Enrolment::KnownOnly);
    let (code, cookie, _) = post(&st, None, &inform()).await;
    assert_eq!(code, StatusCode::FORBIDDEN);
    assert!(
        cookie.is_none(),
        "tidak ada sesi untuk perangkat belum disetujui"
    );
    let n = raw(&env.pool, "SELECT COUNT(*) FROM acs_devices").await;
    assert_eq!(
        salfanet_acs::persist::row_id(&n).unwrap(),
        0,
        "tidak ada baris DB"
    );
    let p = st.pending.list();
    assert_eq!(p.len(), 1);
    assert_eq!(p[0].serial_number, "HWTC00000001");
    assert_eq!(p[0].last_ip, "10.9.9.9");
    // Disetujui → Inform berikutnya diterima dan melengkapi data perangkat.
    let id = DeviceId {
        manufacturer: p[0].manufacturer.clone(),
        oui: p[0].oui.clone(),
        product_class: p[0].product_class.clone(),
        serial_number: p[0].serial_number.clone(),
    };
    let created = salfanet_acs::persist::approve_device(&env.pool, env.dialect, &id, Some("admin"))
        .await
        .unwrap();
    assert!(created.is_some());
    assert!(
        salfanet_acs::persist::approve_device(&env.pool, env.dialect, &id, None)
            .await
            .unwrap()
            .is_none(),
        "persetujuan ganda tidak membuat baris baru"
    );
    let (code, cookie, _) = post(&st, None, &inform()).await;
    assert_eq!(code, StatusCode::OK);
    assert!(cookie.is_some());
    let r = raw(&env.pool, "SELECT inform_count FROM acs_devices").await;
    assert_eq!(salfanet_acs::persist::row_id(&r).unwrap(), 1);
    let e = raw(
        &env.pool,
        "SELECT COUNT(*) FROM acs_device_events WHERE code = 'ENROLMENT APPROVED'",
    )
    .await;
    assert_eq!(salfanet_acs::persist::row_id(&e).unwrap(), 1);
}

#[tokio::test]
async fn known_only_sqlite() {
    known_only_suite(sqlite_env().await).await;
}

#[tokio::test]
async fn inform_queues_cr_credential_probe_once() {
    // Modem baru Inform tanpa kredensial CR dikenal → ACS membaca username & password-nya sendiri.
    let env = sqlite_env().await;
    let q = Arc::new(TaskQueue::new(env.pool.clone(), env.dialect, None));
    let st = cwmp(&env, q.clone());
    let (_, cookie, _) = post(&st, None, &inform_tr098()).await;
    let (_, _, body) = post(&st, cookie.as_deref(), "").await;
    assert!(
        body.contains("ManagementServer.ConnectionRequestUsername")
            || body.contains("ManagementServer.ConnectionRequestPassword"),
        "{body}"
    );
    let n = int(
        &raw(
            &env.pool,
            "SELECT COUNT(*) FROM acs_tasks WHERE created_by = 'acs-auto'",
        )
        .await,
        0,
    );
    assert_eq!(n, 2);
    // Inform berikutnya dalam 15 menit tidak mengantre ulang.
    let (_, cookie, _) = post(&st, None, &inform_tr098()).await;
    let _ = post(&st, cookie.as_deref(), "").await;
    let n = int(
        &raw(
            &env.pool,
            "SELECT COUNT(*) FROM acs_tasks WHERE created_by = 'acs-auto'",
        )
        .await,
        0,
    );
    assert_eq!(n, 2);
}

#[tokio::test]
async fn queue_per_device_is_capped() {
    // Satu modem tidak boleh menumpuk tugas tanpa batas (API → 429).
    let env = sqlite_env().await;
    let q = TaskQueue::new(env.pool.clone(), env.dialect, None);
    for _ in 0..salfanet_acs::tasks::MAX_ACTIVE_PER_DEVICE {
        q.create(task(AcsRequest::GetParameterValues {
            names: vec!["InternetGatewayDevice.DeviceInfo.".into()],
        }))
        .await
        .unwrap();
    }
    let over = q
        .create(task(AcsRequest::GetParameterValues {
            names: vec!["InternetGatewayDevice.DeviceInfo.".into()],
        }))
        .await;
    assert!(matches!(over, Err(TaskError::Full(_))));
}
