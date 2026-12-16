//! Antrean tugas persisten (tabel `acs_tasks`, `acs_task_attempts`).
//!
//! Siklus: `queued` → `running` (diklaim saat sesi perangkat) → `completed` |
//! `failed` | `unknown` | `expired` | `cancelled`. Tugas dikirim pada sesi
//! berikutnya dari perangkat (Inform periodik); Connection Request belum ada.
//!
//! Kebijakan hasil:
//! * Jawaban sukses → `completed` (hasil RPC disimpan sebagai JSON).
//! * Fault 9002/9004 (CPE sibuk/galat internal) → diulang dengan jeda bertingkat.
//! * Fault lain / ProtocolError → `failed`.
//! * Sesi putus sebelum ada jawaban (`Unknown`): perintah baca-saja diulang;
//!   perintah yang mengubah perangkat → `unknown` (TIDAK diulang otomatis —
//!   bisa jadi sudah dijalankan modem).

use std::sync::atomic::{AtomicU64, Ordering};

use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::{AnyPool, AssertSqlSafe, Row};

use crate::crypto::FieldCipher;
use crate::cwmp::model::{AcsRequest, Fault, Response};
use crate::cwmp::session::{BoxFut, Outcome, WorkSource};
use crate::cwmp::write;
use crate::persist::{Dialect, is_secret_path, row_id, upsert_params};

pub const TERMINAL: &[&str] = &["completed", "failed", "unknown", "expired", "cancelled"];
pub const DEFAULT_EXPIRES_SECS: u64 = 7 * 24 * 3600;
pub const MAX_EXPIRES_SECS: u64 = 30 * 24 * 3600;
pub const RUNNING_STALE_SECS: u64 = 600;
const FINISHED_RETENTION_DAYS: u32 = 90;
const RETRYABLE_FAULTS: &[u32] = &[9002, 9004];
const READ_ONLY: &[&str] = &[
    "GetRPCMethods",
    "GetParameterValues",
    "GetParameterNames",
    "GetParameterAttributes",
];

/// Tugas aktif (antre + berjalan) maksimal per modem.
pub const MAX_ACTIVE_PER_DEVICE: i64 = 50;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NewTask {
    pub device_key: String,
    pub request: AcsRequest,
    #[serde(default)]
    pub priority: i32,
    pub expires_in_secs: Option<u64>,
    pub max_attempts: Option<i32>,
    pub idempotency_key: Option<String>,
    pub created_by: Option<String>,
}

#[derive(Debug, thiserror::Error)]
pub enum TaskError {
    #[error("{0}")]
    Invalid(String),
    #[error(
        "tugas berisi nilai rahasia, tetapi kunci enkripsi (CREDENTIAL_ENCRYPTION_KEY/SECRET_KEY) tidak diset"
    )]
    NoKey,
    #[error("antrean modem penuh ({0} tugas aktif); tunggu atau batalkan tugas yang menumpuk")]
    Full(i64),
    #[error("tugas tidak ditemukan")]
    NotFound,
    #[error("status tugas '{0}' tidak dapat diubah")]
    Conflict(String),
    #[error("database: {0}")]
    Db(#[from] sqlx::Error),
}

#[derive(Default)]
pub struct TaskMetrics {
    pub created: AtomicU64,
    pub dispatched: AtomicU64,
    pub completed: AtomicU64,
    pub failed: AtomicU64,
    pub unknown: AtomicU64,
    pub retried: AtomicU64,
    pub expired: AtomicU64,
}

pub struct TaskQueue {
    pool: AnyPool,
    d: Dialect,
    cipher: Option<FieldCipher>,
    /// Membatasi penyimpanan hasil tugas yang berjalan bersamaan. Tanpa ini, ratusan sesi yang
    /// selesai bersamaan (hasil GPV ribuan parameter) berebut pool kecil dan kehabisan waktu
    /// menunggu koneksi — hasilnya hilang dan tugas tersangkut `running`.
    gate: tokio::sync::Semaphore,
    pub metrics: TaskMetrics,
}

/// Apakah permintaan membawa nilai rahasia (password/PSK, kredensial download).
pub fn has_secret(req: &AcsRequest) -> bool {
    match req {
        AcsRequest::SetParameterValues { params, .. } => params
            .iter()
            .any(|p| is_secret_path(&p.name) && !p.value.is_empty()),
        AcsRequest::Download(d) => !d.password.is_empty(),
        AcsRequest::Upload { password, .. } => !password.is_empty(),
        _ => false,
    }
}

