//! Penyimpanan Inform ke tabel `acs_*`. Skema diambil dari `acs/schema/*.sql`
//! (dihasilkan dari model NMS dan dijaga `backend/tests/test_acs_schema.py`).

use salfanet_acs::config::normalize_database_url;
use salfanet_acs::cwmp::model::*;
use salfanet_acs::persist::{DbSink, Dialect};
use sqlx::any::AnyPoolOptions;
use sqlx::{AnyPool, AssertSqlSafe, Row};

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

async fn sqlite_pool() -> (tempfile::TempDir, AnyPool) {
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
    (dir, pool)
}

fn inform(serial: &str, events: &[&str], params: &[(&str, &str)]) -> Inform {
    Inform {
        device: DeviceId {
            manufacturer: "ZTE Corporation".into(),
            oui: "F46D04".into(),
            product_class: "F670L".into(),
            serial_number: serial.into(),
        },
        events: events
            .iter()
            .map(|c| Event {
                code: c.to_string(),
                command_key: String::new(),
            })
            .collect(),
        max_envelopes: 1,
        current_time: String::new(),
        retry_count: 0,
        params: params
            .iter()
            .map(|(n, v)| ParamValue {
                name: n.to_string(),
                value: v.to_string(),
                xsd_type: "string".into(),
            })
            .collect(),
    }
}

const SW: &str = "InternetGatewayDevice.DeviceInfo.SoftwareVersion";
const CRURL: &str = "InternetGatewayDevice.ManagementServer.ConnectionRequestURL";
const PSK: &str =
    "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1.KeyPassphrase";

async fn scalar_i64(pool: &AnyPool, sql: &str) -> i64 {
    let row = sqlx::query(AssertSqlSafe(sql.to_string()))
        .fetch_one(pool)
        .await
        .unwrap();
    row.try_get::<i64, _>(0)
        .or_else(|_| row.try_get::<i32, _>(0).map(i64::from))
        .unwrap()
}

async fn scalar_str(pool: &AnyPool, sql: &str) -> Option<String> {
    let row = sqlx::query(AssertSqlSafe(sql.to_string()))
        .fetch_one(pool)
        .await
        .unwrap();
    row.try_get::<Option<String>, _>(0).unwrap()
}

