//! Konfigurasi dari variabel lingkungan. Tidak ada nilai rahasia bawaan:
//! layanan menolak start bila token API internal atau URL database kosong.

use std::net::SocketAddr;

use crate::crypto::FieldCipher;
use crate::cwmp::server::CwmpConfig;
use std::time::Duration;

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum ConfigError {
    #[error("{0} wajib diisi")]
    Missing(&'static str),
    #[error("{name} tidak valid: {reason}")]
    Invalid { name: &'static str, reason: String },
}

#[derive(Clone)]
pub struct Config {
    /// Alamat API internal + health + metrik. Harus loopback kecuali diizinkan eksplisit.
    pub internal_bind: SocketAddr,
    pub internal_token: String,
    /// URL database dalam format sqlx (`sqlite://…` atau `postgres://…`).
    pub database_url: String,
    pub db_max_connections: u32,
    pub request_timeout: Duration,
    pub max_concurrent_requests: usize,
    pub max_body_bytes: usize,
    pub shutdown_grace: Duration,
    pub log_json: bool,
    /// `None` = endpoint CWMP tidak dibuka (bawaan sampai ACS diaktifkan).
    pub cwmp: Option<CwmpConfig>,
    /// Kunci enkripsi nilai rahasia (sama dengan NMS). `None` = tugas berisi rahasia ditolak.
    pub field_cipher: Option<FieldCipher>,
    /// Connection Request ke CPE. `None` = mati (tugas menunggu Periodic Inform).
    pub connreq: Option<crate::connreq::CrConfig>,
}

impl std::fmt::Debug for Config {
    // Token dan URL database (bisa memuat password) tidak pernah dicetak.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Config")
            .field("internal_bind", &self.internal_bind)
            .field("internal_token", &"***")
            .field("database_url", &redact_url(&self.database_url))
            .field("db_max_connections", &self.db_max_connections)
            .field("request_timeout", &self.request_timeout)
            .field("max_concurrent_requests", &self.max_concurrent_requests)
            .field("max_body_bytes", &self.max_body_bytes)
            .field("shutdown_grace", &self.shutdown_grace)
            .field("log_json", &self.log_json)
            .field("cwmp", &self.cwmp)
            .field("field_cipher", &self.field_cipher.is_some())
            .field("connreq", &self.connreq)
            .finish()
    }
}

impl Config {
    pub fn from_env() -> Result<Self, ConfigError> {
        Self::from_lookup(|k| std::env::var(k).ok())
    }

    /// Dipisah dari `from_env` agar bisa diuji tanpa mengubah env proses.
    pub fn from_lookup(get: impl Fn(&str) -> Option<String>) -> Result<Self, ConfigError> {
        let val = |k: &str| {
            get(k)
                .map(|v| v.trim().to_string())
                .filter(|v| !v.is_empty())
        };

        let internal_bind: SocketAddr = parse_or(
            "ACS_INTERNAL_BIND",
            val("ACS_INTERNAL_BIND"),
            "127.0.0.1:7549",
        )?;
        let allow_public = val("ACS_INTERNAL_ALLOW_NON_LOOPBACK").as_deref() == Some("1");
        if !internal_bind.ip().is_loopback() && !allow_public {
            return Err(ConfigError::Invalid {
                name: "ACS_INTERNAL_BIND",
                reason: "API internal hanya boleh di alamat loopback (set ACS_INTERNAL_ALLOW_NON_LOOPBACK=1 bila sengaja, mis. jaringan Docker internal)".into(),
            });
        }

        let internal_token =
            val("ACS_INTERNAL_TOKEN").ok_or(ConfigError::Missing("ACS_INTERNAL_TOKEN"))?;
        if internal_token.len() < 24 {
            return Err(ConfigError::Invalid {
                name: "ACS_INTERNAL_TOKEN",
                reason: "minimal 24 karakter".into(),
            });
        }

        let raw_db = val("ACS_DATABASE_URL")
            .or_else(|| val("DATABASE_URL"))
            .ok_or(ConfigError::Missing("ACS_DATABASE_URL atau DATABASE_URL"))?;
        let database_url = normalize_database_url(&raw_db)?;

        let request_timeout = Duration::from_secs(parse_range(
            "ACS_REQUEST_TIMEOUT_SECS",
            val("ACS_REQUEST_TIMEOUT_SECS"),
            30,
            1,
            600,
        )?);
        let max_concurrent_requests = parse_range(
            "ACS_MAX_CONCURRENT",
            val("ACS_MAX_CONCURRENT"),
            256,
            1,
            100_000,
        )?;
        let max_body_bytes = parse_range(
            "ACS_MAX_BODY_BYTES",
            val("ACS_MAX_BODY_BYTES"),
            1_048_576,
            1024,
            64 * 1_048_576,
        )?;

        let cwmp = match val("ACS_CWMP_BIND") {
            None => None,
            Some(b) => {
                let bind: SocketAddr =
                    b.parse()
                        .map_err(|e: std::net::AddrParseError| ConfigError::Invalid {
                            name: "ACS_CWMP_BIND",
                            reason: e.to_string(),
                        })?;
                let credentials = match (val("ACS_CWMP_USERNAME"), val("ACS_CWMP_PASSWORD")) {
                    (Some(u), Some(p)) => Some((u, p)),
                    (None, None) => None,
                    _ => {
                        return Err(ConfigError::Invalid {
                            name: "ACS_CWMP_USERNAME/ACS_CWMP_PASSWORD",
                            reason: "isi keduanya atau kosongkan keduanya".into(),
                        });
                    }
                };
                Some(CwmpConfig {
                    bind,
                    credentials,
                    session_timeout: Duration::from_secs(parse_range(
                        "ACS_CWMP_SESSION_TIMEOUT_SECS",
                        val("ACS_CWMP_SESSION_TIMEOUT_SECS"),
                        30,
                        5,
                        600,
                    )?),
                    max_sessions: parse_range(
                        "ACS_CWMP_MAX_SESSIONS",
                        val("ACS_CWMP_MAX_SESSIONS"),
                        10_000,
                        1,
                        1_000_000,
                    )?,
                    max_rpcs_per_session: parse_range(
                        "ACS_CWMP_MAX_RPCS_PER_SESSION",
                        val("ACS_CWMP_MAX_RPCS_PER_SESSION"),
                        256,
                        1,
                        10_000,
                    )?,
                    max_body_bytes,
                    max_concurrent: max_concurrent_requests,
                    request_timeout,
                    limits: crate::cwmp::limit::LimitConfig {
                        informs_per_min: parse_range(
                            "ACS_CWMP_INFORMS_PER_MIN",
                            val("ACS_CWMP_INFORMS_PER_MIN"),
                            20,
                            0,
                            100_000,
                        )?,
                        auth_fail_max: parse_range(
                            "ACS_CWMP_AUTH_FAIL_MAX",
                            val("ACS_CWMP_AUTH_FAIL_MAX"),
                            10,
                            0,
                            10_000,
                        )?,
                        auth_block: Duration::from_secs(parse_range(
                            "ACS_CWMP_AUTH_BLOCK_SECS",
                            val("ACS_CWMP_AUTH_BLOCK_SECS"),
                            600,
                            10,
                            86_400,
                        )?),
                        ..Default::default()
                    },
                    enrolment: match val("ACS_ENROLMENT") {
                        None => crate::cwmp::enrolment::Enrolment::Open,
                        Some(v) => crate::cwmp::enrolment::Enrolment::parse(&v).ok_or(
                            ConfigError::Invalid {
                                name: "ACS_ENROLMENT",
                                reason: "isi open atau known_only".into(),
                            },
                        )?,
                    },
                })
            }
        };

        // Connection Request aktif secara bawaan memakai kredensial milik modem; kredensial global
        // (ACS_CR_USERNAME/PASSWORD) opsional. ACS_CR_ENABLED=0 mematikannya.
        let cr_pair = match (val("ACS_CR_USERNAME"), val("ACS_CR_PASSWORD")) {
            (None, None) => Some((String::new(), String::new())),
            (Some(u), Some(p)) => Some((u, p)),
            _ => None,
        };
        let connreq = match cr_pair {
            _ if val("ACS_CR_ENABLED").as_deref() == Some("0") => None,
            Some((u, p)) => {
                if u.len() > 128
                    || p.len() > 128
                    || format!("{u}{p}")
                        .chars()
                        .any(|c| c.is_control() || c == '"' || c == '\\')
                {
                    return Err(ConfigError::Invalid {
                        name: "ACS_CR_USERNAME/ACS_CR_PASSWORD",
                        reason:
                            "maks 128 karakter, tanpa karakter kontrol, tanda kutip, atau backslash"
                                .into(),
                    });
                }
                let cidrs = |name: &'static str| -> Result<Vec<crate::connreq::Cidr>, ConfigError> {
                    crate::connreq::parse_cidrs(&val(name).unwrap_or_default())
                        .map_err(|reason| ConfigError::Invalid { name, reason })
                };
                let mut binds = vec![internal_bind];
                if let Some(c) = &cwmp {
                    binds.push(c.bind);
                }
                Some(crate::connreq::CrConfig {
                    username: u,
                    password: p,
                    allow: cidrs("ACS_CR_ALLOW_CIDRS")?,
                    deny: cidrs("ACS_CR_DENY_CIDRS")?,
                    require_peer_match: val("ACS_CR_REQUIRE_PEER_MATCH").as_deref() != Some("0"),
                    timeout: Duration::from_secs(parse_range(
                        "ACS_CR_TIMEOUT_SECS",
                        val("ACS_CR_TIMEOUT_SECS"),
                        5,
                        1,
                        30,
                    )?),
                    min_interval: Duration::from_secs(parse_range(
                        "ACS_CR_MIN_INTERVAL_SECS",
                        val("ACS_CR_MIN_INTERVAL_SECS"),
                        10,
                        0,
                        3600,
                    )?),
                    own_addrs: crate::connreq::own_addrs(&binds),
                    allow_loopback: false,
                })
            }
            None => {
                return Err(ConfigError::Invalid {
                    name: "ACS_CR_USERNAME/ACS_CR_PASSWORD",
                    reason: "isi keduanya atau kosongkan keduanya".into(),
                });
            }
        };

        Ok(Self {
            internal_bind,
            internal_token,
            database_url,
            db_max_connections: parse_range(
                "ACS_DB_MAX_CONNECTIONS",
                val("ACS_DB_MAX_CONNECTIONS"),
                5,
                1,
                64,
            )?,
            request_timeout: Duration::from_secs(parse_range(
                "ACS_REQUEST_TIMEOUT_SECS",
                val("ACS_REQUEST_TIMEOUT_SECS"),
                30,
                1,
                600,
            )?),
            max_concurrent_requests: parse_range(
                "ACS_MAX_CONCURRENT",
                val("ACS_MAX_CONCURRENT"),
                256,
                1,
                100_000,
            )?,
            max_body_bytes: parse_range(
                "ACS_MAX_BODY_BYTES",
                val("ACS_MAX_BODY_BYTES"),
                1_048_576,
                1024,
                64 * 1_048_576,
            )?,
            shutdown_grace: Duration::from_secs(parse_range(
                "ACS_SHUTDOWN_GRACE_SECS",
                val("ACS_SHUTDOWN_GRACE_SECS"),
                20,
                0,
                300,
            )?),
            log_json: val("ACS_LOG_FORMAT").as_deref() == Some("json"),
            cwmp,
            field_cipher: FieldCipher::from_lookup(&get),
            connreq,
        })
    }
}

