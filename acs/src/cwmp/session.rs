//! Mesin status satu sesi CWMP (TR-069 §3.7.1), terpisah dari HTTP.
//!
//! Alur: CPE `Inform` → ACS `InformResponse` → (permintaan CPE: GetRPCMethods,
//! TransferComplete) → CPE POST kosong → giliran ACS: kirim satu permintaan,
//! tunggu jawaban/fault, ulangi → tidak ada pekerjaan → HTTP 204 (sesi selesai).

use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;
use std::time::Instant;

use super::model::*;
use super::write;

pub type BoxFut<'a, T> = Pin<Box<dyn Future<Output = T> + Send + 'a>>;

/// Hasil akhir satu permintaan ACS.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Outcome {
    Response(Response),
    Fault(Fault),
    /// CPE menjawab dengan RPC lain / ID tidak cocok — hasil tidak dapat dipercaya.
    ProtocolError(String),
    /// Sesi berakhir (timeout, POST kosong, Inform baru) sebelum ada jawaban:
    /// permintaan MUNGKIN sudah dijalankan CPE. Bukan "gagal".
    Unknown(String),
}

/// Sumber pekerjaan untuk perangkat (diimplementasikan antrean persisten di Phase 10).
pub trait WorkSource: Send + Sync {
    /// Ambil permintaan berikutnya untuk perangkat; `task` diteruskan kembali ke `complete`.
    fn next<'a>(&'a self, device_key: &'a str) -> BoxFut<'a, Option<(u64, AcsRequest)>>;
    fn complete<'a>(&'a self, device_key: &'a str, task: u64, outcome: Outcome) -> BoxFut<'a, ()>;
}

/// Tidak ada pekerjaan: setiap sesi diakhiri setelah Inform. Dipakai sampai
/// antrean tugas persisten tersedia (Phase 10).
pub struct NoWork;

impl WorkSource for NoWork {
    fn next<'a>(&'a self, _: &'a str) -> BoxFut<'a, Option<(u64, AcsRequest)>> {
        Box::pin(async { None })
    }
    fn complete<'a>(&'a self, _: &'a str, _: u64, _: Outcome) -> BoxFut<'a, ()> {
        Box::pin(async {})
    }
}

/// Penerima peristiwa perangkat (disimpan ke DB di Phase 6; kini hanya log).
pub trait EventSink: Send + Sync {
    fn inform<'a>(&'a self, inform: &'a Inform, peer: Option<std::net::IpAddr>) -> BoxFut<'a, ()>;
    fn transfer_complete<'a>(
        &'a self,
        device_key: &'a str,
        tc: &'a TransferComplete,
        autonomous: bool,
    ) -> BoxFut<'a, ()>;
    /// Perangkat sudah terdaftar? Dipakai kebijakan `known_only`. Bawaan: selalu ya.
    /// `Err` = tidak bisa memastikan (DB bermasalah) → Inform ditolak sementara.
    fn is_known<'a>(&'a self, _device_key: &'a str) -> BoxFut<'a, Result<bool, ()>> {
        Box::pin(async { Ok(true) })
    }
}

pub struct LogSink;

impl EventSink for LogSink {
    fn inform<'a>(&'a self, i: &'a Inform, peer: Option<std::net::IpAddr>) -> BoxFut<'a, ()> {
        Box::pin(async move {
            let events: Vec<&str> = i.events.iter().map(|e| e.code.as_str()).collect();
            tracing::info!(
                device = %i.device.key(),
                manufacturer = %i.device.manufacturer,
                events = ?events,
                params = i.params.len(),
                peer = ?peer,
                "inform"
            );
        })
    }
    fn transfer_complete<'a>(
        &'a self,
        device_key: &'a str,
        tc: &'a TransferComplete,
        autonomous: bool,
    ) -> BoxFut<'a, ()> {
        Box::pin(async move {
            tracing::info!(device = device_key, command_key = %tc.command_key, fault = tc.fault_code, autonomous, "transfer complete");
        })
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Reply {
    /// HTTP 200 dengan body SOAP.
    Xml(String),
    /// HTTP 204: sesi selesai.
    End,
}

#[derive(Debug)]
enum State {
    Open,
    Awaiting {
        task: u64,
        request_id: String,
        rpc: &'static str,
    },
    Ended,
}

pub struct Session {
    pub device_key: String,
    pub version: CwmpVersion,
    pub peer: Option<std::net::IpAddr>,
    pub created: Instant,
    pub last_activity: Instant,
    pub rpc_count: u32,
    max_rpcs: u32,
    next_id: u64,
    state: State,
    work: Arc<dyn WorkSource>,
    sink: Arc<dyn EventSink>,
}

impl Session {
    /// Membuka sesi dari Inform dan mengembalikan InformResponse.
    pub async fn start(
        env: &CpeEnvelope,
        inform: &Inform,
        peer: Option<std::net::IpAddr>,
        max_rpcs: u32,
        work: Arc<dyn WorkSource>,
        sink: Arc<dyn EventSink>,
    ) -> (Session, Reply) {
        sink.inform(inform, peer).await;
        let now = Instant::now();
        let s = Session {
            device_key: inform.device.key(),
            version: env.version,
            peer,
            created: now,
            last_activity: now,
            rpc_count: 0,
            max_rpcs,
            next_id: 1,
            state: State::Open,
            work,
            sink,
        };
        let id = env.id.clone().unwrap_or_else(|| "1".into());
        (s, Reply::Xml(write::inform_response(env.version, &id)))
    }

