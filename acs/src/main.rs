use std::process::ExitCode;
use std::sync::Arc;

use salfanet_acs::app::{self, AppState};
use salfanet_acs::config::Config;
use salfanet_acs::db;
use salfanet_acs::metrics::Metrics;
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
    let state = Arc::new(AppState {
        cfg,
        pool: pool.clone(),
        metrics: Metrics::default(),
    });
    let server =
        axum::serve(listener, app::router(state)).with_graceful_shutdown(shutdown_signal());

    tracing::info!("API internal siap");
    // Server berhenti menerima koneksi baru saat sinyal datang; permintaan yang sedang
    // berjalan diberi waktu `grace` sebelum proses keluar paksa.
    let result = server.await;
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