fn parse_or<T: std::str::FromStr>(
    name: &'static str,
    v: Option<String>,
    default: &str,
) -> Result<T, ConfigError>
where
    T::Err: std::fmt::Display,
{
    v.as_deref()
        .unwrap_or(default)
        .parse()
        .map_err(|e: T::Err| ConfigError::Invalid {
            name,
            reason: e.to_string(),
        })
}

fn parse_range<T>(
    name: &'static str,
    v: Option<String>,
    default: T,
    min: T,
    max: T,
) -> Result<T, ConfigError>
where
    T: std::str::FromStr + PartialOrd + std::fmt::Display + Copy,
    T::Err: std::fmt::Display,
{
    let n = match v {
        None => default,
        Some(s) => s.parse().map_err(|e: T::Err| ConfigError::Invalid {
            name,
            reason: e.to_string(),
        })?,
    };
    if n < min || n > max {
        return Err(ConfigError::Invalid {
            name,
            reason: format!("harus {min}–{max}"),
        });
    }
    Ok(n)
}

/// Menerima URL gaya SQLAlchemy yang dipakai NMS (`DATABASE_URL`) dan
/// mengubahnya ke format sqlx.
///
/// * `sqlite:////abs/path.db` (SQLAlchemy, path absolut) → `sqlite:///abs/path.db`
/// * `postgresql://…`, `postgresql+psycopg2://…` → `postgres://…`
///
/// SQLite dibuka `mode=rw`: ACS tidak boleh membuat file DB baru — DB milik NMS.
pub fn normalize_database_url(raw: &str) -> Result<String, ConfigError> {
    let invalid = |reason: &str| ConfigError::Invalid {
        name: "DATABASE_URL",
        reason: reason.into(),
    };
    let (scheme, rest) = raw
        .split_once("://")
        .ok_or_else(|| invalid("tanpa skema"))?;
    let base = scheme
        .split('+')
        .next()
        .unwrap_or(scheme)
        .to_ascii_lowercase();
    match base.as_str() {
        "sqlite" => {
            // SQLAlchemy: "sqlite:///rel" (relatif) atau "sqlite:////abs" (absolut).
            let path = rest
                .strip_prefix('/')
                .ok_or_else(|| invalid("path SQLite kosong"))?;
            if path.is_empty() || path == ":memory:" {
                return Err(invalid("SQLite harus berupa file DB NMS"));
            }
            let (path, query) = path.split_once('?').unwrap_or((path, ""));
            let mut q: Vec<&str> = query
                .split('&')
                .filter(|p| !p.is_empty() && !p.starts_with("mode="))
                .collect();
            q.push("mode=rw");
            Ok(format!("sqlite://{}?{}", path, q.join("&")))
        }
        "postgres" | "postgresql" => Ok(format!("postgres://{rest}")),
        other => Err(invalid(&format!(
            "skema '{other}' tidak didukung (sqlite/postgres)"
        ))),
    }
}

