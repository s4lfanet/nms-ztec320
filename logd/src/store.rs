//! Satu berkas SQLite per hari (UTC): data lama dibuang dengan menghapus berkas, tanpa VACUUM.

use crate::parse::Entry;
use rusqlite::{Connection, params};
use std::fs;
use std::path::{Path, PathBuf};

const SCHEMA: &str = "
PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, src TEXT NOT NULL,
  host TEXT NOT NULL, severity INTEGER NOT NULL, topics TEXT NOT NULL, msg TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS log_src ON log(src, id);
CREATE INDEX IF NOT EXISTS log_sev ON log(severity, id);
CREATE TABLE IF NOT EXISTS src(src TEXT PRIMARY KEY, host TEXT NOT NULL, n INTEGER NOT NULL, last INTEGER NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS log_fts USING fts5(msg, topics, content='log', content_rowid='id');
";

pub struct Row {
    pub ts: i64,
    pub src: String,
    pub entry: Entry,
}

/// "YYYY-MM-DD" dari detik epoch (kalender Gregorian, UTC).
pub fn day_name(ts: i64) -> String {
    let z = ts.div_euclid(86400) + 719468;
    let era = z.div_euclid(146097);
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!("{y:04}-{m:02}-{d:02}")
}

fn db_path(dir: &Path, day: &str) -> PathBuf {
    dir.join(format!("logs-{day}.db"))
}

/// (hari, total byte termasuk WAL), urut dari yang tertua.
pub fn days(dir: &Path) -> Vec<(String, u64)> {
    let size = |p: PathBuf| fs::metadata(p).map(|m| m.len()).unwrap_or(0);
    let mut out: Vec<(String, u64)> = fs::read_dir(dir)
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|e| {
            let name = e.file_name().into_string().ok()?;
            let day = name.strip_prefix("logs-")?.strip_suffix(".db")?.to_string();
            let bytes = size(e.path()) + size(dir.join(format!("{name}-wal")));
            Some((day, bytes))
        })
        .collect();
    out.sort();
    out
}

fn remove(dir: &Path, day: &str) {
    for suffix in ["", "-wal", "-shm"] {
        let _ = fs::remove_file(dir.join(format!("logs-{day}.db{suffix}")));
    }
}

/// Buang hari yang lewat umur, lalu yang tertua sampai di bawah batas ukuran. Hari ini tidak dihapus.
pub fn prune(dir: &Path, now: i64, keep_days: i64, max_bytes: u64) {
    let today = day_name(now);
    let oldest = day_name(now - (keep_days - 1) * 86400);
    let mut list = days(dir);
    list.retain(|(day, _)| {
        let keep = *day >= oldest;
        if !keep {
            remove(dir, day);
        }
        keep
    });
    let mut total: u64 = list.iter().map(|d| d.1).sum();
    for (day, bytes) in list {
        if total <= max_bytes || day == today {
            break;
        }
        remove(dir, &day);
        total -= bytes;
    }
}

pub struct Store {
    dir: PathBuf,
    open: Option<(String, Connection)>,
}

impl Store {
    pub fn new(dir: PathBuf) -> std::io::Result<Self> {
        fs::create_dir_all(&dir)?;
        Ok(Self { dir, open: None })
    }

    pub fn write(&mut self, rows: &[Row]) -> rusqlite::Result<()> {
        let mut rest = rows;
        while let Some(first) = rest.first() {
            let day = day_name(first.ts);
            let n = rest.iter().take_while(|r| day_name(r.ts) == day).count();
            self.write_day(&day, &rest[..n])?;
            rest = &rest[n..];
        }
        Ok(())
    }

