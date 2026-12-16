//! Penyimpanan Inform ke tabel `acs_*` di DB NMS (skema milik NMS:
//! `backend/models.py`, DDL uji di `acs/schema/`).
//!
//! Waktu disimpan UTC naif, sama dengan kolom `db.DateTime` NMS. SQL berbeda
//! sedikit antar dialek (placeholder, ekspresi waktu), jadi dibangun per dialek.

use std::net::IpAddr;
use std::time::Duration;

// SQL di modul ini dirakit hanya dari konstanta + ekspresi dialek (tanpa input
// pengguna); nilai selalu lewat bind. Karena itu ditandai `AssertSqlSafe`.
use sqlx::{Any, AnyPool, AssertSqlSafe, Row, Transaction};

use crate::cwmp::model::{Inform, ParamValue, TransferComplete};
use crate::cwmp::session::{BoxFut, EventSink};
use crate::profiles::{DataModel, DeviceId};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Dialect {
    Sqlite,
    Postgres,
}

impl Dialect {
    pub fn from_url(url: &str) -> Self {
        if url.starts_with("postgres") {
            Dialect::Postgres
        } else {
            Dialect::Sqlite
        }
    }

    /// Waktu sekarang (UTC, tanpa zona) sebagai ekspresi SQL.
    pub(crate) fn now(self) -> &'static str {
        match self {
            Dialect::Sqlite => "strftime('%Y-%m-%d %H:%M:%S','now')",
            Dialect::Postgres => "(NOW() AT TIME ZONE 'UTC')",
        }
    }

    pub(crate) fn days_ago(self, days: u32) -> String {
        match self {
            Dialect::Sqlite => format!("strftime('%Y-%m-%d %H:%M:%S','now','-{days} days')"),
            Dialect::Postgres => format!("((NOW() AT TIME ZONE 'UTC') - INTERVAL '{days} days')"),
        }
    }

    /// Waktu sekarang − `secs` detik (UTC, tanpa zona). `secs` angka, bukan input teks.
    pub(crate) fn secs_ago(self, secs: u64) -> String {
        match self {
            Dialect::Sqlite => format!("strftime('%Y-%m-%d %H:%M:%S','now','-{secs} seconds')"),
            Dialect::Postgres => {
                format!("((NOW() AT TIME ZONE 'UTC') - INTERVAL '{secs} seconds')")
            }
        }
    }

    /// Waktu sekarang + `secs` detik (UTC, tanpa zona). `secs` angka, bukan input teks.
    pub(crate) fn in_secs(self, secs: u64) -> String {
        match self {
            Dialect::Sqlite => format!("strftime('%Y-%m-%d %H:%M:%S','now','+{secs} seconds')"),
            Dialect::Postgres => {
                format!("((NOW() AT TIME ZONE 'UTC') + INTERVAL '{secs} seconds')")
            }
        }
    }

    /// Kolom waktu sebagai teks `YYYY-MM-DD HH:MM:SS` (driver Any tidak membaca TIMESTAMP PostgreSQL).
    pub(crate) fn ts(self, col: &str) -> String {
        match self {
            Dialect::Sqlite => format!("substr(CAST({col} AS TEXT), 1, 19)"),
            Dialect::Postgres => format!("to_char({col}, 'YYYY-MM-DD HH24:MI:SS')"),
        }
    }

    /// Placeholder ke-`n` (mulai 1).
    fn p(self, n: usize) -> String {
        match self {
            Dialect::Sqlite => format!("?{n}"),
            Dialect::Postgres => format!("${n}"),
        }
    }

    pub(crate) fn sql(self, template: &str) -> String {
        // Template memakai $1..$n; SQLite memakai ?1..?n.
        let mut out = template.replace("{now}", self.now());
        if self == Dialect::Sqlite {
            for n in (1..=20).rev() {
                out = out.replace(&format!("${n}"), &self.p(n));
            }
        }
        out
    }
}