    pub fn ended(&self) -> bool {
        matches!(self.state, State::Ended)
    }

    pub fn awaiting(&self) -> bool {
        matches!(self.state, State::Awaiting { .. })
    }

    /// Memproses POST berikutnya dalam sesi. `None` = POST kosong.
    pub async fn handle(&mut self, env: Option<CpeEnvelope>) -> Reply {
        self.last_activity = Instant::now();
        let Some(env) = env else {
            if let State::Awaiting { task, rpc, .. } =
                std::mem::replace(&mut self.state, State::Open)
            {
                // CPE mengirim POST kosong padahal ada permintaan yang belum dijawab.
                self.work
                    .complete(
                        &self.device_key,
                        task,
                        Outcome::Unknown(format!("{rpc}: CPE mengakhiri giliran tanpa jawaban")),
                    )
                    .await;
                return self.end();
            }
            return self.dispatch_next().await;
        };
        let reply_id = env.id.clone().unwrap_or_else(|| "1".into());
        match env.message {
            CpeMessage::Inform(_) => {
                // Inform kedua dalam satu sesi tidak sah; server membuka sesi baru.
                self.abandon("Inform baru dalam sesi yang sama").await;
                self.end()
            }
            CpeMessage::GetRpcMethods => {
                Reply::Xml(write::get_rpc_methods_response(self.version, &reply_id))
            }
            CpeMessage::TransferComplete(tc) => {
                self.sink
                    .transfer_complete(&self.device_key, &tc, false)
                    .await;
                Reply::Xml(write::transfer_complete_response(
                    self.version,
                    &reply_id,
                    false,
                ))
            }
            CpeMessage::AutonomousTransferComplete(tc) => {
                self.sink
                    .transfer_complete(&self.device_key, &tc, true)
                    .await;
                Reply::Xml(write::transfer_complete_response(
                    self.version,
                    &reply_id,
                    true,
                ))
            }
            CpeMessage::Unsupported(name) if !name.ends_with("Response") => {
                // Permintaan CPE yang tidak didukung ACS → fault 8000.
                Reply::Xml(write::fault(
                    self.version,
                    &reply_id,
                    &Fault::new(
                        acs_fault::METHOD_NOT_SUPPORTED,
                        format!("{name} tidak didukung"),
                    ),
                ))
            }
            CpeMessage::Unsupported(name) => {
                self.answer(
                    env.id.as_deref(),
                    Err(Outcome::ProtocolError(format!(
                        "respons tak dikenal: {name}"
                    ))),
                )
                .await
            }
            CpeMessage::Response(r) => self.answer(env.id.as_deref(), Ok(r)).await,
            CpeMessage::Fault(f) => self.answer(env.id.as_deref(), Err(Outcome::Fault(f))).await,
        }
    }

    async fn answer(&mut self, id: Option<&str>, result: Result<Response, Outcome>) -> Reply {
        let State::Awaiting {
            task,
            request_id,
            rpc,
        } = std::mem::replace(&mut self.state, State::Open)
        else {
            tracing::warn!(device = %self.device_key, "jawaban CPE tanpa permintaan yang menunggu");
            return self.end();
        };
        let outcome = match result {
            // Sebagian CPE tidak mengulang cwmp:ID; bila ada, harus sama.
            _ if id.is_some_and(|i| i != request_id) => Outcome::ProtocolError(format!(
                "cwmp:ID {} ≠ {}",
                id.unwrap_or_default(),
                request_id
            )),
            Ok(r) if r.request_name() != rpc => Outcome::ProtocolError(format!(
                "diharapkan {rpc}Response, diterima {}Response",
                r.request_name()
            )),
            Ok(r) => Outcome::Response(r),
            Err(o) => o,
        };
        self.work.complete(&self.device_key, task, outcome).await;
        self.dispatch_next().await
    }

    async fn dispatch_next(&mut self) -> Reply {
        if self.rpc_count >= self.max_rpcs {
            tracing::warn!(device = %self.device_key, rpcs = self.rpc_count, "batas RPC per sesi tercapai");
            return self.end();
        }
        loop {
            let Some((task, req)) = self.work.next(&self.device_key).await else {
                return self.end();
            };
            if let Err(e) = write::validate(&req) {
                self.work
                    .complete(
                        &self.device_key,
                        task,
                        Outcome::ProtocolError(format!("permintaan tidak valid: {e}")),
                    )
                    .await;
                continue;
            }
            let request_id = format!("acs-{}", self.next_id);
            self.next_id += 1;
            self.rpc_count += 1;
            let xml = write::request(self.version, &request_id, &req);
            self.state = State::Awaiting {
                task,
                request_id,
                rpc: req.name(),
            };
            return Reply::Xml(xml);
        }
    }

    /// Mengakhiri sesi tanpa jawaban (timeout/penggantian). Permintaan yang menunggu → `Unknown`.
    pub async fn abandon(&mut self, why: &str) {
        if let State::Awaiting { task, rpc, .. } = std::mem::replace(&mut self.state, State::Ended)
        {
            self.work
                .complete(
                    &self.device_key,
                    task,
                    Outcome::Unknown(format!("{rpc}: {why}")),
                )
                .await;
        }
        self.state = State::Ended;
    }

    fn end(&mut self) -> Reply {
        self.state = State::Ended;
        Reply::End
    }
}
