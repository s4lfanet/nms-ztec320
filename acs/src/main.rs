use std::process::ExitCode;
use std::sync::Arc;

use salfanet_acs::app::{self, AppState};
use salfanet_acs::config::Config;
use salfanet_acs::cwmp::server::{self as cwmp_server, CwmpState};
use salfanet_acs::db;
use salfanet_acs::metrics::Metrics;
use salfanet_acs::persist::{self, DbEventSink, DbSink, Dialect};
use salfanet_acs::tasks::{self, TaskQueue};
use tracing_subscriber::EnvFilter;

#[tokio::main]
async fn main() -> ExitCode {
    let cfg = match Config::from_env() {
        Ok(c) => c,
        Err(e) => {
            eprintln!("salfanet-acs: konfigurasi tidak valid: {e}");
            return ExitCode::from(2);
        }
    };
    // Profil vendor ditanam di biner; profil rusak = jangan jalan (lebih baik gagal di awal).
    if let Err(e) = salfanet_acs::profiles::builtin() {
        eprintln!("salfanet-acs: {e}");
        return ExitCode::from(2);
    }
    init_tracing(cfg.log_json);
    tracing::info!(config = ?cfg, version = env!("CARGO_PKG_VERSION"), "salfanet-acs mulai");

    let pool = match db::connect(&cfg).await {
        Ok(p) => p,
        Err(e) => {
            tracing::error!(error = %e, "URL database tidak dapat dipakai");
            return ExitCode::from(2);
        }
    };

    let listener = match tokio::net::TcpListener::bind(cfg.internal_bind).await {
        Ok(l) => l,
        Err(e) => {
            tracing::error!(error = %e, bind = %cfg.internal_bind, "gagal membuka port API internal");
            return ExitCode::from(1);
        }
    };
    let grace = cfg.shutdown_grace;

    // Endpoint CWMP hanya dibuka bila ACS_CWMP_BIND diset. Inform disimpan ke tabel
    // acs_*; tugas dari antrean dikirim pada sesi perangkat berikutnya.
    let mut cwmp_task = None;
    let mut sink_ref = None;

    // Antrean tugas persisten. Tugas `running` dari proses sebelumnya dipulihkan dulu.
    let dialect = Dialect::from_url(&cfg.database_url);
    if cfg.field_cipher.is_none() {
        tracing::warn!(
            "CREDENTIAL_ENCRYPTION_KEY/SECRET_KEY tidak diset — tugas berisi password/PSK akan ditolak"
        );
    }
    let queue = Arc::new(TaskQueue::new(
        pool.clone(),
        dialect,
        cfg.field_cipher.clone(),
    ));
    match queue.recover_running().await {
        Ok(0) => {}
        Ok(n) => tracing::warn!(tasks = n, "tugas yang terputus oleh restart dipulihkan"),
        Err(e) => tracing::warn!(error = %e, "pemulihan tugas dilewati (tabel belum ada?)"),
    }
    tasks::spawn_maintenance(queue.clone());
    let cwmp_state = match cfg.cwmp.clone() {
        None => {
            tracing::info!("endpoint CWMP nonaktif (ACS_CWMP_BIND tidak diset)");
            None
        }
        Some(cc) => {
            if cc.credentials.is_none() {
                tracing::warn!(
                    "endpoint CWMP tanpa autentikasi — pakai hanya di jaringan manajemen tertutup"
                );
            }
            let l = match tokio::net::TcpListener::bind(cc.bind).await {
                Ok(l) => l,
                Err(e) => {
                    tracing::error!(error = %e, bind = %cc.bind, "gagal membuka port CWMP");
                    return ExitCode::from(1);
                }
            };
            let sink = Arc::new(DbEventSink::new(DbSink::new(pool.clone(), dialect)));
            persist::spawn_pruner(sink.clone());
            sink_ref = Some(sink.clone());
            let st = CwmpState::new(cc.clone(), queue.clone(), sink);
            cwmp_server::spawn_sweeper(st.clone());
            let svc = cwmp_server::router(st.clone())
                .into_make_service_with_connect_info::<std::net::SocketAddr>();
            tracing::info!(bind = %cc.bind, "endpoint CWMP siap");
            cwmp_task = Some(tokio::spawn(async move {
                axum::serve(l, svc)
                    .with_graceful_shutdown(shutdown_signal())
                    .await
            }));
            Some(st)
        }
    };

    let connreq = Arc::new(salfanet_acs::connreq::ConnReq::new(cfg.connreq.clone()));
    let state = Arc::new(AppState {
        cfg,
        pool: pool.clone(),
        metrics: Metrics::default(),
        cwmp: cwmp_state,
        sink: sink_ref,
        tasks: Some(queue),
        connreq,
    });
    let server =
        axum::serve(listener, app::router(state)).with_graceful_shutdown(shutdown_signal());

    tracing::info!("API internal siap");
    // Server berhenti menerima koneksi baru saat sinyal datang; permintaan yang sedang
    // berjalan diberi waktu `grace` sebelum proses keluar paksa.
    let result = server.await;
    if let Some(t) = cwmp_task {
        let _ = tokio::time::timeout(grace, t).await;
    }
    let _ = tokio::time::timeout(grace, pool.close()).await;
    match result {
        Ok(()) => {
            tracing::info!("salfanet-acs berhenti");
            ExitCode::SUCCESS
        }
        Err(e) => {
            tracing::error!(error = %e, "server berhenti dengan error");
            ExitCode::from(1)
        }
    }
}

fn init_tracing(json: bool) {
    let filter = EnvFilter::try_from_env("ACS_LOG").unwrap_or_else(|_| EnvFilter::new("info"));
    let builder = tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_target(false);
    if json {
        builder.json().init();
    } else {
        builder.init();
    }
}

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    #[cfg(unix)]
    let term = async {
        if let Ok(mut s) = tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
        {
            s.recv().await;
        }
    };
    #[cfg(not(unix))]
    let term = std::future::pending::<()>();
    tokio::select! {
        _ = ctrl_c => {},
        _ = term => {},
    }
    tracing::info!("sinyal berhenti diterima");
}