/// Salinan permintaan dengan nilai rahasia disamarkan (untuk API & setelah selesai).
pub fn redacted(req: &AcsRequest) -> AcsRequest {
    let mut r = req.clone();
    match &mut r {
        AcsRequest::SetParameterValues { params, .. } => {
            for p in params.iter_mut().filter(|p| is_secret_path(&p.name)) {
                p.value = "***".into();
            }
        }
        AcsRequest::Download(d) if !d.password.is_empty() => d.password = "***".into(),
        AcsRequest::Upload { password, .. } if !password.is_empty() => *password = "***".into(),
        _ => {}
    }
    r
}

struct Decision {
    status: &'static str,
    result: Option<Value>,
    fault: Option<(i64, String)>,
    retry_in: Option<u64>,
    attempt: &'static str,
}

fn decide(rpc: &str, outcome: &Outcome, attempts: i64, max_attempts: i64) -> Decision {
    let can_retry = attempts < max_attempts;
    let backoff = 60u64
        .saturating_mul(1 << (attempts.clamp(1, 7) - 1))
        .min(3600);
    let retry = |attempt: &'static str, f: Option<(i64, String)>| Decision {
        status: "queued",
        result: None,
        fault: f,
        retry_in: Some(backoff),
        attempt,
    };
    match outcome {
        Outcome::Response(r) => Decision {
            status: "completed",
            result: serde_json::to_value(r).ok(),
            fault: None,
            retry_in: None,
            attempt: "response",
        },
        Outcome::Fault(f) => {
            let fault = Some((i64::from(f.code), clip(&fault_text(f), 256)));
            if RETRYABLE_FAULTS.contains(&f.code) && can_retry {
                retry("fault_retry", fault)
            } else {
                Decision {
                    status: "failed",
                    result: serde_json::to_value(f).ok(),
                    fault,
                    retry_in: None,
                    attempt: "fault",
                }
            }
        }
        Outcome::ProtocolError(m) => Decision {
            status: "failed",
            result: None,
            fault: Some((0, clip(m, 256))),
            retry_in: None,
            attempt: "protocol_error",
        },
        Outcome::Unknown(m) => {
            if READ_ONLY.contains(&rpc) && can_retry {
                retry("unknown_retry", Some((0, clip(m, 256))))
            } else {
                Decision {
                    status: "unknown",
                    result: None,
                    fault: Some((0, clip(m, 256))),
                    retry_in: None,
                    attempt: "unknown",
                }
            }
        }
    }
}

fn fault_text(f: &Fault) -> String {
    let mut s = f.string.clone();
    for p in &f.spv_faults {
        s.push_str(&format!("; {} {} {}", p.name, p.code, p.string));
    }
    s
}

fn clip(s: &str, max: usize) -> String {
    s.chars().take(max).collect()
}

fn get_i64(row: &sqlx::any::AnyRow, col: &str) -> i64 {
    row.try_get::<i64, _>(col)
        .or_else(|_| row.try_get::<i32, _>(col).map(i64::from))
        .unwrap_or(0)
}

fn get_opt_i64(row: &sqlx::any::AnyRow, col: &str) -> Option<i64> {
    row.try_get::<Option<i64>, _>(col)
        .ok()
        .flatten()
        .or_else(|| {
            row.try_get::<Option<i32>, _>(col)
                .ok()
                .flatten()
                .map(i64::from)
        })
}

fn get_str(row: &sqlx::any::AnyRow, col: &str) -> Option<String> {
    row.try_get::<Option<String>, _>(col).ok().flatten()
}

impl TaskQueue {
    pub fn new(pool: AnyPool, d: Dialect, cipher: Option<FieldCipher>) -> Self {
        let permits = match d {
            Dialect::Sqlite => 1, // SQLite hanya punya satu penulis; sisanya mengantre
            Dialect::Postgres => 4,
        };
        Self {
            pool,
            d,
            cipher,
            gate: tokio::sync::Semaphore::new(permits),
            metrics: TaskMetrics::default(),
        }
    }

    fn q(&self, template: &str) -> AssertSqlSafe<String> {
        // Template konstan; nilai selalu lewat bind.
        AssertSqlSafe(self.d.sql(template))
    }

    fn select_cols(&self) -> String {
        let d = self.d;
        format!(
            "id, device_key, rpc, payload, CASE WHEN payload_encrypted THEN 1 ELSE 0 END AS enc, status, priority, attempts, \
             max_attempts, {} AS created_at, {} AS claimed_at, {} AS finished_at, {} AS not_before, {} AS expires_at, \
             result, fault_code, fault_string, created_by, idempotency_key",
            d.ts("created_at"),
            d.ts("claimed_at"),
            d.ts("finished_at"),
            d.ts("not_before"),
            d.ts("expires_at")
        )
    }