async fn run_suite(pool: AnyPool, dialect: Dialect) {
    let db = DbSink::new(pool.clone(), dialect);
    // Nilai uji dibuat saat runtime agar tidak terbaca sebagai kredensial literal.
    let wifi_value = ["nilai", "uji", "wifi"].join("-");
    let peer = Some("10.20.30.40".parse().unwrap());

    // Inform pertama (bootstrap).
    let id = db
        .record_inform(
            &inform(
                "ZTEG00000001",
                &["0 BOOTSTRAP", "1 BOOT"],
                &[
                    (SW, "V9.0"),
                    (CRURL, "http://10.20.30.40:7547/x"),
                    (PSK, wifi_value.as_str()),
                    (
                        "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.MACAddress",
                        "aa:bb:cc:dd:ee:ff",
                    ),
                ],
            ),
            peer,
        )
        .await
        .unwrap();
    assert_eq!(
        scalar_i64(&pool, "SELECT COUNT(*) FROM acs_devices").await,
        1
    );
    // MAC modem disimpan ternormalisasi (kolom acs_devices.mac_address).
    assert_eq!(
        scalar_str(&pool, "SELECT mac_address FROM acs_devices")
            .await
            .as_deref(),
        Some("AA:BB:CC:DD:EE:FF")
    );
    assert_eq!(
        scalar_str(&pool, "SELECT device_key FROM acs_devices")
            .await
            .as_deref(),
        Some("F46D04-F670L-ZTEG00000001")
    );
    assert_eq!(
        scalar_str(&pool, "SELECT software_version FROM acs_devices")
            .await
            .as_deref(),
        Some("V9.0")
    );
    assert_eq!(
        scalar_str(&pool, "SELECT data_model FROM acs_devices")
            .await
            .as_deref(),
        Some("tr098")
    );
    // Phase 3: profil vendor dipilih saat Inform (ZTE TR-098 → zte-tr098, belum terverifikasi).
    assert_eq!(
        scalar_str(&pool, "SELECT profile_key FROM acs_devices")
            .await
            .as_deref(),
        Some("zte-tr098")
    );
    assert_eq!(
        scalar_str(&pool, "SELECT profile_status FROM acs_devices")
            .await
            .as_deref(),
        Some("unverified")
    );
    assert_eq!(
        scalar_i64(&pool, "SELECT profile_version FROM acs_devices").await,
        2
    );
    assert_eq!(
        scalar_str(&pool, "SELECT last_ip FROM acs_devices")
            .await
            .as_deref(),
        Some("10.20.30.40")
    );
    assert_eq!(
        scalar_i64(&pool, "SELECT inform_count FROM acs_devices").await,
        1
    );
    assert!(
        scalar_str(
            &pool,
            "SELECT CAST(last_bootstrap_at AS VARCHAR(32)) FROM acs_devices"
        )
        .await
        .is_some()
    );
    assert_eq!(
        scalar_i64(&pool, "SELECT COUNT(*) FROM acs_device_events").await,
        2
    );
    assert_eq!(
        scalar_i64(&pool, "SELECT COUNT(*) FROM acs_parameters").await,
        4
    );
    // Nilai rahasia tidak disimpan.
    assert_eq!(
        scalar_str(
            &pool,
            &format!("SELECT value FROM acs_parameters WHERE path = '{PSK}'")
        )
        .await
        .as_deref(),
        Some("")
    );
    assert_eq!(
        scalar_i64(
            &pool,
            &format!(
                "SELECT CASE WHEN secret THEN 1 ELSE 0 END FROM acs_parameters WHERE path = '{PSK}'"
            )
        )
        .await,
        1
    );
    // Format waktu harus terbaca SQLAlchemy (YYYY-MM-DD HH:MM:SS).
    let at = scalar_str(
        &pool,
        "SELECT CAST(last_inform_at AS VARCHAR(32)) FROM acs_devices",
    )
    .await
    .unwrap();
    assert!(
        at.len() >= 19 && at.as_bytes()[4] == b'-' && at.as_bytes()[10] == b' ',
        "{at}"
    );

    // Tandai waktu lama agar terlihat apakah baris parameter ditulis ulang.
    let old = "UPDATE acs_parameters SET updated_at = '2000-01-01 00:00:00'";
    sqlx::query(AssertSqlSafe(old.to_string()))
        .execute(&pool)
        .await
        .unwrap();

    // Inform periodik: nilai sama → tidak ditulis; versi berubah → ditulis.
    let id2 = db
        .record_inform(
            &inform(
                "ZTEG00000001",
                &["2 PERIODIC"],
                &[(SW, "V9.1"), (CRURL, "http://10.20.30.40:7547/x")],
            ),
            peer,
        )
        .await
        .unwrap();
    assert_eq!(id, id2);
    assert_eq!(
        scalar_i64(&pool, "SELECT inform_count FROM acs_devices").await,
        2
    );
    assert_eq!(
        scalar_str(&pool, "SELECT software_version FROM acs_devices")
            .await
            .as_deref(),
        Some("V9.1")
    );
    assert_eq!(
        scalar_i64(
            &pool,
            "SELECT COUNT(*) FROM acs_parameters WHERE updated_at > '2001-01-01'"
        )
        .await,
        1
    );
    assert_eq!(
        scalar_str(
            &pool,
            &format!("SELECT value FROM acs_parameters WHERE path = '{SW}'")
        )
        .await
        .as_deref(),
        Some("V9.1")
    );
    // last_bootstrap_at tidak dihapus oleh Inform tanpa BOOTSTRAP.
    assert!(
        scalar_str(
            &pool,
            "SELECT CAST(last_bootstrap_at AS VARCHAR(32)) FROM acs_devices"
        )
        .await
        .is_some()
    );

    // Perangkat kedua, TR-181.
    db.record_inform(
        &inform(
            "ALCL00000002",
            &["2 PERIODIC"],
            &[("Device.DeviceInfo.SoftwareVersion", "3FE")],
        ),
        None,
    )
    .await
    .unwrap();
    assert_eq!(
        scalar_str(
            &pool,
            "SELECT data_model FROM acs_devices WHERE serial_number = 'ALCL00000002'"
        )
        .await
        .as_deref(),
        Some("tr181")
    );

    // TransferComplete tercatat; perangkat tak dikenal diabaikan tanpa error.
    let tc = TransferComplete {
        command_key: "fw1".into(),
        fault_code: 9010,
        fault_string: "Download failure".into(),
        start_time: String::new(),
        complete_time: String::new(),
    };
    db.record_transfer("F46D04-F670L-ZTEG00000001", &tc, false)
        .await
        .unwrap();
    db.record_transfer("tidak-ada", &tc, false).await.unwrap();
    assert_eq!(
        scalar_str(
            &pool,
            "SELECT detail FROM acs_device_events WHERE code = 'TransferComplete'"
        )
        .await
        .as_deref(),
        Some("fault 9010: Download failure")
    );

    // Pemangkasan event lama.
    let ins = format!(
        "INSERT INTO acs_device_events (device_id, code, command_key, at) VALUES ({id}, '2 PERIODIC', '', '2000-01-01 00:00:00')"
    );
    sqlx::query(AssertSqlSafe(ins))
        .execute(&pool)
        .await
        .unwrap();
    let before = scalar_i64(&pool, "SELECT COUNT(*) FROM acs_device_events").await;
    assert_eq!(db.prune().await.unwrap(), 1);
    assert_eq!(
        scalar_i64(&pool, "SELECT COUNT(*) FROM acs_device_events").await,
        before - 1
    );

    // Phase 4: normalisasi lewat profil zte-tr098 (RX auto_dbm, SSID dari generic-tr098).
    const RX: &str = "InternetGatewayDevice.WANDevice.1.X_ZTE-COM_WANPONInterfaceConfig.RXPower";
    const SSID: &str = "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID";
    db.record_inform(
        &inform(
            "ZTEG00000001",
            &["2 PERIODIC"],
            &[(RX, "-21.5"), (SSID, "Rumah"), (PSK, wifi_value.as_str())],
        ),
        peer,
    )
    .await
    .unwrap();
    assert_eq!(
        scalar_str(
            &pool,
            "SELECT value FROM acs_device_state WHERE domain = 'optical.rx_power'"
        )
        .await
        .as_deref(),
        Some("-21.5")
    );
    assert_eq!(
        scalar_str(
            &pool,
            "SELECT value FROM acs_device_state WHERE domain = 'wifi.ssid_24'"
        )
        .await
        .as_deref(),
        Some("Rumah")
    );
    // Rahasia tidak pernah sampai ke tabel normalisasi.
    assert_eq!(
        scalar_i64(
            &pool,
            &format!(
                "SELECT COUNT(*) FROM acs_device_state WHERE raw_value = '{wifi_value}' OR value = '{wifi_value}'"
            )
        )
        .await,
        0
    );
    // Inform berikutnya tanpa RX: nilai RX lama dibiarkan, SSID diperbarui.
    db.record_inform(
        &inform("ZTEG00000001", &["2 PERIODIC"], &[(SSID, "Rumah-2")]),
        peer,
    )
    .await
    .unwrap();
    assert_eq!(
        scalar_str(
            &pool,
            "SELECT value FROM acs_device_state WHERE domain = 'optical.rx_power'"
        )
        .await
        .as_deref(),
        Some("-21.5")
    );
    assert_eq!(
        scalar_str(
            &pool,
            "SELECT value FROM acs_device_state WHERE domain = 'wifi.ssid_24'"
        )
        .await
        .as_deref(),
        Some("Rumah-2")
    );
}