/// Batas jumlah parameter Inform yang disimpan per Inform (Inform normal < 50).
pub const MAX_INFORM_PARAMS: usize = 500;
pub const EVENT_RETENTION_DAYS: u32 = 30;

/// Path yang nilainya rahasia: nilainya tidak disimpan maupun dicatat.
pub fn is_secret_path(path: &str) -> bool {
    let leaf = path.rsplit('.').next().unwrap_or(path).to_ascii_lowercase();
    leaf.contains("password")
        || leaf.contains("passphrase")
        || leaf.contains("presharedkey")
        || leaf.contains("pwd")
        || leaf.contains("token")
        || leaf.contains("community")
        || leaf.starts_with("wepkey")
        || leaf.ends_with("secret")
}

/// MAC modem dari parameter `...MACAddress`, dinormalkan `AA:BB:CC:DD:EE:FF`.
/// Urutan prioritas: WAN PPP, WAN IP, Ethernet.Link / Ethernet.Interface (TR-181), lalu LAN.
/// Nol semua / broadcast ditolak. `None` bila tidak ada yang valid.
pub fn pick_mac(params: &[ParamValue]) -> Option<String> {
    fn rank(name: &str) -> Option<u8> {
        if !name.ends_with(".MACAddress") {
            return None;
        }
        Some(if name.contains(".WANPPPConnection.") {
            0
        } else if name.contains(".WANIPConnection.") {
            1
        } else if name.starts_with("Device.Ethernet.Link.") {
            2
        } else if name.starts_with("Device.Ethernet.Interface.") {
            3
        } else if name.contains(".LANEthernetInterfaceConfig.") {
            4
        } else {
            return None;
        })
    }
    fn normalize(v: &str) -> Option<String> {
        let hex: String = v
            .chars()
            .filter(|c| !matches!(c, ':' | '-' | '.' | ' '))
            .collect();
        if hex.len() != 12 || !hex.chars().all(|c| c.is_ascii_hexdigit()) {
            return None;
        }
        let up = hex.to_ascii_uppercase();
        if up == "000000000000" || up == "FFFFFFFFFFFF" {
            return None;
        }
        Some(
            up.as_bytes()
                .chunks(2)
                .map(|c| std::str::from_utf8(c).unwrap_or("00"))
                .collect::<Vec<_>>()
                .join(":"),
        )
    }
    params
        .iter()
        .filter_map(|p| Some((rank(&p.name)?, normalize(&p.value)?)))
        .min_by_key(|(r, _)| *r)
        .map(|(_, m)| m)
}

/// Simpan MAC ke `acs_devices.mac_address` (hanya bila berubah). Sengaja di luar transaksi Inform
/// dan tidak pernah gagal: kolom ditambah NMS saat start, dan Inform tidak boleh gagal karenanya.
pub(crate) async fn store_mac(pool: &AnyPool, d: Dialect, device_id: i64, params: &[ParamValue]) {
    let Some(mac) = pick_mac(params) else { return };
    let sql = d.sql(
        "UPDATE acs_devices SET mac_address = $1 WHERE id = $2 AND (mac_address IS NULL OR mac_address <> $1)",
    );
    if let Err(e) = sqlx::query(AssertSqlSafe(sql))
        .bind(mac)
        .bind(device_id)
        .execute(pool)
        .await
    {
        tracing::warn!(device_id, error = %e, "gagal menyimpan MAC modem");
    }
}

fn data_model(params: &[ParamValue]) -> Option<&'static str> {
    params.iter().find_map(|p| {
        if p.name.starts_with("InternetGatewayDevice.") {
            Some("tr098")
        } else if p.name.starts_with("Device.") {
            Some("tr181")
        } else {
            None
        }
    })
}