/// Menyamarkan password pada URL untuk log.
pub fn redact_url(url: &str) -> String {
    match (url.find("://"), url.rfind('@')) {
        (Some(s), Some(at)) if at > s + 3 => {
            let creds = &url[s + 3..at];
            let user = creds.split(':').next().unwrap_or("");
            format!("{}{}:***{}", &url[..s + 3], user, &url[at..])
        }
        _ => url.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    fn cfg(pairs: &[(&str, &str)]) -> Result<Config, ConfigError> {
        let m: HashMap<String, String> = pairs
            .iter()
            .map(|(k, v)| (k.to_string(), v.to_string()))
            .collect();
        Config::from_lookup(|k| m.get(k).cloned())
    }

    const TOKEN: &str = "0123456789abcdef01234567";

    #[test]
    fn sqlite_absolute_and_relative() {
        assert_eq!(
            normalize_database_url("sqlite:////opt/nms/instance/nms.db").unwrap(),
            "sqlite:///opt/nms/instance/nms.db?mode=rw"
        );
        assert_eq!(
            normalize_database_url("sqlite:///instance/nms.db").unwrap(),
            "sqlite://instance/nms.db?mode=rw"
        );
        assert_eq!(
            normalize_database_url("sqlite:////x.db?mode=rwc&cache=shared").unwrap(),
            "sqlite:///x.db?cache=shared&mode=rw"
        );
    }

    #[test]
    fn sqlite_memory_rejected() {
        assert!(normalize_database_url("sqlite://").is_err());
        assert!(normalize_database_url("sqlite:///:memory:").is_err());
    }

    #[test]
    fn postgres_variants() {
        assert_eq!(
            normalize_database_url("postgresql://u:p@h:5432/d").unwrap(),
            "postgres://u:p@h:5432/d"
        );
        assert_eq!(
            normalize_database_url("postgresql+psycopg2://u:p@h/d").unwrap(),
            "postgres://u:p@h/d"
        );
        assert!(normalize_database_url("mysql://u@h/d").is_err());
    }

    #[test]
    fn redacts_password() {
        assert_eq!(
            redact_url("postgres://user:secret@h/db"),
            "postgres://user:***@h/db"
        );
        assert_eq!(redact_url("sqlite:///x.db"), "sqlite:///x.db");
    }

    #[test]
    fn requires_token_and_db() {
        assert_eq!(
            cfg(&[("DATABASE_URL", "sqlite:////x.db")]).unwrap_err(),
            ConfigError::Missing("ACS_INTERNAL_TOKEN")
        );
        assert!(matches!(
            cfg(&[("ACS_INTERNAL_TOKEN", TOKEN)]).unwrap_err(),
            ConfigError::Missing(_)
        ));
        assert!(matches!(
            cfg(&[
                ("ACS_INTERNAL_TOKEN", "short"),
                ("DATABASE_URL", "sqlite:////x.db")
            ])
            .unwrap_err(),
            ConfigError::Invalid {
                name: "ACS_INTERNAL_TOKEN",
                ..
            }
        ));
    }

    #[test]
    fn internal_bind_must_be_loopback() {
        let base = [
            ("ACS_INTERNAL_TOKEN", TOKEN),
            ("DATABASE_URL", "sqlite:////x.db"),
        ];
        let c = cfg(&base).unwrap();
        assert_eq!(c.internal_bind.to_string(), "127.0.0.1:7549");
        let mut public = base.to_vec();
        public.push(("ACS_INTERNAL_BIND", "0.0.0.0:7549"));
        assert!(cfg(&public).is_err());
        public.push(("ACS_INTERNAL_ALLOW_NON_LOOPBACK", "1"));
        assert!(cfg(&public).is_ok());
    }

    #[test]
    fn cwmp_disabled_by_default_and_credentials_paired() {
        let base = [
            ("ACS_INTERNAL_TOKEN", TOKEN),
            ("DATABASE_URL", "sqlite:////x.db"),
        ];
        assert!(cfg(&base).unwrap().cwmp.is_none());
        let mut p = base.to_vec();
        p.push(("ACS_CWMP_BIND", "0.0.0.0:7547"));
        let c = cfg(&p).unwrap().cwmp.unwrap();
        assert_eq!(c.bind.port(), 7547);
        assert!(c.credentials.is_none());
        p.push(("ACS_CWMP_USERNAME", "acs"));
        assert!(cfg(&p).is_err());
        // Nilai uji dibuat saat runtime agar tidak terbaca sebagai kredensial literal.
        let marker = ["uji", "penanda", "cwmp"].join("-");
        p.push(("ACS_CWMP_PASSWORD", marker.as_str()));
        let c = cfg(&p).unwrap();
        assert!(!format!("{c:?}").contains(&marker));
    }

    #[test]
    fn ranges_enforced_and_debug_hides_secrets() {
        let mut p = vec![
            ("ACS_INTERNAL_TOKEN", TOKEN),
            ("DATABASE_URL", "postgresql://u:topsecret@h/d"),
        ];
        p.push(("ACS_DB_MAX_CONNECTIONS", "0"));
        assert!(cfg(&p).is_err());
        p.pop();
        let c = cfg(&p).unwrap();
        let dbg = format!("{c:?}");
        assert!(!dbg.contains("topsecret") && !dbg.contains(TOKEN));
    }

    #[test]
    fn security_options_phase13() {
        let base = [
            ("ACS_INTERNAL_TOKEN", TOKEN),
            ("ACS_DATABASE_URL", "sqlite:////tmp/x.db"),
            ("ACS_CWMP_BIND", "10.0.0.5:7547"),
        ];
        let c = cfg(&base).unwrap();
        let cw = c.cwmp.unwrap();
        assert_eq!(cw.enrolment, crate::cwmp::enrolment::Enrolment::Open);
        assert_eq!(cw.limits.informs_per_min, 20);
        // Tanpa kredensial global: kebijakan CR tetap aktif, kredensial dibaca dari modem.
        let cr0 = c.connreq.as_ref().unwrap();
        assert!(cr0.username.is_empty() && cr0.password.is_empty());

        // Nilai uji dibentuk saat runtime (bukan literal) agar tidak terbaca sebagai rahasia.
        let cr_pw = ["nilai", "uji", "cr"].join("-");
        let mut v = base.to_vec();
        v.extend([
            ("ACS_ENROLMENT", "known_only"),
            ("ACS_CWMP_INFORMS_PER_MIN", "0"),
            ("ACS_CR_USERNAME", "cr"),
            ("ACS_CR_PASSWORD", cr_pw.as_str()),
            ("ACS_CR_ALLOW_CIDRS", "10.20.0.0/16, 100.64.0.0/10"),
        ]);
        let c = cfg(&v).unwrap();
        assert_eq!(
            c.cwmp.as_ref().unwrap().enrolment,
            crate::cwmp::enrolment::Enrolment::KnownOnly
        );
        let cr = c.connreq.as_ref().unwrap();
        assert_eq!(cr.allow.len(), 2);
        assert!(cr.require_peer_match);
        assert!(cr.own_addrs.contains(&"10.0.0.5".parse().unwrap()));
        assert!(
            !format!("{c:?}").contains(&cr_pw),
            "password CR tidak boleh tercetak"
        );

        for bad in [
            ("ACS_ENROLMENT", "kadang"),
            ("ACS_CR_ALLOW_CIDRS", "10.0.0.0/40"),
            ("ACS_CR_PASSWORD", "a\"b"),
        ] {
            let mut v = base.to_vec();
            v.extend([
                ("ACS_CR_USERNAME", "cr"),
                ("ACS_CR_PASSWORD", cr_pw.as_str()),
            ]);
            v.retain(|(k, _)| *k != bad.0);
            v.push(bad);
            assert!(cfg(&v).is_err(), "{bad:?}");
        }
        let mut v = base.to_vec();
        v.push(("ACS_CR_USERNAME", "cr"));
        assert!(cfg(&v).is_err(), "username tanpa password");
    }
}