    fn decode_payload(&self, payload: &str, encrypted: bool) -> Result<AcsRequest, String> {
        let json = if encrypted {
            let c = self
                .cipher
                .as_ref()
                .ok_or("kunci enkripsi tidak tersedia")?;
            c.decrypt(payload)
                .ok_or("payload tidak dapat didekripsi (kunci berbeda?)")?
        } else {
            payload.to_string()
        };
        serde_json::from_str(&json).map_err(|e| format!("payload tidak valid: {e}"))
    }

    fn view(&self, row: &sqlx::any::AnyRow) -> Value {
        let enc = get_i64(row, "enc") == 1;
        let payload = get_str(row, "payload").unwrap_or_default();
        let request = match self.decode_payload(&payload, enc) {
            Ok(r) => serde_json::to_value(redacted(&r)).unwrap_or(Value::Null),
            Err(e) => json!({ "error": e }),
        };
        let result = get_str(row, "result").and_then(|r| serde_json::from_str::<Value>(&r).ok());
        let status = get_str(row, "status").unwrap_or_default();
        json!({
            "id": get_i64(row, "id"),
            "device_key": get_str(row, "device_key"),
            "rpc": get_str(row, "rpc"),
            "request": request,
            "status": status,
            "priority": get_i64(row, "priority"),
            "attempts": get_i64(row, "attempts"),
            "max_attempts": get_i64(row, "max_attempts"),
            "created_at": get_str(row, "created_at"),
            "claimed_at": get_str(row, "claimed_at"),
            "finished_at": get_str(row, "finished_at"),
            "not_before": get_str(row, "not_before"),
            "expires_at": get_str(row, "expires_at"),
            "result": result,
            "fault_code": get_opt_i64(row, "fault_code"),
            "fault_string": get_str(row, "fault_string"),
            "created_by": get_str(row, "created_by"),
            "idempotency_key": get_str(row, "idempotency_key"),
            // Tanpa Connection Request, tugas dikirim saat perangkat Inform berikutnya.
            "delivery": if status == "queued" { "next_inform" } else { "" },
        })
    }

    /// Membuat tugas. `Ok((view, false))` bila `idempotency_key` sudah ada (tugas lama dikembalikan).
    pub async fn create(&self, t: NewTask) -> Result<(Value, bool), TaskError> {
        let key = t.device_key.trim();
        if key.is_empty() || key.len() > 200 {
            return Err(TaskError::Invalid(
                "device_key wajib (≤200 karakter)".into(),
            ));
        }
        write::validate(&t.request).map_err(TaskError::Invalid)?;
        if !(-100..=100).contains(&t.priority) {
            return Err(TaskError::Invalid("priority harus -100..100".into()));
        }
        let max_attempts = t.max_attempts.unwrap_or(3);
        if !(1..=5).contains(&max_attempts) {
            return Err(TaskError::Invalid("max_attempts harus 1..5".into()));
        }
        let expires = t.expires_in_secs.unwrap_or(DEFAULT_EXPIRES_SECS);
        if !(60..=MAX_EXPIRES_SECS).contains(&expires) {
            return Err(TaskError::Invalid(format!(
                "expires_in_secs harus 60..{MAX_EXPIRES_SECS}"
            )));
        }
        if let Some(k) = &t.idempotency_key {
            if k.is_empty() || k.len() > 100 {
                return Err(TaskError::Invalid("idempotency_key 1..100 karakter".into()));
            }
            if let Some(existing) = self.find_by_idempotency(k).await? {
                return Ok((existing, false));
            }
        }

        // Batas antrean per modem: tanpa ini satu klien API (atau skrip yang salah) bisa menumpuk
        // ribuan tugas yang semuanya dijalankan berurutan di sesi modem.
        let active = get_i64(
            &sqlx::query(self.q(
                "SELECT COUNT(*) AS n FROM acs_tasks WHERE device_key = $1 AND status IN ('queued','running')",
            ))
            .bind(key)
            .fetch_one(&self.pool)
            .await?,
            "n",
        );
        if active >= MAX_ACTIVE_PER_DEVICE {
            return Err(TaskError::Full(active));
        }

        let json =
            serde_json::to_string(&t.request).map_err(|e| TaskError::Invalid(e.to_string()))?;
        let (payload, enc) = if has_secret(&t.request) {
            let c = self.cipher.as_ref().ok_or(TaskError::NoKey)?;
            (c.encrypt(&json), true)
        } else {
            (json, false)
        };
        let sql = format!(
            "INSERT INTO acs_tasks (device_key, rpc, payload, payload_encrypted, status, priority, idempotency_key, attempts, \
             max_attempts, expires_at, created_at, created_by) VALUES ($1, $2, $3, $4, 'queued', $5, $6, 0, $7, {}, {{now}}, $8) RETURNING id",
            self.d.in_secs(expires)
        );
        let res = sqlx::query(self.q(&sql))
            .bind(key)
            .bind(t.request.name())
            .bind(payload)
            .bind(enc)
            .bind(t.priority)
            .bind(t.idempotency_key.clone())
            .bind(max_attempts)
            .bind(t.created_by.as_deref().map(|s| clip(s, 100)))
            .fetch_one(&self.pool)
            .await;
        let row = match res {
            Ok(r) => r,
            // Balapan dua permintaan dengan idempotency_key sama: kembalikan yang menang.
            Err(e) if t.idempotency_key.is_some() => match self
                .find_by_idempotency(t.idempotency_key.as_deref().unwrap_or_default())
                .await?
            {
                Some(v) => return Ok((v, false)),
                None => return Err(e.into()),
            },
            Err(e) => return Err(e.into()),
        };
        self.metrics.created.fetch_add(1, Ordering::Relaxed);
        let id = row_id(&row)?;
        tracing::info!(
            task = id,
            device = key,
            rpc = t.request.name(),
            "tugas ACS dibuat"
        );
        Ok((self.get(id).await?.ok_or(TaskError::NotFound)?, true))
    }

