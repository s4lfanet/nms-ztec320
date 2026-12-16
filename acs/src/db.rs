//! Koneksi database bersama dengan NMS (SQLite atau PostgreSQL).
//! Skema dimiliki Alembic di sisi NMS; layanan ini tidak menjalankan migrasi.

use std::time::Duration;

use sqlx::AnyPool;
use sqlx::any::AnyPoolOptions;

use crate::config::{Config, redact_url};

pub async fn connect(cfg: &Config) -> Result<AnyPool, sqlx::Error> {
    sqlx::any::install_default_drivers();
    let is_sqlite = cfg.database_url.starts_with("sqlite:");
    let pool = AnyPoolOptions::new()
        .max_connections(cfg.db_max_connections)
        .acquire_timeout(Duration::from_secs(5))
        .idle_timeout(Duration::from_secs(300))
        .after_connect(move |conn, _meta| {
            Box::pin(async move {
                if is_sqlite {
                    // Flask juga menulis ke file yang sama: tunggu kunci, jangan langsung gagal.
                    // Mode jurnal (WAL) diatur oleh NMS, tidak diubah dari sini.
                    // 15 dtk: transaksi tulis sync OLT di Flask bisa menahan kunci lebih dari 5 dtk
                    // (log VPS: "database is locked" pada simpan Inform).
                    sqlx::query("PRAGMA busy_timeout = 15000")
                        .execute(&mut *conn)
                        .await?;
                    // Batasi berkas -wal setelah checkpoint (64 MB). Tanpa ini WAL tetap sebesar
                    // puncaknya (benchmark 10 000 CPE: ±190 MB) walau isinya sudah dipindah ke DB.
                    sqlx::query("PRAGMA journal_size_limit = 67108864")
                        .execute(&mut *conn)
                        .await?;
                }
                Ok(())
            })
        })
        // Pool dibuat malas agar layanan tetap hidup (dan /readyz melapor) walau DB belum siap.
        .connect_lazy(&cfg.database_url)?;
    tracing::info!(db = %redact_url(&cfg.database_url), max = cfg.db_max_connections, "pool database disiapkan");
    Ok(pool)
}

/// Kesalahan "database terkunci/sibuk" (SQLite code 5/6, Postgres deadlock/serialisasi).
pub fn is_busy(e: &sqlx::Error) -> bool {
    let m = e.to_string().to_lowercase();
    m.contains("database is locked")
        || m.contains("database table is locked")
        || m.contains("deadlock")
}

/// `SELECT 1` dengan batas waktu; dipakai `/readyz`.
pub async fn ping(pool: &AnyPool) -> Result<(), String> {
    match tokio::time::timeout(
        Duration::from_secs(3),
        sqlx::query("SELECT 1").execute(pool),
    )
    .await
    {
        Ok(Ok(_)) => Ok(()),
        Ok(Err(e)) => Err(e.to_string()),
        Err(_) => Err("timeout".into()),
    }
}

/// Tabel ACS yang harus sudah dibuat NMS (`db.create_all()` / Alembic).
pub const REQUIRED_TABLES: [&str; 4] = [
    "acs_devices",
    "acs_device_events",
    "acs_parameters",
    "acs_device_state",
];

/// Memastikan tabel ACS ada. Mengembalikan nama tabel pertama yang hilang/tidak terbaca.
pub async fn check_schema(pool: &AnyPool) -> Result<(), String> {
    for t in REQUIRED_TABLES {
        let sql = format!("SELECT 1 FROM {t} WHERE 1 = 0");
        // Nama tabel dari konstanta di atas, bukan input.
        match tokio::time::timeout(
            Duration::from_secs(3),
            sqlx::query(sqlx::AssertSqlSafe(sql)).execute(pool),
        )
        .await
        {
            Ok(Ok(_)) => {}
            _ => return Err(t.to_string()),
        }
    }
    Ok(())
}
