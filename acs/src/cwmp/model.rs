//! Tipe pesan CWMP (TR-069 Amendment 6, RPC dasar).

use serde::{Deserialize, Serialize};

/// Versi namespace `urn:dslforum-org:cwmp-1-N` yang dipakai CPE pada sesi ini.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CwmpVersion(pub u8);

impl CwmpVersion {
    pub const DEFAULT: CwmpVersion = CwmpVersion(0);
    pub fn namespace(self) -> String {
        format!("urn:dslforum-org:cwmp-1-{}", self.0)
    }
    pub fn from_namespace(ns: &str) -> Option<Self> {
        let n: u8 = ns.strip_prefix("urn:dslforum-org:cwmp-1-")?.parse().ok()?;
        (n <= 4).then_some(CwmpVersion(n))
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct DeviceId {
    pub manufacturer: String,
    pub oui: String,
    pub product_class: String,
    pub serial_number: String,
}

impl DeviceId {
    /// Kunci identitas perangkat gaya umum ACS: `OUI-ProductClass-Serial`.
    pub fn key(&self) -> String {
        if self.product_class.is_empty() {
            format!("{}-{}", self.oui, self.serial_number)
        } else {
            format!("{}-{}-{}", self.oui, self.product_class, self.serial_number)
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Event {
    pub code: String,
    pub command_key: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParamValue {
    pub name: String,
    pub value: String,
    /// Tipe `xsi:type` tanpa prefiks (mis. `string`, `unsignedInt`).
    #[serde(default = "default_xsd")]
    pub xsd_type: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Inform {
    pub device: DeviceId,
    pub events: Vec<Event>,
    pub max_envelopes: u32,
    pub current_time: String,
    pub retry_count: u32,
    pub params: Vec<ParamValue>,
}

impl Inform {
    pub fn has_event(&self, code: &str) -> bool {
        self.events
            .iter()
            .any(|e| e.code.eq_ignore_ascii_case(code))
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TransferComplete {
    pub command_key: String,
    pub fault_code: u32,
    pub fault_string: String,
    pub start_time: String,
    pub complete_time: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParamInfo {
    pub name: String,
    pub writable: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParamAttribute {
    pub name: String,
    pub notification: u8,
    pub access_list: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpvFault {
    pub name: String,
    pub code: u32,
    pub string: String,
}

/// Fault CWMP (dari CPE atau dikirim ACS).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Fault {
    pub code: u32,
    pub string: String,
    pub spv_faults: Vec<SpvFault>,
}

impl Fault {
    pub fn new(code: u32, s: impl Into<String>) -> Self {
        Fault {
            code,
            string: s.into(),
            spv_faults: Vec::new(),
        }
    }
}

/// Kode fault ACS (TR-069 tabel A.5.1).
pub mod acs_fault {
    pub const METHOD_NOT_SUPPORTED: u32 = 8000;
    pub const REQUEST_DENIED: u32 = 8001;
    pub const INTERNAL_ERROR: u32 = 8002;
    pub const INVALID_ARGUMENTS: u32 = 8003;
    pub const RESOURCES_EXCEEDED: u32 = 8004;
    pub const RETRY_REQUEST: u32 = 8005;
}

/// Respons CPE atas permintaan ACS.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(tag = "rpc")]
pub enum Response {
    #[serde(rename = "GetRPCMethods")]
    GetRpcMethods {
        methods: Vec<String>,
    },
    GetParameterValues {
        params: Vec<ParamValue>,
    },
    SetParameterValues {
        status: u32,
    },
    GetParameterNames {
        params: Vec<ParamInfo>,
    },
    GetParameterAttributes {
        params: Vec<ParamAttribute>,
    },
    SetParameterAttributes,
    AddObject {
        instance: u32,
        status: u32,
    },
    DeleteObject {
        status: u32,
    },
    Reboot,
    FactoryReset,
    Download {
        status: u32,
        start_time: String,
        complete_time: String,
    },
    Upload {
        status: u32,
        start_time: String,
        complete_time: String,
    },
    ScheduleInform,
}

impl Response {
    /// Nama RPC permintaan yang dijawab respons ini.
    pub fn request_name(&self) -> &'static str {
        match self {
            Response::GetRpcMethods { .. } => "GetRPCMethods",
            Response::GetParameterValues { .. } => "GetParameterValues",
            Response::SetParameterValues { .. } => "SetParameterValues",
            Response::GetParameterNames { .. } => "GetParameterNames",
            Response::GetParameterAttributes { .. } => "GetParameterAttributes",
            Response::SetParameterAttributes => "SetParameterAttributes",
            Response::AddObject { .. } => "AddObject",
            Response::DeleteObject { .. } => "DeleteObject",
            Response::Reboot => "Reboot",
            Response::FactoryReset => "FactoryReset",
            Response::Download { .. } => "Download",
            Response::Upload { .. } => "Upload",
            Response::ScheduleInform => "ScheduleInform",
        }
    }
}

/// Isi pesan dari CPE ke ACS.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CpeMessage {
    Inform(Inform),
    /// Permintaan CPE (CPE → ACS).
    GetRpcMethods,
    TransferComplete(TransferComplete),
    AutonomousTransferComplete(TransferComplete),
    /// Jawaban atas permintaan ACS.
    Response(Response),
    Fault(Fault),
    /// RPC yang dikenali sebagai CWMP tetapi tidak didukung ACS ini.
    Unsupported(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CpeEnvelope {
    pub id: Option<String>,
    pub hold_requests: bool,
    pub version: CwmpVersion,
    pub message: CpeMessage,
}

/// Permintaan ACS ke CPE.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "rpc", deny_unknown_fields)]
pub enum AcsRequest {
    #[serde(rename = "GetRPCMethods")]
    GetRpcMethods,
    GetParameterValues {
        names: Vec<String>,
    },
    SetParameterValues {
        params: Vec<ParamValue>,
        parameter_key: String,
    },
    GetParameterNames {
        path: String,
        next_level: bool,
    },
    GetParameterAttributes {
        names: Vec<String>,
    },
    SetParameterAttributes {
        params: Vec<SetAttribute>,
    },
    AddObject {
        object: String,
        parameter_key: String,
    },
    DeleteObject {
        object: String,
        parameter_key: String,
    },
    Reboot {
        command_key: String,
    },
    FactoryReset,
    Download(Download),
    Upload {
        command_key: String,
        file_type: String,
        url: String,
        username: String,
        password: String,
        delay_seconds: u32,
    },
    ScheduleInform {
        delay_seconds: u32,
        command_key: String,
    },
}

impl AcsRequest {
    pub fn name(&self) -> &'static str {
        match self {
            AcsRequest::GetRpcMethods => "GetRPCMethods",
            AcsRequest::GetParameterValues { .. } => "GetParameterValues",
            AcsRequest::SetParameterValues { .. } => "SetParameterValues",
            AcsRequest::GetParameterNames { .. } => "GetParameterNames",
            AcsRequest::GetParameterAttributes { .. } => "GetParameterAttributes",
            AcsRequest::SetParameterAttributes { .. } => "SetParameterAttributes",
            AcsRequest::AddObject { .. } => "AddObject",
            AcsRequest::DeleteObject { .. } => "DeleteObject",
            AcsRequest::Reboot { .. } => "Reboot",
            AcsRequest::FactoryReset => "FactoryReset",
            AcsRequest::Download(_) => "Download",
            AcsRequest::Upload { .. } => "Upload",
            AcsRequest::ScheduleInform { .. } => "ScheduleInform",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SetAttribute {
    pub name: String,
    pub notification: Option<u8>,
    pub access_list: Option<Vec<String>>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Download {
    pub command_key: String,
    pub file_type: String,
    pub url: String,
    pub username: String,
    pub password: String,
    pub file_size: u64,
    pub target_file_name: String,
    pub delay_seconds: u32,
}

fn default_xsd() -> String {
    "string".into()
}
