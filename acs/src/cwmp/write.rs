//! Serializer pesan ACS → CPE.

use std::fmt::Write as _;

use super::model::*;

pub fn escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&apos;"),
            // Karakter kontrol selain tab/LF/CR tidak sah di XML 1.0: dibuang.
            c if (c as u32) < 0x20 && !matches!(c, '\t' | '\n' | '\r') => {}
            c => out.push(c),
        }
    }
    out
}

fn envelope(version: CwmpVersion, id: &str, body: &str) -> String {
    format!(
        concat!(
            r#"<?xml version="1.0" encoding="UTF-8"?>"#,
            r#"<soap-env:Envelope xmlns:soap-env="http://schemas.xmlsoap.org/soap/envelope/" xmlns:soap-enc="http://schemas.xmlsoap.org/soap/encoding/" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:cwmp="{ns}">"#,
            r#"<soap-env:Header><cwmp:ID soap-env:mustUnderstand="1">{id}</cwmp:ID></soap-env:Header>"#,
            r#"<soap-env:Body>{body}</soap-env:Body></soap-env:Envelope>"#
        ),
        ns = version.namespace(),
        id = escape(id),
        body = body
    )
}

pub fn inform_response(version: CwmpVersion, id: &str) -> String {
    envelope(
        version,
        id,
        "<cwmp:InformResponse><MaxEnvelopes>1</MaxEnvelopes></cwmp:InformResponse>",
    )
}

pub fn transfer_complete_response(version: CwmpVersion, id: &str, autonomous: bool) -> String {
    let tag = if autonomous {
        "AutonomousTransferCompleteResponse"
    } else {
        "TransferCompleteResponse"
    };
    envelope(version, id, &format!("<cwmp:{tag}/>"))
}

/// Metode yang didukung ACS ini (jawaban GetRPCMethods dari CPE).
pub const ACS_METHODS: &[&str] = &[
    "Inform",
    "GetRPCMethods",
    "TransferComplete",
    "AutonomousTransferComplete",
];

pub fn get_rpc_methods_response(version: CwmpVersion, id: &str) -> String {
    let mut s = format!(
        r#"<cwmp:GetRPCMethodsResponse><MethodList soap-enc:arrayType="xsd:string[{}]">"#,
        ACS_METHODS.len()
    );
    for m in ACS_METHODS {
        let _ = write!(s, "<string>{m}</string>");
    }
    s.push_str("</MethodList></cwmp:GetRPCMethodsResponse>");
    envelope(version, id, &s)
}

pub fn fault(version: CwmpVersion, id: &str, f: &Fault) -> String {
    envelope(
        version,
        id,
        &format!(
            "<soap-env:Fault><faultcode>Server</faultcode><faultstring>CWMP fault</faultstring><detail><cwmp:Fault><FaultCode>{}</FaultCode><FaultString>{}</FaultString></cwmp:Fault></detail></soap-env:Fault>",
            f.code,
            escape(&f.string)
        ),
    )
}

fn string_array(tag: &str, items: &[String]) -> String {
    let mut s = format!(
        r#"<{tag} soap-enc:arrayType="xsd:string[{}]">"#,
        items.len()
    );
    for i in items {
        let _ = write!(s, "<string>{}</string>", escape(i));
    }
    let _ = write!(s, "</{tag}>");
    s
}

/// Tipe xsd yang boleh dipakai di SetParameterValues; selain ini ditolak sebelum dikirim.
pub const XSD_TYPES: &[&str] = &[
    "string",
    "int",
    "unsignedInt",
    "long",
    "unsignedLong",
    "boolean",
    "dateTime",
    "base64",
    "hexBinary",
];

