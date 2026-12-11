//! Parser envelope SOAP dari CPE.

use super::model::*;
use super::xml::{self, Node, XmlError};

const SOAP_ENV: &str = "http://schemas.xmlsoap.org/soap/envelope/";

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum ParseError {
    #[error(transparent)]
    Xml(#[from] XmlError),
    #[error("bukan SOAP Envelope")]
    NotEnvelope,
    #[error("Body kosong")]
    EmptyBody,
    #[error("Body berisi lebih dari satu RPC")]
    MultipleRpcs,
    #[error("field '{0}' tidak valid")]
    InvalidField(&'static str),
}

pub fn parse_envelope(input: &str) -> Result<CpeEnvelope, ParseError> {
    let root = xml::parse(input)?;
    if root.name != "Envelope" || (!root.ns.is_empty() && root.ns != SOAP_ENV) {
        return Err(ParseError::NotEnvelope);
    }
    let header = root.child("Header");
    let id = header
        .and_then(|h| h.child("ID"))
        .map(|n| n.text.trim().to_string())
        .filter(|s| !s.is_empty());
    let hold_requests = header
        .and_then(|h| h.child("HoldRequests"))
        .map(|n| matches!(n.text.trim(), "1" | "true"))
        .unwrap_or(false);

    let body = root.child("Body").ok_or(ParseError::EmptyBody)?;
    let mut rpcs = body.children.iter();
    let rpc = rpcs.next().ok_or(ParseError::EmptyBody)?;
    if rpcs.next().is_some() {
        return Err(ParseError::MultipleRpcs);
    }

    // Versi dari namespace RPC; untuk SOAP Fault, dari elemen cwmp:Fault di detail atau header.
    let version = CwmpVersion::from_namespace(&rpc.ns)
        .or_else(|| {
            header
                .and_then(|h| h.child("ID"))
                .and_then(|n| CwmpVersion::from_namespace(&n.ns))
        })
        .unwrap_or(CwmpVersion::DEFAULT);

    let message = if rpc.name == "Fault" {
        CpeMessage::Fault(parse_fault(rpc)?)
    } else {
        parse_rpc(rpc)?
    };
    Ok(CpeEnvelope {
        id,
        hold_requests,
        version,
        message,
    })
}

fn num<T: std::str::FromStr>(
    n: &Node,
    name: &'static str,
    default: Option<T>,
) -> Result<T, ParseError> {
    let t = n.child_text(name);
    if t.is_empty() {
        return default.ok_or(ParseError::InvalidField(name));
    }
    t.parse().map_err(|_| ParseError::InvalidField(name))
}

fn parse_rpc(rpc: &Node) -> Result<CpeMessage, ParseError> {
    Ok(match rpc.name.as_str() {
        "Inform" => CpeMessage::Inform(parse_inform(rpc)?),
        "GetRPCMethods" => CpeMessage::GetRpcMethods,
        "TransferComplete" => CpeMessage::TransferComplete(parse_transfer(rpc)?),
        "AutonomousTransferComplete" => {
            CpeMessage::AutonomousTransferComplete(parse_transfer(rpc)?)
        }
        "GetRPCMethodsResponse" => CpeMessage::Response(Response::GetRpcMethods {
            methods: rpc
                .child("MethodList")
                .map(|l| {
                    l.children_named("string")
                        .map(|s| s.text.trim().to_string())
                        .collect()
                })
                .unwrap_or_default(),
        }),
        "GetParameterValuesResponse" => CpeMessage::Response(Response::GetParameterValues {
            params: param_values(rpc),
        }),
        "SetParameterValuesResponse" => CpeMessage::Response(Response::SetParameterValues {
            status: num(rpc, "Status", None)?,
        }),
        "GetParameterNamesResponse" => CpeMessage::Response(Response::GetParameterNames {
            params: rpc
                .child("ParameterList")
                .map(|l| {
                    l.children_named("ParameterInfoStruct")
                        .map(|p| ParamInfo {
                            name: p.child_text("Name"),
                            writable: matches!(p.child_text("Writable").as_str(), "1" | "true"),
                        })
                        .collect()
                })
                .unwrap_or_default(),
        }),
        "GetParameterAttributesResponse" => {
            CpeMessage::Response(Response::GetParameterAttributes {
                params: rpc
                    .child("ParameterList")
                    .map(|l| {
                        l.children_named("ParameterAttributeStruct")
                            .map(|p| ParamAttribute {
                                name: p.child_text("Name"),
                                notification: p.child_text("Notification").parse().unwrap_or(0),
                                access_list: p
                                    .child("AccessList")
                                    .map(|a| {
                                        a.children_named("string")
                                            .map(|s| s.text.trim().to_string())
                                            .collect()
                                    })
                                    .unwrap_or_default(),
                            })
                            .collect()
                    })
                    .unwrap_or_default(),
            })
        }
        "SetParameterAttributesResponse" => CpeMessage::Response(Response::SetParameterAttributes),
        "AddObjectResponse" => CpeMessage::Response(Response::AddObject {
            instance: num(rpc, "InstanceNumber", None)?,
            status: num(rpc, "Status", None)?,
        }),
        "DeleteObjectResponse" => CpeMessage::Response(Response::DeleteObject {
            status: num(rpc, "Status", None)?,
        }),
        "RebootResponse" => CpeMessage::Response(Response::Reboot),
        "FactoryResetResponse" => CpeMessage::Response(Response::FactoryReset),
        "DownloadResponse" => CpeMessage::Response(Response::Download {
            status: num(rpc, "Status", None)?,
            start_time: rpc.child_text("StartTime"),
            complete_time: rpc.child_text("CompleteTime"),
        }),
        "UploadResponse" => CpeMessage::Response(Response::Upload {
            status: num(rpc, "Status", None)?,
            start_time: rpc.child_text("StartTime"),
            complete_time: rpc.child_text("CompleteTime"),
        }),
        "ScheduleInformResponse" => CpeMessage::Response(Response::ScheduleInform),
        other => CpeMessage::Unsupported(other.chars().take(64).collect()),
    })
}

fn param_values(rpc: &Node) -> Vec<ParamValue> {
    rpc.child("ParameterList")
        .map(|l| {
            l.children_named("ParameterValueStruct")
                .map(|p| {
                    let v = p.child("Value");
                    ParamValue {
                        name: p.child_text("Name"),
                        value: v.map(|v| v.text.clone()).unwrap_or_default(),
                        xsd_type: v
                            .and_then(|v| v.attr("type"))
                            .map(|t| t.rsplit(':').next().unwrap_or(t).to_string())
                            .unwrap_or_else(|| "string".into()),
                    }
                })
                .collect()
        })
        .unwrap_or_default()
}

fn parse_inform(rpc: &Node) -> Result<Inform, ParseError> {
    let d = rpc
        .child("DeviceId")
        .ok_or(ParseError::InvalidField("DeviceId"))?;
    let device = DeviceId {
        manufacturer: d.child_text("Manufacturer"),
        oui: d.child_text("OUI"),
        product_class: d.child_text("ProductClass"),
        serial_number: d.child_text("SerialNumber"),
    };
    if device.oui.is_empty() || device.serial_number.is_empty() {
        return Err(ParseError::InvalidField("DeviceId"));
    }
    let events = rpc
        .child("Event")
        .map(|e| {
            e.children_named("EventStruct")
                .map(|s| Event {
                    code: s.child_text("EventCode"),
                    command_key: s.child_text("CommandKey"),
                })
                .filter(|e| !e.code.is_empty())
                .collect()
        })
        .unwrap_or_default();
    Ok(Inform {
        device,
        events,
        max_envelopes: num(rpc, "MaxEnvelopes", Some(1))?,
        current_time: rpc.child_text("CurrentTime"),
        retry_count: num(rpc, "RetryCount", Some(0))?,
        params: param_values(rpc),
    })
}

fn parse_transfer(rpc: &Node) -> Result<TransferComplete, ParseError> {
    let f = rpc.child("FaultStruct");
    Ok(TransferComplete {
        command_key: rpc.child_text("CommandKey"),
        fault_code: f
            .map(|f| f.child_text("FaultCode").parse().unwrap_or(0))
            .unwrap_or(0),
        fault_string: f.map(|f| f.child_text("FaultString")).unwrap_or_default(),
        start_time: rpc.child_text("StartTime"),
        complete_time: rpc.child_text("CompleteTime"),
    })
}

fn parse_fault(soap_fault: &Node) -> Result<Fault, ParseError> {
    let cwmp = soap_fault
        .child("detail")
        .and_then(|d| d.child("Fault"))
        .ok_or(ParseError::InvalidField("Fault"))?;
    Ok(Fault {
        code: num(cwmp, "FaultCode", None)?,
        string: cwmp.child_text("FaultString"),
        spv_faults: cwmp
            .children_named("SetParameterValuesFault")
            .map(|f| SpvFault {
                name: f.child_text("ParameterName"),
                code: f.child_text("FaultCode").parse().unwrap_or(0),
                string: f.child_text("FaultString"),
            })
            .collect(),
    })
}