fn param_suffix<'a>(params: &'a [ParamValue], suffix: &str) -> Option<&'a str> {
    params
        .iter()
        .find(|p| p.name.ends_with(suffix))
        .map(|p| p.value.as_str())
        .filter(|v| !v.is_empty())
}

fn clip(s: &str, max: usize) -> String {
    s.chars().take(max).collect()
}

pub struct DbSink {
    pool: AnyPool,
    dialect: Dialect,
}

impl DbSink {
    pub fn new(pool: AnyPool, dialect: Dialect) -> Self {
        Self { pool, dialect }
    }

    pub async fn record_inform(
        &self,
        i: &Inform,
        peer: Option<IpAddr>,
    ) -> Result<i64, sqlx::Error> {
        let d = self.dialect;
        let mut tx = self.pool.begin().await?;
        let booted = i.has_event("1 BOOT");
        // Profil dipilih ulang tiap Inform (murah, di memori): profil baru setelah update
        // layanan langsung berlaku. Data model tak terbaca → profil lama dipertahankan.
        let dm = data_model(&i.params);
        let profile = match (dm.and_then(DataModel::parse), crate::profiles::builtin()) {
            (Some(dm), Ok(set)) => Some(set.select(DeviceId {
                oui: &i.device.oui,
                product_class: &i.device.product_class,
                manufacturer: &i.device.manufacturer,
                data_model: dm,
            })),
            _ => None,
        };
        let bootstrap = i.has_event("0 BOOTSTRAP");
        let sql = d.sql(
            "INSERT INTO acs_devices (device_key, oui, product_class, serial_number, manufacturer, model_name, \
             software_version, hardware_version, data_model, conn_req_url, last_ip, inform_count, \
             first_seen_at, last_inform_at, last_boot_at, last_bootstrap_at, \
             profile_key, profile_version, profile_status) \
             VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, 1, {now}, {now}, \
               CASE WHEN $12 = 1 THEN {now} ELSE NULL END, CASE WHEN $13 = 1 THEN {now} ELSE NULL END, \
               $14, $15, $16) \
             ON CONFLICT (device_key) DO UPDATE SET \
               manufacturer = excluded.manufacturer, \
               model_name = COALESCE(excluded.model_name, acs_devices.model_name), \
               software_version = COALESCE(excluded.software_version, acs_devices.software_version), \
               hardware_version = COALESCE(excluded.hardware_version, acs_devices.hardware_version), \
               data_model = COALESCE(excluded.data_model, acs_devices.data_model), \
               conn_req_url = COALESCE(excluded.conn_req_url, acs_devices.conn_req_url), \
               last_ip = excluded.last_ip, \
               inform_count = acs_devices.inform_count + 1, \
               last_inform_at = excluded.last_inform_at, \
               last_boot_at = COALESCE(excluded.last_boot_at, acs_devices.last_boot_at), \
               last_bootstrap_at = COALESCE(excluded.last_bootstrap_at, acs_devices.last_bootstrap_at), \
               profile_key = COALESCE(excluded.profile_key, acs_devices.profile_key), \
               profile_version = COALESCE(excluded.profile_version, acs_devices.profile_version), \
               profile_status = COALESCE(excluded.profile_status, acs_devices.profile_status) \
             RETURNING id",
        );
        let row = sqlx::query(AssertSqlSafe(sql.clone()))
            .bind(clip(&i.device.key(), 200))
            .bind(clip(&i.device.oui, 16))
            .bind(clip(&i.device.product_class, 64))
            .bind(clip(&i.device.serial_number, 64))
            .bind(clip(&i.device.manufacturer, 128))
            .bind(param_suffix(&i.params, "DeviceInfo.ModelName").map(|v| clip(v, 128)))
            .bind(param_suffix(&i.params, "DeviceInfo.SoftwareVersion").map(|v| clip(v, 128)))
            .bind(param_suffix(&i.params, "DeviceInfo.HardwareVersion").map(|v| clip(v, 128)))
            .bind(dm)
            .bind(
                param_suffix(&i.params, "ManagementServer.ConnectionRequestURL")
                    .map(|v| clip(v, 512)),
            )
            .bind(peer.map(|p| p.to_string()))
            .bind(i32::from(booted))
            .bind(i32::from(bootstrap))
            .bind(profile.map(|p| p.key.clone()))
            .bind(profile.map(|p| i64::from(p.version)))
            .bind(profile.map(|p| p.status.as_str()))
            .fetch_one(&mut *tx)
            .await?;
        let id = row_id(&row)?;

        for e in &i.events {
            insert_event(&mut tx, d, id, &e.code, &e.command_key, None).await?;
        }
        upsert_params(
            &mut tx,
            d,
            id,
            &i.params[..i.params.len().min(MAX_INFORM_PARAMS)],
        )
        .await?;
        store_state(
            &mut tx,
            d,
            id,
            &i.params[..i.params.len().min(MAX_INFORM_PARAMS)],
        )
        .await?;
        tx.commit().await?;
        store_mac(&self.pool, d, id, &i.params).await;
        Ok(id)
    }