pub fn request(version: CwmpVersion, id: &str, req: &AcsRequest) -> String {
    let body = match req {
        AcsRequest::GetRpcMethods => "<cwmp:GetRPCMethods/>".to_string(),
        AcsRequest::GetParameterValues { names } => {
            format!(
                "<cwmp:GetParameterValues>{}</cwmp:GetParameterValues>",
                string_array("ParameterNames", names)
            )
        }
        AcsRequest::SetParameterValues {
            params,
            parameter_key,
        } => {
            let mut s = format!(
                r#"<cwmp:SetParameterValues><ParameterList soap-enc:arrayType="cwmp:ParameterValueStruct[{}]">"#,
                params.len()
            );
            for p in params {
                let _ = write!(
                    s,
                    r#"<ParameterValueStruct><Name>{}</Name><Value xsi:type="xsd:{}">{}</Value></ParameterValueStruct>"#,
                    escape(&p.name),
                    escape(&p.xsd_type),
                    escape(&p.value)
                );
            }
            let _ = write!(
                s,
                "</ParameterList><ParameterKey>{}</ParameterKey></cwmp:SetParameterValues>",
                escape(parameter_key)
            );
            s
        }
        AcsRequest::GetParameterNames { path, next_level } => format!(
            "<cwmp:GetParameterNames><ParameterPath>{}</ParameterPath><NextLevel>{}</NextLevel></cwmp:GetParameterNames>",
            escape(path),
            if *next_level { "true" } else { "false" }
        ),
        AcsRequest::GetParameterAttributes { names } => {
            format!(
                "<cwmp:GetParameterAttributes>{}</cwmp:GetParameterAttributes>",
                string_array("ParameterNames", names)
            )
        }
        AcsRequest::SetParameterAttributes { params } => {
            let mut s = format!(
                r#"<cwmp:SetParameterAttributes><ParameterList soap-enc:arrayType="cwmp:SetParameterAttributesStruct[{}]">"#,
                params.len()
            );
            for p in params {
                let _ = write!(
                    s,
                    "<SetParameterAttributesStruct><Name>{}</Name><NotificationChange>{}</NotificationChange><Notification>{}</Notification><AccessListChange>{}</AccessListChange>{}</SetParameterAttributesStruct>",
                    escape(&p.name),
                    u8::from(p.notification.is_some()),
                    p.notification.unwrap_or(0),
                    u8::from(p.access_list.is_some()),
                    string_array("AccessList", p.access_list.as_deref().unwrap_or(&[]))
                );
            }
            s.push_str("</ParameterList></cwmp:SetParameterAttributes>");
            s
        }
        AcsRequest::AddObject {
            object,
            parameter_key,
        } => format!(
            "<cwmp:AddObject><ObjectName>{}</ObjectName><ParameterKey>{}</ParameterKey></cwmp:AddObject>",
            escape(object),
            escape(parameter_key)
        ),
        AcsRequest::DeleteObject {
            object,
            parameter_key,
        } => format!(
            "<cwmp:DeleteObject><ObjectName>{}</ObjectName><ParameterKey>{}</ParameterKey></cwmp:DeleteObject>",
            escape(object),
            escape(parameter_key)
        ),
        AcsRequest::Reboot { command_key } => format!(
            "<cwmp:Reboot><CommandKey>{}</CommandKey></cwmp:Reboot>",
            escape(command_key)
        ),
        AcsRequest::FactoryReset => "<cwmp:FactoryReset/>".to_string(),
        AcsRequest::Download(d) => format!(
            "<cwmp:Download><CommandKey>{}</CommandKey><FileType>{}</FileType><URL>{}</URL><Username>{}</Username><Password>{}</Password><FileSize>{}</FileSize><TargetFileName>{}</TargetFileName><DelaySeconds>{}</DelaySeconds><SuccessURL></SuccessURL><FailureURL></FailureURL></cwmp:Download>",
            escape(&d.command_key),
            escape(&d.file_type),
            escape(&d.url),
            escape(&d.username),
            escape(&d.password),
            d.file_size,
            escape(&d.target_file_name),
            d.delay_seconds
        ),
        AcsRequest::Upload {
            command_key,
            file_type,
            url,
            username,
            password,
            delay_seconds,
        } => format!(
            "<cwmp:Upload><CommandKey>{}</CommandKey><FileType>{}</FileType><URL>{}</URL><Username>{}</Username><Password>{}</Password><DelaySeconds>{}</DelaySeconds></cwmp:Upload>",
            escape(command_key),
            escape(file_type),
            escape(url),
            escape(username),
            escape(password),
            delay_seconds
        ),
        AcsRequest::ScheduleInform {
            delay_seconds,
            command_key,
        } => format!(
            "<cwmp:ScheduleInform><DelaySeconds>{}</DelaySeconds><CommandKey>{}</CommandKey></cwmp:ScheduleInform>",
            delay_seconds,
            escape(command_key)
        ),
    };
    envelope(version, id, &body)
}

/// Validasi permintaan sebelum dikirim, agar CPE tidak menerima XML yang
/// dijamin ditolak (mis. tipe xsd salah, nama parameter kosong).
pub fn validate(req: &AcsRequest) -> Result<(), String> {
    let path_ok = |p: &str| !p.is_empty() && p.len() <= 256 && !p.contains(char::is_whitespace);
    match req {
        AcsRequest::GetParameterValues { names } | AcsRequest::GetParameterAttributes { names } => {
            if names.is_empty() || !names.iter().all(|n| path_ok(n)) {
                return Err("nama parameter kosong/tidak valid".into());
            }
        }
        AcsRequest::SetParameterValues {
            params,
            parameter_key,
        } => {
            if params.is_empty() {
                return Err("tidak ada parameter".into());
            }
            for p in params {
                if !path_ok(&p.name) || p.name.ends_with('.') {
                    return Err(format!("nama parameter tidak valid: {}", p.name));
                }
                if !XSD_TYPES.contains(&p.xsd_type.as_str()) {
                    return Err(format!("tipe xsd tidak didukung: {}", p.xsd_type));
                }
            }
            if parameter_key.len() > 32 {
                return Err("ParameterKey maks 32 karakter".into());
            }
        }
        AcsRequest::GetParameterNames { path, .. } => {
            if path.contains(char::is_whitespace) || path.len() > 256 {
                return Err("path tidak valid".into());
            }
        }
        AcsRequest::AddObject { object, .. } | AcsRequest::DeleteObject { object, .. } => {
            if !path_ok(object) || !object.ends_with('.') {
                return Err("nama objek harus diakhiri titik".into());
            }
        }
        AcsRequest::Download(d) if !is_http(&d.url) => {
            return Err("URL download harus http/https".into());
        }
        AcsRequest::Upload { url, .. } if !is_http(url) => {
            return Err("URL upload harus http/https".into());
        }
        _ => {}
    }
    for key in command_keys(req) {
        if key.len() > 32 {
            return Err("CommandKey maks 32 karakter".into());
        }
    }
    Ok(())
}

fn is_http(url: &str) -> bool {
    url.starts_with("http://") || url.starts_with("https://")
}

fn command_keys(req: &AcsRequest) -> Vec<&str> {
    match req {
        AcsRequest::Reboot { command_key }
        | AcsRequest::ScheduleInform { command_key, .. }
        | AcsRequest::Upload { command_key, .. } => vec![command_key],
        AcsRequest::Download(d) => vec![&d.command_key],
        _ => vec![],
    }
}