    async fn find_by_idempotency(&self, key: &str) -> Result<Option<Value>, TaskError> {
        let sql = format!(
            "SELECT {} FROM acs_tasks WHERE idempotency_key = $1",
            self.select_cols()
        );
        let row = sqlx::query(self.q(&sql))
            .bind(key)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.map(|r| self.view(&r)))
    }

    pub async fn get(&self, id: i64) -> Result<Option<Value>, TaskError> {
        let sql = format!("SELECT {} FROM acs_tasks WHERE id = $1", self.select_cols());
        let row = sqlx::query(self.q(&sql))
            .bind(id)
            .fetch_optional(&self.pool)
            .await?;
        Ok(row.map(|r| self.view(&r)))
    }

    pub async fn list(
        &self,
        device_key: Option<&str>,
        status: Option<&str>,
        limit: i64,
    ) -> Result<Vec<Value>, TaskError> {
        let sql = format!(
            "SELECT {} FROM acs_tasks WHERE ($1 = '' OR device_key = $1) AND ($2 = '' OR status = $2) ORDER BY id DESC LIMIT {}",
            self.select_cols(),
            limit.clamp(1, 200)
        );
        let rows = sqlx::query(self.q(&sql))
            .bind(device_key.unwrap_or(""))
            .bind(status.unwrap_or(""))
            .fetch_all(&self.pool)
            .await?;
        Ok(rows.iter().map(|r| self.view(r)).collect())
    }

    /// Hanya tugas yang belum diklaim yang bisa dibatalkan.
    pub async fn cancel(&self, id: i64, by: Option<&str>) -> Result<Value, TaskError> {
        let done = sqlx::query(self.q("UPDATE acs_tasks SET status = 'cancelled', finished_at = {now}, fault_string = $2 WHERE id = $1 AND status = 'queued'"))
            .bind(id)
            .bind(clip(&format!("dibatalkan{}", by.map(|b| format!(" oleh {b}")).unwrap_or_default()), 256))
            .execute(&self.pool)
            .await?
            .rows_affected();
        let v = self.get(id).await?.ok_or(TaskError::NotFound)?;
        if done == 0 {
            return Err(TaskError::Conflict(
                v["status"].as_str().unwrap_or("").to_string(),
            ));
        }
        self.scrub(id).await?;
        self.get(id).await?.ok_or(TaskError::NotFound)
    }

    /// Klaim atomik tugas siap kirim tertua berprioritas tertinggi untuk perangkat.
    async fn claim(
        &self,
        device_key: &str,
    ) -> Result<Option<(i64, String, bool, String)>, sqlx::Error> {
        let sql = "UPDATE acs_tasks SET status = 'running', claimed_at = {now}, attempts = attempts + 1 \
             WHERE id = (SELECT id FROM acs_tasks WHERE device_key = $1 AND status = 'queued' \
               AND (not_before IS NULL OR not_before <= {now}) AND (expires_at IS NULL OR expires_at > {now}) \
               ORDER BY priority DESC, id LIMIT 1) AND status = 'queued' \
             RETURNING id, payload, CASE WHEN payload_encrypted THEN 1 ELSE 0 END AS enc, rpc";
        let Some(row) = sqlx::query(self.q(sql))
            .bind(device_key)
            .fetch_optional(&self.pool)
            .await?
        else {
            return Ok(None);
        };
        let id = get_i64(&row, "id");
        sqlx::query(
            self.q("INSERT INTO acs_task_attempts (task_id, started_at) VALUES ($1, {now})"),
        )
        .bind(id)
        .execute(&self.pool)
        .await?;
        Ok(Some((
            id,
            get_str(&row, "payload").unwrap_or_default(),
            get_i64(&row, "enc") == 1,
            get_str(&row, "rpc").unwrap_or_default(),
        )))
    }

    async fn finish(
        &self,
        id: i64,
        rpc: &str,
        outcome: Outcome,
    ) -> Result<&'static str, sqlx::Error> {
        // Antre di sini (tanpa batas pool) alih-alih berebut koneksi sampai timeout.
        let _permit = self.gate.acquire().await.ok();
        let row = sqlx::query(self.q(
            "SELECT attempts, max_attempts FROM acs_tasks WHERE id = $1 AND status = 'running'",
        ))
        .bind(id)
        .fetch_optional(&self.pool)
        .await?;
        let Some(row) = row else {
            tracing::warn!(
                task = id,
                "hasil untuk tugas yang tidak sedang berjalan diabaikan"
            );
            return Ok("ignored");
        };
        let mut dcs = decide(
            rpc,
            &outcome,
            get_i64(&row, "attempts"),
            get_i64(&row, "max_attempts"),
        );
        // Hasil GetParameterValues masuk ke acs_parameters (nilai terkini yang dibaca NMS);
        // kolom result hanya menyimpan ringkasan agar tidak membengkak.
        if let Outcome::Response(Response::GetParameterValues { params }) = &outcome {
            match self.store_params(id, params).await {
                Ok(n) => {
                    dcs.result = Some(
                        json!({ "rpc": "GetParameterValues", "count": params.len(), "stored": n }),
                    )
                }
                Err(e) => {
                    tracing::error!(task = id, error = %e, "gagal menyimpan hasil GetParameterValues");
                    // Jangan tandai selesai bila nilai tidak tersimpan: GPV aman diulang (baca saja).
                    dcs = decide(
                        rpc,
                        &Outcome::Unknown(format!("hasil gagal disimpan: {e}")),
                        get_i64(&row, "attempts"),
                        get_i64(&row, "max_attempts"),
                    );
                }
            }
        }
        let (fcode, fstr) = dcs
            .fault
            .clone()
            .map(|(c, s)| (Some(c), Some(s)))
            .unwrap_or((None, None));
        let mut tx = self.pool.begin().await?;
        match dcs.retry_in {
            Some(secs) => {
                let sql = format!(
                    "UPDATE acs_tasks SET status = 'queued', not_before = {}, fault_code = $2, fault_string = $3 WHERE id = $1",
                    self.d.in_secs(secs)
                );
                sqlx::query(self.q(&sql))
                    .bind(id)
                    .bind(fcode)
                    .bind(fstr.clone())
                    .execute(&mut *tx)
                    .await?;
            }
            None => {
                sqlx::query(self.q("UPDATE acs_tasks SET status = $2, finished_at = {now}, result = $3, fault_code = $4, fault_string = $5 WHERE id = $1"))
                    .bind(id)
                    .bind(dcs.status)
                    .bind(dcs.result.as_ref().map(|v| v.to_string()))
                    .bind(fcode)
                    .bind(fstr.clone())
                    .execute(&mut *tx)
                    .await?;
            }
        }
        sqlx::query(self.q("UPDATE acs_task_attempts SET ended_at = {now}, outcome = $2, detail = $3 WHERE task_id = $1 AND ended_at IS NULL"))
            .bind(id)
            .bind(dcs.attempt)
            .bind(fstr)
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
        if dcs.retry_in.is_none() {
            self.scrub(id).await?;
        }
        let m = &self.metrics;
        match dcs.status {
            "completed" => &m.completed,
            "failed" => &m.failed,
            "unknown" => &m.unknown,
            _ => &m.retried,
        }
        .fetch_add(1, Ordering::Relaxed);
        Ok(dcs.status)
    }

    /// Menyimpan hasil GPV ke `acs_parameters` perangkat tugas ini. Mengembalikan
    /// jumlah parameter yang diproses (0 bila perangkat belum pernah Inform).
    async fn store_params(
        &self,
        task_id: i64,
        params: &[crate::cwmp::model::ParamValue],
    ) -> Result<usize, sqlx::Error> {
        let row = sqlx::query(self.q("SELECT d.id FROM acs_devices d JOIN acs_tasks t ON t.device_key = d.device_key WHERE t.id = $1"))
            .bind(task_id)
            .fetch_optional(&self.pool)
            .await?;
        let Some(row) = row else { return Ok(0) };
        let device_id = row_id(&row)?;
        let mut tx = self.pool.begin().await?;
        upsert_params(&mut tx, self.d, device_id, params).await?;
        crate::persist::store_state(&mut tx, self.d, device_id, params).await?;
        tx.commit().await?;
        crate::persist::store_mac(&self.pool, self.d, device_id, params).await;
        Ok(params.len())
    }

    /// Setelah tugas selesai, payload terenkripsi diganti versi tersamar.
    async fn scrub(&self, id: i64) -> Result<(), sqlx::Error> {
        let row = sqlx::query(
            self.q("SELECT payload FROM acs_tasks WHERE id = $1 AND payload_encrypted = $2"),
        )
        .bind(id)
        .bind(true)
        .fetch_optional(&self.pool)
        .await?;
        let Some(row) = row else { return Ok(()) };
        let payload = get_str(&row, "payload").unwrap_or_default();
        let masked = match self.decode_payload(&payload, true) {
            Ok(r) => serde_json::to_string(&redacted(&r)).unwrap_or_else(|_| "{}".into()),
            Err(_) => "{}".into(),
        };
        sqlx::query(
            self.q("UPDATE acs_tasks SET payload = $2, payload_encrypted = $3 WHERE id = $1"),
        )
        .bind(id)
        .bind(masked)
        .bind(false)
        .execute(&self.pool)
        .await?;
        Ok(())
    }

    /// Dipanggil saat start: tugas `running` milik proses sebelumnya tidak akan
    /// pernah mendapat jawaban. Baca-saja → antre ulang; lainnya → `unknown`.
    pub async fn recover_running(&self) -> Result<u64, sqlx::Error> {
        let rows = sqlx::query(self.q("SELECT id, rpc FROM acs_tasks WHERE status = 'running'"))
            .fetch_all(&self.pool)
            .await?;
        let mut n = 0;
        for r in rows {
            let id = get_i64(&r, "id");
            let rpc = get_str(&r, "rpc").unwrap_or_default();
            self.finish(
                id,
                &rpc,
                Outcome::Unknown("layanan ACS dimulai ulang sebelum CPE menjawab".into()),
            )
            .await?;
            n += 1;
        }
        Ok(n)
    }

    /// Kedaluwarsa + pemangkasan tugas lama. Dipanggil berkala.
    pub async fn maintain(&self) -> Result<(u64, u64), sqlx::Error> {
        let expired = sqlx::query(self.q("UPDATE acs_tasks SET status = 'expired', finished_at = {now} WHERE status = 'queued' AND expires_at <= {now}"))
            .execute(&self.pool)
            .await?
            .rows_affected();
        if expired > 0 {
            self.metrics.expired.fetch_add(expired, Ordering::Relaxed);
            // Payload rahasia tugas yang kedaluwarsa juga disamarkan.
            let ids =
                sqlx::query(self.q(
                    "SELECT id FROM acs_tasks WHERE status = 'expired' AND payload_encrypted = $1",
                ))
                .bind(true)
                .fetch_all(&self.pool)
                .await?;
            for r in ids {
                self.scrub(get_i64(&r, "id")).await?;
            }
        }
        // Tugas `running` tanpa hasil lama (sesi putus, penyimpanan gagal): jangan tersangkut selamanya.
        let stale = self.d.secs_ago(RUNNING_STALE_SECS);
        let stuck = sqlx::query(AssertSqlSafe(format!(
            "UPDATE acs_tasks SET status = 'unknown', finished_at = {}, fault_string = 'sesi berakhir tanpa hasil' \
             WHERE status = 'running' AND claimed_at IS NOT NULL AND claimed_at < {stale}",
            self.d.now()
        )))
        .execute(&self.pool)
        .await?
        .rows_affected();
        if stuck > 0 {
            self.metrics.unknown.fetch_add(stuck, Ordering::Relaxed);
            tracing::warn!(stuck, "tugas running tanpa hasil ditandai unknown");
        }
        let cutoff = self.d.days_ago(FINISHED_RETENTION_DAYS);
        let old = format!(
            "SELECT id FROM acs_tasks WHERE finished_at IS NOT NULL AND finished_at < {cutoff}"
        );
        let del_attempts = format!("DELETE FROM acs_task_attempts WHERE task_id IN ({old})");
        sqlx::query(AssertSqlSafe(del_attempts))
            .execute(&self.pool)
            .await?;
        let pruned = sqlx::query(AssertSqlSafe(format!(
            "DELETE FROM acs_tasks WHERE finished_at IS NOT NULL AND finished_at < {cutoff}"
        )))
        .execute(&self.pool)
        .await?
        .rows_affected();
        Ok((expired, pruned))
    }

    pub fn render_metrics(&self) -> String {
        let m = &self.metrics;
        let rows = [
            ("acs_tasks_created_total", "Tugas dibuat.", &m.created),
            (
                "acs_tasks_dispatched_total",
                "Tugas dikirim ke CPE.",
                &m.dispatched,
            ),
            (
                "acs_tasks_completed_total",
                "Tugas selesai dengan jawaban sukses.",
                &m.completed,
            ),
            (
                "acs_tasks_failed_total",
                "Tugas gagal (fault/protokol).",
                &m.failed,
            ),
            (
                "acs_tasks_unknown_total",
                "Tugas dengan hasil tidak diketahui.",
                &m.unknown,
            ),
            (
                "acs_tasks_retried_total",
                "Tugas diantrekan ulang.",
                &m.retried,
            ),
            ("acs_tasks_expired_total", "Tugas kedaluwarsa.", &m.expired),
        ];
        let mut out = String::new();
        for (name, help, v) in rows {
            out.push_str(&format!(
                "# HELP {name} {help}\n# TYPE {name} counter\n{name} {}\n",
                v.load(Ordering::Relaxed)
            ));
        }
        out
    }
}