    fn write_day(&mut self, day: &str, rows: &[Row]) -> rusqlite::Result<()> {
        if self.open.as_ref().is_none_or(|(d, _)| d != day) || !db_path(&self.dir, day).exists() {
            // Tutup yang lama dulu (mis. berkasnya dihapus dari UI) sebelum membuat yang baru.
            self.open = None;
            let conn = Connection::open(db_path(&self.dir, day))?;
            conn.busy_timeout(std::time::Duration::from_secs(5))?;
            conn.execute_batch(SCHEMA)?;
            self.open = Some((day.to_string(), conn));
        }
        let conn = &mut self.open.as_mut().expect("baru dibuka").1;
        let tx = conn.transaction()?;
        {
            let mut ins = tx.prepare_cached(
                "INSERT INTO log(ts,src,host,severity,topics,msg) VALUES(?1,?2,?3,?4,?5,?6)",
            )?;
            let mut fts =
                tx.prepare_cached("INSERT INTO log_fts(rowid,msg,topics) VALUES(?1,?2,?3)")?;
            // Ringkasan per pengirim: daftar router tanpa memindai seluruh log.
            let mut src = tx.prepare_cached(
                "INSERT INTO src(src,host,n,last) VALUES(?1,?2,1,?3) ON CONFLICT(src) DO UPDATE SET
                 n=n+1, last=max(last,excluded.last), host=CASE WHEN excluded.host='' THEN host ELSE excluded.host END",
            )?;
            for r in rows {
                let e = &r.entry;
                let id = ins.insert(params![r.ts, r.src, e.host, e.severity, e.topics, e.msg])?;
                fts.execute(params![id, e.msg, e.topics])?;
                src.execute(params![r.src, e.host, r.ts])?;
            }
        }
        tx.commit()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::parse::parse;

    fn tmp(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("logd-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        d
    }

    #[test]
    fn day_names() {
        assert_eq!(day_name(0), "1970-01-01");
        assert_eq!(day_name(1_798_243_200), "2026-12-26");
        assert_eq!(day_name(951_782_400), "2000-02-29");
    }

    #[test]
    fn keeps_writing_after_files_are_cleared() {
        let dir = tmp("clear");
        let mut s = Store::new(dir.clone()).unwrap();
        let now = 1_798_243_200;
        let row = |m: &str| Row {
            ts: now,
            src: "10.0.0.1".into(),
            entry: parse(m.as_bytes()).unwrap(),
        };
        s.write(&[row("sebelum")]).unwrap();
        for suffix in ["-wal", "-shm", ""] {
            let _ = fs::remove_file(dir.join(format!("logs-{}.db{suffix}", day_name(now))));
        }
        s.write(&[row("sesudah")]).unwrap();
        s.write(&[row("lagi")]).unwrap();
        let c = Connection::open(db_path(&dir, &day_name(now))).unwrap();
        let n: i64 = c
            .query_row("SELECT count(*) FROM log", [], |r| r.get(0))
            .unwrap();
        assert_eq!(n, 2);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn writes_searches_and_prunes() {
        let dir = tmp("store");
        let mut s = Store::new(dir.clone()).unwrap();
        let now = 1_798_243_200;
        let row = |ts, m: &str| Row {
            ts,
            src: "10.0.0.1".into(),
            entry: parse(m.as_bytes()).unwrap(),
        };
        s.write(&[
            row(now - 40 * 86400, "lama"),
            row(now - 86400, "kemarin"),
            row(now, "pppoe,info ani logged in"),
        ])
        .unwrap();
        let c = Connection::open(db_path(&dir, &day_name(now))).unwrap();
        let n: i64 = c
            .query_row(
                "SELECT count(*) FROM log_fts WHERE log_fts MATCH 'logged'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(n, 1);
        prune(&dir, now, 30, u64::MAX);
        assert_eq!(days(&dir).len(), 2);
        prune(&dir, now, 30, 1);
        assert_eq!(
            days(&dir).iter().map(|d| d.0.clone()).collect::<Vec<_>>(),
            vec![day_name(now)]
        );
        fs::remove_dir_all(dir).unwrap();
    }
}