    pub async fn record_transfer(
        &self,
        device_key: &str,
        tc: &TransferComplete,
        autonomous: bool,
    ) -> Result<(), sqlx::Error> {
        let d = self.dialect;
        let mut tx = self.pool.begin().await?;
        let row = sqlx::query(AssertSqlSafe(
            d.sql("SELECT id FROM acs_devices WHERE device_key = $1"),
        ))
        .bind(device_key)
        .fetch_optional(&mut *tx)
        .await?;
        let Some(row) = row else { return Ok(()) };
        let id = row_id(&row)?;
        let detail = if tc.fault_code == 0 {
            "ok".to_string()
        } else {
            clip(
                &format!("fault {}: {}", tc.fault_code, tc.fault_string),
                256,
            )
        };
        let code = if autonomous {
            "AutonomousTransferComplete"
        } else {
            "TransferComplete"
        };
        insert_event(&mut tx, d, id, code, &tc.command_key, Some(&detail)).await?;
        tx.commit().await
    }

    /// Membuang event lebih tua dari retensi. Mengembalikan jumlah baris.
    pub async fn prune(&self) -> Result<u64, sqlx::Error> {
        let sql = format!(
            "DELETE FROM acs_device_events WHERE at < {}",
            self.dialect.days_ago(EVENT_RETENTION_DAYS)
        );
        Ok(sqlx::query(AssertSqlSafe(sql.clone()))
            .execute(&self.pool)
            .await?
            .rows_affected())
    }
}

pub fn row_id(row: &sqlx::any::AnyRow) -> Result<i64, sqlx::Error> {
    // PostgreSQL INTEGER → i32, SQLite → i64.
    row.try_get::<i64, _>(0)
        .or_else(|_| row.try_get::<i32, _>(0).map(i64::from))
}

/// Setujui perangkat (kebijakan `known_only`): buat baris `acs_devices` tanpa Inform.
/// `Ok(None)` = sudah terdaftar (tidak diubah). Data lengkap terisi saat Inform pertama.
pub async fn approve_device(
    pool: &AnyPool,
    d: Dialect,
    id: &crate::cwmp::model::DeviceId,
    by: Option<&str>,
) -> Result<Option<i64>, sqlx::Error> {
    let mut tx = pool.begin().await?;
    let key = clip(&id.key(), 200);
    let exists = sqlx::query(AssertSqlSafe(
        d.sql("SELECT id FROM acs_devices WHERE device_key = $1"),
    ))
    .bind(&key)
    .fetch_optional(&mut *tx)
    .await?;
    if exists.is_some() {
        return Ok(None);
    }
    let row = sqlx::query(AssertSqlSafe(d.sql(
        "INSERT INTO acs_devices (device_key, oui, product_class, serial_number, manufacturer, inform_count, first_seen_at) \
         VALUES ($1, $2, $3, $4, $5, 0, {now}) RETURNING id",
    )))
    .bind(&key)
    .bind(clip(&id.oui, 16))
    .bind(clip(&id.product_class, 64))
    .bind(clip(&id.serial_number, 64))
    .bind(clip(&id.manufacturer, 128))
    .fetch_one(&mut *tx)
    .await?;
    let device_id = row_id(&row)?;
    let detail = by.map(|b| format!("disetujui oleh {}", clip(b, 64)));
    insert_event(
        &mut tx,
        d,
        device_id,
        "ENROLMENT APPROVED",
        "",
        detail.as_deref(),
    )
    .await?;
    tx.commit().await?;
    Ok(Some(device_id))
}