impl TaskQueue {
    /// Bila kredensial Connection Request modem belum dikenal, antrekan pembacaan
    /// `ManagementServer.ConnectionRequestUsername/Password` (dua tugas terpisah supaya
    /// modem yang menolak membaca password tetap menyerahkan username). Dibatasi sekali per 15 menit.
    async fn probe_cr_credentials(&self, device_key: &str) {
        let row =
            sqlx::query(self.q("SELECT id, data_model FROM acs_devices WHERE device_key = $1"))
                .bind(device_key)
                .fetch_optional(&self.pool)
                .await;
        let Ok(Some(r)) = row else { return };
        let id = get_i64(&r, "id");
        if crate::connreq::has_learned(id) || !crate::connreq::should_probe(id) {
            return;
        }
        let root = match get_str(&r, "data_model").as_deref() {
            Some("tr098") => "InternetGatewayDevice.",
            Some("tr181") => "Device.",
            _ => return,
        };
        for leaf in ["ConnectionRequestUsername", "ConnectionRequestPassword"] {
            let t = NewTask {
                device_key: device_key.to_string(),
                request: AcsRequest::GetParameterValues {
                    names: vec![format!("{root}ManagementServer.{leaf}")],
                },
                priority: 50,
                expires_in_secs: Some(300),
                max_attempts: Some(1),
                idempotency_key: None,
                created_by: Some("acs-auto".into()),
            };
            if let Err(e) = self.create(t).await {
                tracing::debug!(device = device_key, error = %e, "gagal mengantrekan pembacaan kredensial CR");
            }
        }
    }
}