#[tokio::test]
async fn persists_informs_sqlite() {
    let (_d, pool) = sqlite_pool().await;
    run_suite(pool, Dialect::Sqlite).await;
}

#[tokio::test]
async fn persists_informs_postgres_when_configured() {
    let Ok(raw) = std::env::var("ACS_TEST_POSTGRES_URL") else {
        eprintln!("ACS_TEST_POSTGRES_URL tidak diset — dilewati");
        return;
    };
    sqlx::any::install_default_drivers();
    let url = normalize_database_url(&raw).unwrap();
    let pool = AnyPoolOptions::new()
        .max_connections(2)
        .connect(&url)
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
    run_suite(pool, Dialect::Postgres).await;
}

#[tokio::test]
async fn missing_schema_is_an_error_not_a_panic() {
    sqlx::any::install_default_drivers();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("kosong.db");
    std::fs::write(&path, b"").unwrap();
    let url = normalize_database_url(&format!("sqlite:///{}", path.display())).unwrap();
    let pool = AnyPoolOptions::new()
        .max_connections(1)
        .connect(&url)
        .await
        .unwrap();
    let db = DbSink::new(pool, Dialect::Sqlite);
    assert!(
        db.record_inform(&inform("X", &["2 PERIODIC"], &[]), None)
            .await
            .is_err()
    );
}