/// Catat satu event perangkat di luar sesi CWMP (mis. Connection Request).
pub async fn record_event(
    pool: &AnyPool,
    d: Dialect,
    device_id: i64,
    code: &str,
    detail: &str,
) -> Result<(), sqlx::Error> {
    let mut tx = pool.begin().await?;
    insert_event(&mut tx, d, device_id, code, "", Some(detail)).await?;
    tx.commit().await
}

async fn insert_event(
    tx: &mut Transaction<'_, Any>,
    d: Dialect,
    device_id: i64,
    code: &str,
    command_key: &str,
    detail: Option<&str>,
) -> Result<(), sqlx::Error> {
    sqlx::query(AssertSqlSafe(d.sql("INSERT INTO acs_device_events (device_id, code, command_key, detail, at) VALUES ($1, $2, $3, $4, {now})")))
        .bind(device_id)
        .bind(clip(code, 64))
        .bind(clip(command_key, 64))
        .bind(detail.map(|s| clip(s, 256)))
        .execute(&mut **tx)
        .await?;
    Ok(())
}

/// Upsert yang hanya menulis baris bila nilai/tipe berubah.
pub(crate) async fn upsert_params(
    tx: &mut Transaction<'_, Any>,
    d: Dialect,
    device_id: i64,
    params: &[ParamValue],
) -> Result<(), sqlx::Error> {
    let sql = d.sql(
        "INSERT INTO acs_parameters (device_id, path, value, xsd_type, secret, updated_at) \
         VALUES ($1, $2, $3, $4, $5, {now}) \
         ON CONFLICT (device_id, path) DO UPDATE SET value = excluded.value, xsd_type = excluded.xsd_type, \
           secret = excluded.secret, updated_at = excluded.updated_at \
         WHERE acs_parameters.value <> excluded.value OR acs_parameters.xsd_type <> excluded.xsd_type \
           OR acs_parameters.secret <> excluded.secret",
    );
    crate::connreq::learn_from_params(device_id, params);
    for p in params {
        if p.name.is_empty() || p.name.len() > 256 {
            continue;
        }
        let secret = is_secret_path(&p.name);
        sqlx::query(AssertSqlSafe(sql.clone()))
            .bind(device_id)
            .bind(p.name.as_str())
            .bind(if secret { "" } else { p.value.as_str() })
            .bind(clip(&p.xsd_type, 32))
            .bind(secret)
            .execute(&mut **tx)
            .await?;
    }
    Ok(())
}