impl WorkSource for TaskQueue {
    fn next<'a>(&'a self, device_key: &'a str) -> BoxFut<'a, Option<(u64, AcsRequest)>> {
        Box::pin(async move {
            self.probe_cr_credentials(device_key).await;
            loop {
                let claimed = match self.claim(device_key).await {
                    Ok(c) => c?,
                    Err(e) => {
                        tracing::error!(device = device_key, error = %e, "gagal mengklaim tugas");
                        return None;
                    }
                };
                let (id, payload, enc, rpc) = claimed;
                match self.decode_payload(&payload, enc) {
                    Ok(req) => {
                        self.metrics.dispatched.fetch_add(1, Ordering::Relaxed);
                        tracing::info!(task = id, device = device_key, rpc = %rpc, "tugas dikirim ke CPE");
                        return Some((id as u64, req));
                    }
                    Err(e) => {
                        tracing::error!(task = id, error = %e, "payload tugas tidak dapat dipakai");
                        let _ = self.finish(id, &rpc, Outcome::ProtocolError(e)).await;
                    }
                }
            }
        })
    }

    fn complete<'a>(&'a self, device_key: &'a str, task: u64, outcome: Outcome) -> BoxFut<'a, ()> {
        Box::pin(async move {
            let id = task as i64;
            let rpc = match sqlx::query(self.q("SELECT rpc FROM acs_tasks WHERE id = $1"))
                .bind(id)
                .fetch_optional(&self.pool)
                .await
            {
                Ok(Some(r)) => get_str(&r, "rpc").unwrap_or_default(),
                Ok(None) => return,
                Err(e) => {
                    tracing::error!(task = id, error = %e, "gagal membaca tugas");
                    return;
                }
            };
            match self.finish(id, &rpc, outcome).await {
                Ok(status) => tracing::info!(task = id, device = device_key, status, "hasil tugas"),
                Err(e) => tracing::error!(task = id, error = %e, "gagal menyimpan hasil tugas"),
            }
        })
    }
}

/// Kedaluwarsa & pemangkasan tiap menit.
pub fn spawn_maintenance(q: std::sync::Arc<TaskQueue>) -> tokio::task::JoinHandle<()> {
    tokio::spawn(async move {
        let mut tick = tokio::time::interval(std::time::Duration::from_secs(60));
        loop {
            tick.tick().await;
            match q.maintain().await {
                Ok((0, 0)) => {}
                Ok((e, p)) => tracing::info!(expired = e, pruned = p, "pemeliharaan antrean tugas"),
                Err(e) => tracing::warn!(error = %e, "pemeliharaan antrean gagal"),
            }
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cwmp::model::ParamValue;

    fn spv(name: &str, value: &str) -> AcsRequest {
        AcsRequest::SetParameterValues {
            params: vec![ParamValue {
                name: name.into(),
                value: value.into(),
                xsd_type: "string".into(),
            }],
            parameter_key: String::new(),
        }
    }

    #[test]
    fn secrets_detected_and_redacted() {
        let psk =
            "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.PreSharedKey.1.KeyPassphrase";
        assert!(has_secret(&spv(psk, "x")));
        assert!(!has_secret(&spv(psk, "")));
        assert!(!has_secret(&spv("A.SSID", "x")));
        let AcsRequest::SetParameterValues { params, .. } = redacted(&spv(psk, "rahasia")) else {
            panic!()
        };
        assert_eq!(params[0].value, "***");
    }

    #[test]
    fn request_json_shape() {
        let r: AcsRequest =
            serde_json::from_str(r#"{"rpc":"GetParameterValues","names":["A."]}"#).unwrap();
        assert_eq!(
            r,
            AcsRequest::GetParameterValues {
                names: vec!["A.".into()]
            }
        );
        let r: AcsRequest = serde_json::from_str(r#"{"rpc":"SetParameterValues","params":[{"name":"A.B","value":"1"}],"parameter_key":""}"#).unwrap();
        assert!(
            matches!(r, AcsRequest::SetParameterValues { ref params, .. } if params[0].xsd_type == "string")
        );
        assert!(serde_json::from_str::<AcsRequest>(r#"{"rpc":"GetRPCMethods"}"#).is_ok());
        assert!(
            serde_json::from_str::<AcsRequest>(r#"{"rpc":"Reboot","command_key":"x","lain":1}"#)
                .is_err()
        );
        assert!(serde_json::from_str::<AcsRequest>(r#"{"rpc":"FormatDisk"}"#).is_err());
    }

    #[test]
    fn decision_policy() {
        let ok = decide(
            "SetParameterValues",
            &Outcome::Response(Response::SetParameterValues { status: 0 }),
            1,
            3,
        );
        assert_eq!((ok.status, ok.retry_in), ("completed", None));
        let busy = decide(
            "SetParameterValues",
            &Outcome::Fault(Fault::new(9004, "busy")),
            1,
            3,
        );
        assert_eq!((busy.status, busy.retry_in), ("queued", Some(60)));
        let busy_last = decide(
            "SetParameterValues",
            &Outcome::Fault(Fault::new(9004, "busy")),
            3,
            3,
        );
        assert_eq!(busy_last.status, "failed");
        let bad = decide(
            "SetParameterValues",
            &Outcome::Fault(Fault::new(9008, "ro")),
            1,
            3,
        );
        assert_eq!(bad.status, "failed");
        // Perintah yang mengubah perangkat tidak diulang bila hasil tak diketahui.
        let unk = decide("Reboot", &Outcome::Unknown("timeout".into()), 1, 3);
        assert_eq!((unk.status, unk.retry_in), ("unknown", None));
        let unk_ro = decide(
            "GetParameterValues",
            &Outcome::Unknown("timeout".into()),
            2,
            3,
        );
        assert_eq!((unk_ro.status, unk_ro.retry_in), ("queued", Some(120)));
        assert_eq!(
            decide("GetParameterValues", &Outcome::Unknown("x".into()), 7, 9).retry_in,
            Some(3600)
        );
        let pe = decide(
            "GetParameterValues",
            &Outcome::ProtocolError("x".into()),
            1,
            3,
        );
        assert_eq!(pe.status, "failed");
    }
}