/// Normalisasi parameter yang baru masuk memakai profil perangkat (dibaca di transaksi yang
/// sama, jadi profil yang baru dipilih Inform ini sudah berlaku) lalu upsert `acs_device_state`.
/// Profil tidak ada/tidak dikenal → tidak ada yang ditulis.
pub(crate) async fn store_state(
    tx: &mut Transaction<'_, Any>,
    d: Dialect,
    device_id: i64,
    params: &[ParamValue],
) -> Result<usize, sqlx::Error> {
    let Ok(set) = crate::profiles::builtin() else {
        return Ok(0);
    };
    let row = sqlx::query(AssertSqlSafe(
        d.sql("SELECT profile_key FROM acs_devices WHERE id = $1"),
    ))
    .bind(device_id)
    .fetch_optional(&mut **tx)
    .await?;
    let key: Option<String> = row.and_then(|r| r.try_get::<Option<String>, _>(0).ok().flatten());
    let Some((profile, spec)) = key
        .as_deref()
        .and_then(|k| Some((set.get(k)?, set.params(k)?)))
    else {
        return Ok(0);
    };
    let states = crate::normalize::normalize(spec, params);
    let sql = d.sql(
        "INSERT INTO acs_device_state (device_id, domain, raw_path, raw_value, value, unit, encoding, \
           valid, note, profile_key, profile_version, updated_at) \
         VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, {now}) \
         ON CONFLICT (device_id, domain) DO UPDATE SET raw_path = excluded.raw_path, \
           raw_value = excluded.raw_value, value = excluded.value, unit = excluded.unit, \
           encoding = excluded.encoding, valid = excluded.valid, note = excluded.note, \
           profile_key = excluded.profile_key, profile_version = excluded.profile_version, \
           updated_at = excluded.updated_at",
    );
    for st in &states {
        sqlx::query(AssertSqlSafe(sql.clone()))
            .bind(device_id)
            .bind(st.domain.as_str())
            .bind(clip(&st.raw_path, 256))
            .bind(clip(&st.raw_value, 1024))
            .bind(st.value.as_deref())
            .bind(st.unit)
            .bind(st.encoding)
            .bind(st.valid)
            .bind(st.note)
            .bind(profile.key.as_str())
            .bind(i64::from(profile.version))
            .execute(&mut **tx)
            .await?;
    }
    Ok(states.len())
}

/// `EventSink` yang menyimpan ke DB. Kegagalan DB tidak memutus sesi CWMP
/// (modem tetap mendapat InformResponse); dicatat di log dan metrik.
pub struct DbEventSink {
    pub db: DbSink,
    pub failures: std::sync::atomic::AtomicU64,
}

impl DbEventSink {
    pub fn new(db: DbSink) -> Self {
        Self {
            db,
            failures: Default::default(),
        }
    }
}

impl DbEventSink {
    pub async fn device_exists(&self, device_key: &str) -> Result<bool, sqlx::Error> {
        let sql = self
            .db
            .dialect
            .sql("SELECT 1 FROM acs_devices WHERE device_key = $1");
        Ok(sqlx::query(AssertSqlSafe(sql))
            .bind(device_key)
            .fetch_optional(&self.db.pool)
            .await?
            .is_some())
    }
}

impl EventSink for DbEventSink {
    fn is_known<'a>(&'a self, device_key: &'a str) -> BoxFut<'a, Result<bool, ()>> {
        Box::pin(async move {
            self.device_exists(device_key).await.map_err(|e| {
                tracing::error!(device = device_key, error = %e, "gagal memeriksa pendaftaran perangkat");
            })
        })
    }

    fn inform<'a>(&'a self, i: &'a Inform, peer: Option<IpAddr>) -> BoxFut<'a, ()> {
        Box::pin(async move {
            let mut res = self.db.record_inform(i, peer).await;
            // Terkunci oleh penulis lain (mis. sync OLT): coba sekali lagi setelah jeda singkat.
            if matches!(&res, Err(e) if crate::db::is_busy(e)) {
                tokio::time::sleep(Duration::from_secs(1)).await;
                res = self.db.record_inform(i, peer).await;
            }
            match res {
                Ok(id) => tracing::debug!(device = %i.device.key(), id, "inform tersimpan"),
                Err(e) => {
                    self.failures
                        .fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                    tracing::error!(device = %i.device.key(), error = %e, "gagal menyimpan inform");
                }
            }
        })
    }

    fn transfer_complete<'a>(
        &'a self,
        device_key: &'a str,
        tc: &'a TransferComplete,
        autonomous: bool,
    ) -> BoxFut<'a, ()> {
        Box::pin(async move {
            if let Err(e) = self.db.record_transfer(device_key, tc, autonomous).await {
                self.failures
                    .fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                tracing::error!(device = device_key, error = %e, "gagal menyimpan transfer complete");
            }
        })
    }
}

/// Memangkas event lama tiap jam.
pub fn spawn_pruner(db: std::sync::Arc<DbEventSink>) -> tokio::task::JoinHandle<()> {
    tokio::spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(3600));
        loop {
            tick.tick().await;
            match db.db.prune().await {
                Ok(0) => {}
                Ok(n) => tracing::info!(rows = n, "event ACS lama dipangkas"),
                Err(e) => tracing::warn!(error = %e, "gagal memangkas event ACS"),
            }
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn secret_paths() {
        assert!(is_secret_path(
            "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1.KeyPassphrase"
        ));
        assert!(is_secret_path(
            "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1.PreSharedKey"
        ));
        assert!(is_secret_path(
            "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.Password"
        ));
        assert!(is_secret_path(
            "Device.WiFi.AccessPoint.1.Security.KeyPassphrase"
        ));
        assert!(is_secret_path(
            "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.WEPKey.1.WEPKey"
        ));
        assert!(!is_secret_path(
            "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID"
        ));
        assert!(!is_secret_path(
            "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.Username"
        ));
    }

    #[test]
    fn dialect_sql() {
        assert_eq!(
            Dialect::Sqlite.sql("a = $1 AND b = $12"),
            "a = ?1 AND b = ?12"
        );
        assert_eq!(
            Dialect::Postgres.sql("a = $1, t = {now}"),
            "a = $1, t = (NOW() AT TIME ZONE 'UTC')"
        );
        assert_eq!(Dialect::from_url("postgres://x"), Dialect::Postgres);
        assert_eq!(Dialect::from_url("sqlite:///x.db?mode=rw"), Dialect::Sqlite);
    }
}

#[cfg(test)]
mod mac_tests {
    use super::*;

    fn pv(n: &str, v: &str) -> ParamValue {
        ParamValue {
            name: n.into(),
            value: v.into(),
            xsd_type: "string".into(),
        }
    }

    #[test]
    fn picks_wan_ppp_first_and_normalizes() {
        let p = [
            pv(
                "InternetGatewayDevice.LANDevice.1.LANEthernetInterfaceConfig.1.MACAddress",
                "11:11:11:11:11:11",
            ),
            pv(
                "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANIPConnection.1.MACAddress",
                "22-22-22-22-22-22",
            ),
            pv(
                "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1.MACAddress",
                "aabb.ccdd.eeff",
            ),
        ];
        assert_eq!(pick_mac(&p).as_deref(), Some("AA:BB:CC:DD:EE:FF"));
    }

    #[test]
    fn rejects_invalid_and_unknown_paths() {
        assert_eq!(
            pick_mac(&[pv("A.WANPPPConnection.1.MACAddress", "00:00:00:00:00:00")]),
            None
        );
        assert_eq!(
            pick_mac(&[pv("A.WANPPPConnection.1.MACAddress", "xyz")]),
            None
        );
        assert_eq!(
            pick_mac(&[pv("A.WLANConfiguration.1.MACAddress", "AA:BB:CC:DD:EE:FF")]),
            None
        );
        assert_eq!(pick_mac(&[]), None);
    }

    #[test]
    fn tr181_ethernet_link_beats_interface() {
        let p = [
            pv(
                "Device.Ethernet.Interface.1.MACAddress",
                "AA:AA:AA:AA:AA:01",
            ),
            pv("Device.Ethernet.Link.1.MACAddress", "AA:AA:AA:AA:AA:02"),
        ];
        assert_eq!(pick_mac(&p).as_deref(), Some("AA:AA:AA:AA:AA:02"));
    }
}
