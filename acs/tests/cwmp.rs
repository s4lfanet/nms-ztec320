//! Tes protokol CWMP: parser, serializer, mesin sesi, dan alur HTTP lengkap.
//! Fixture XML ditulis mengikuti bentuk TR-069 Amendment 6 dan variasi umum
//! (prefiks namespace berbeda, versi cwmp-1-0..1-2, header tanpa ID). Ini bukan
//! bukti kompatibilitas modem fisik.

use std::net::SocketAddr;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use axum::body::Body;
use axum::extract::ConnectInfo;
use axum::http::{Request, StatusCode, header};
use http_body_util::BodyExt;
use salfanet_acs::cwmp::model::*;
use salfanet_acs::cwmp::parse::{ParseError, parse_envelope};
use salfanet_acs::cwmp::server::{self, CwmpConfig, CwmpState};
use salfanet_acs::cwmp::session::{BoxFut, LogSink, Outcome, WorkSource};
use salfanet_acs::cwmp::write;
use salfanet_acs::cwmp::xml::XmlError;
use tower::ServiceExt;

fn inform_xml(prefix: &str, ns_ver: u8, serial: &str, with_id: bool, events: &[&str]) -> String {
    let ev: String = events
        .iter()
        .map(|e| {
            format!(
                "<EventStruct><EventCode>{e}</EventCode><CommandKey></CommandKey></EventStruct>"
            )
        })
        .collect();
    let header = if with_id {
        format!(
            "<{prefix}:Header><cwmp:ID {prefix}:mustUnderstand=\"1\">inf-1</cwmp:ID></{prefix}:Header>"
        )
    } else {
        String::new()
    };
    format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<{prefix}:Envelope xmlns:{prefix}="http://schemas.xmlsoap.org/soap/envelope/" xmlns:SOAP-ENC="http://schemas.xmlsoap.org/soap/encoding/" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xmlns:cwmp="urn:dslforum-org:cwmp-1-{ns_ver}">
{header}
<{prefix}:Body><cwmp:Inform>
<DeviceId><Manufacturer>Huawei Technologies Co., Ltd</Manufacturer><OUI>00259E</OUI><ProductClass>EG8145V5</ProductClass><SerialNumber>{serial}</SerialNumber></DeviceId>
<Event SOAP-ENC:arrayType="cwmp:EventStruct[{n}]">{ev}</Event>
<MaxEnvelopes>1</MaxEnvelopes><CurrentTime>2026-12-11T05:00:00+07:00</CurrentTime><RetryCount>0</RetryCount>
<ParameterList SOAP-ENC:arrayType="cwmp:ParameterValueStruct[2]">
<ParameterValueStruct><Name>InternetGatewayDevice.DeviceInfo.SoftwareVersion</Name><Value xsi:type="xsd:string">V5R020C00S115</Value></ParameterValueStruct>
<ParameterValueStruct><Name>InternetGatewayDevice.ManagementServer.ConnectionRequestURL</Name><Value xsi:type="xsd:string">http://10.0.0.2:7547/abc</Value></ParameterValueStruct>
</ParameterList></cwmp:Inform></{prefix}:Body></{prefix}:Envelope>"#,
        n = events.len()
    )
}

fn soap(id: &str, body: &str) -> String {
    format!(
        r#"<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:cwmp="urn:dslforum-org:cwmp-1-0" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><soapenv:Header><cwmp:ID soapenv:mustUnderstand="1">{id}</cwmp:ID></soapenv:Header><soapenv:Body>{body}</soapenv:Body></soapenv:Envelope>"#
    )
}

// ---------- parser ----------

#[test]
fn parses_inform_with_various_prefixes_and_versions() {
    for (prefix, ver) in [("SOAP-ENV", 0), ("soap", 1), ("soapenv", 2)] {
        let env = parse_envelope(&inform_xml(
            prefix,
            ver,
            "HWTC12345678",
            true,
            &["0 BOOTSTRAP", "1 BOOT"],
        ))
        .unwrap();
        assert_eq!(env.version, CwmpVersion(ver));
        assert_eq!(env.id.as_deref(), Some("inf-1"));
        let CpeMessage::Inform(i) = env.message else {
            panic!("bukan Inform")
        };
        assert_eq!(i.device.key(), "00259E-EG8145V5-HWTC12345678");
        assert!(i.has_event("0 bootstrap"));
        assert_eq!(i.params.len(), 2);
        assert_eq!(i.params[0].xsd_type, "string");
    }
}

#[test]
fn inform_without_header_id_is_accepted() {
    let env = parse_envelope(&inform_xml("SOAP-ENV", 0, "X1", false, &["2 PERIODIC"])).unwrap();
    assert_eq!(env.id, None);
}

#[test]
fn inform_requires_oui_and_serial() {
    let xml = inform_xml("SOAP-ENV", 0, "", true, &["2 PERIODIC"]);
    assert_eq!(
        parse_envelope(&xml).unwrap_err(),
        ParseError::InvalidField("DeviceId")
    );
}

#[test]
fn rejects_xxe_and_non_soap() {
    let xxe = format!(
        r#"<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>{}"#,
        soap("1", "<cwmp:Inform/>")
    );
    assert_eq!(
        parse_envelope(&xxe).unwrap_err(),
        ParseError::Xml(XmlError::Doctype)
    );
    assert_eq!(
        parse_envelope("<html><body/></html>").unwrap_err(),
        ParseError::NotEnvelope
    );
    assert_eq!(
        parse_envelope(&soap("1", "<cwmp:RebootResponse/><cwmp:RebootResponse/>")).unwrap_err(),
        ParseError::MultipleRpcs
    );
}

#[test]
fn parses_responses_and_faults() {
    let gpv = soap(
        "acs-1",
        r#"<cwmp:GetParameterValuesResponse><ParameterList><ParameterValueStruct><Name>A.B</Name><Value xsi:type="xsd:unsignedInt">5</Value></ParameterValueStruct><ParameterValueStruct><Name>A.C</Name><Value>x &amp; y</Value></ParameterValueStruct></ParameterList></cwmp:GetParameterValuesResponse>"#,
    );
    let CpeMessage::Response(Response::GetParameterValues { params: p }) =
        parse_envelope(&gpv).unwrap().message
    else {
        panic!()
    };
    assert_eq!(
        p[0],
        ParamValue {
            name: "A.B".into(),
            value: "5".into(),
            xsd_type: "unsignedInt".into()
        }
    );
    assert_eq!(p[1].value, "x & y");
    assert_eq!(p[1].xsd_type, "string");

    let gpn = soap(
        "acs-2",
        "<cwmp:GetParameterNamesResponse><ParameterList><ParameterInfoStruct><Name>A.</Name><Writable>0</Writable></ParameterInfoStruct><ParameterInfoStruct><Name>A.X</Name><Writable>1</Writable></ParameterInfoStruct></ParameterList></cwmp:GetParameterNamesResponse>",
    );
    let CpeMessage::Response(Response::GetParameterNames { params: n }) =
        parse_envelope(&gpn).unwrap().message
    else {
        panic!()
    };
    assert_eq!(
        n,
        vec![
            ParamInfo {
                name: "A.".into(),
                writable: false
            },
            ParamInfo {
                name: "A.X".into(),
                writable: true
            }
        ]
    );

    let fault = soap(
        "acs-3",
        "<soapenv:Fault><faultcode>Client</faultcode><faultstring>CWMP fault</faultstring><detail><cwmp:Fault><FaultCode>9003</FaultCode><FaultString>Invalid arguments</FaultString><SetParameterValuesFault><ParameterName>A.RO</ParameterName><FaultCode>9008</FaultCode><FaultString>non-writable</FaultString></SetParameterValuesFault></cwmp:Fault></detail></soapenv:Fault>",
    );
    let env = parse_envelope(&fault).unwrap();
    assert_eq!(env.version, CwmpVersion(0));
    let CpeMessage::Fault(f) = env.message else {
        panic!()
    };
    assert_eq!(f.code, 9003);
    assert_eq!(
        f.spv_faults[0],
        SpvFault {
            name: "A.RO".into(),
            code: 9008,
            string: "non-writable".into()
        }
    );

    let add = soap(
        "acs-4",
        "<cwmp:AddObjectResponse><InstanceNumber>3</InstanceNumber><Status>0</Status></cwmp:AddObjectResponse>",
    );
    assert_eq!(
        parse_envelope(&add).unwrap().message,
        CpeMessage::Response(Response::AddObject {
            instance: 3,
            status: 0
        })
    );
    let bad = soap(
        "acs-5",
        "<cwmp:SetParameterValuesResponse><Status>abc</Status></cwmp:SetParameterValuesResponse>",
    );
    assert_eq!(
        parse_envelope(&bad).unwrap_err(),
        ParseError::InvalidField("Status")
    );
}

// ---------- serializer ----------

#[test]
fn serialized_requests_round_trip_through_parser_shape() {
    let req = AcsRequest::SetParameterValues {
        params: vec![ParamValue {
            name: "X.SSID".into(),
            value: "a<b>&\"'".into(),
            xsd_type: "string".into(),
        }],
        parameter_key: "k1".into(),
    };
    let xml = write::request(CwmpVersion(2), "acs-9", &req);
    assert!(xml.contains("urn:dslforum-org:cwmp-1-2"));
    assert!(xml.contains("<Value xsi:type=\"xsd:string\">a&lt;b&gt;&amp;&quot;&apos;</Value>"));
    // Dokumen yang kita tulis harus bisa dibaca parser XML kita sendiri.
    let node = salfanet_acs::cwmp::xml::parse(&xml).unwrap();
    let v = node
        .child("Body")
        .unwrap()
        .child("SetParameterValues")
        .unwrap()
        .child("ParameterList")
        .unwrap()
        .child("ParameterValueStruct")
        .unwrap()
        .child("Value")
        .unwrap();
    assert_eq!(v.text, "a<b>&\"'");
}

#[test]
fn validate_rejects_bad_requests() {
    let spv = |t: &str, n: &str| AcsRequest::SetParameterValues {
        params: vec![ParamValue {
            name: n.into(),
            value: "1".into(),
            xsd_type: t.into(),
        }],
        parameter_key: String::new(),
    };
    assert!(write::validate(&spv("string", "A.B")).is_ok());
    assert!(write::validate(&spv("float", "A.B")).is_err());
    assert!(write::validate(&spv("string", "A.")).is_err());
    assert!(write::validate(&spv("string", "A B")).is_err());
    assert!(
        write::validate(&AcsRequest::AddObject {
            object: "A.B".into(),
            parameter_key: String::new()
        })
        .is_err()
    );
    assert!(write::validate(&AcsRequest::GetParameterValues { names: vec![] }).is_err());
    let dl = |u: &str| {
        AcsRequest::Download(Download {
            command_key: "c".into(),
            file_type: "1 Firmware Upgrade Image".into(),
            url: u.into(),
            username: String::new(),
            password: String::new(),
            file_size: 0,
            target_file_name: String::new(),
            delay_seconds: 0,
        })
    };
    assert!(write::validate(&dl("file:///etc/passwd")).is_err());
    assert!(write::validate(&dl("https://fw.example/x.bin")).is_ok());
    assert!(
        write::validate(&AcsRequest::Reboot {
            command_key: "x".repeat(33)
        })
        .is_err()
    );
}

// ---------- antrean uji ----------

#[derive(Default)]
struct TestQueue {
    pending: Mutex<Vec<(u64, AcsRequest)>>,
    done: Mutex<Vec<(u64, Outcome)>>,
}

impl TestQueue {
    fn with(reqs: Vec<AcsRequest>) -> Arc<Self> {
        let q = TestQueue::default();
        *q.pending.lock().unwrap() = reqs
            .into_iter()
            .enumerate()
            .map(|(i, r)| (i as u64 + 1, r))
            .rev()
            .collect();
        Arc::new(q)
    }
    fn done(&self) -> Vec<(u64, Outcome)> {
        self.done.lock().unwrap().clone()
    }
}

impl WorkSource for TestQueue {
    fn next<'a>(&'a self, _: &'a str) -> BoxFut<'a, Option<(u64, AcsRequest)>> {
        Box::pin(async move { self.pending.lock().unwrap().pop() })
    }
    fn complete<'a>(&'a self, _: &'a str, task: u64, outcome: Outcome) -> BoxFut<'a, ()> {
        Box::pin(async move { self.done.lock().unwrap().push((task, outcome)) })
    }
}

fn state(
    work: Arc<dyn WorkSource>,
    creds: Option<(&str, &str)>,
    max_sessions: usize,
) -> Arc<CwmpState> {
    state_limited(
        work,
        creds,
        max_sessions,
        salfanet_acs::cwmp::limit::LimitConfig::off(),
    )
}

fn state_limited(
    work: Arc<dyn WorkSource>,
    creds: Option<(&str, &str)>,
    max_sessions: usize,
    limits: salfanet_acs::cwmp::limit::LimitConfig,
) -> Arc<CwmpState> {
    CwmpState::new(
        CwmpConfig {
            bind: "127.0.0.1:0".parse().unwrap(),
            credentials: creds.map(|(u, p)| (u.into(), p.into())),
            session_timeout: Duration::from_millis(50),
            max_sessions,
            max_rpcs_per_session: 16,
            max_body_bytes: 64 * 1024,
            max_concurrent: 64,
            request_timeout: Duration::from_secs(5),
            limits,
            enrolment: Default::default(),
        },
        work,
        Arc::new(LogSink),
    )
}

struct Resp {
    status: StatusCode,
    cookie: Option<String>,
    body: String,
}

async fn post(
    st: &Arc<CwmpState>,
    peer: &str,
    cookie: Option<&str>,
    auth: Option<&str>,
    body: &str,
) -> Resp {
    let mut req = Request::post("/").header(header::CONTENT_TYPE, "text/xml");
    if let Some(c) = cookie {
        req = req.header(header::COOKIE, format!("{}={c}", server::COOKIE));
    }
    if let Some(a) = auth {
        req = req.header(header::AUTHORIZATION, a);
    }
    let mut req = req.body(Body::from(body.to_string())).unwrap();
    let addr: SocketAddr = peer.parse().unwrap();
    req.extensions_mut().insert(ConnectInfo(addr));
    let r = server::router(st.clone()).oneshot(req).await.unwrap();
    let status = r.status();
    let cookie = r
        .headers()
        .get(header::SET_COOKIE)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.split(';').next())
        .and_then(|kv| kv.split_once('='))
        .map(|(_, v)| v.to_string());
    let body =
        String::from_utf8_lossy(&r.into_body().collect().await.unwrap().to_bytes()).into_owned();
    Resp {
        status,
        cookie,
        body,
    }
}

fn request_id(xml: &str) -> String {
    let env = salfanet_acs::cwmp::xml::parse(xml).unwrap();
    env.child("Header")
        .unwrap()
        .child("ID")
        .unwrap()
        .text
        .clone()
}

// ---------- alur HTTP ----------

#[tokio::test]
async fn inform_without_work_ends_with_204() {
    let st = state(TestQueue::with(vec![]), None, 10);
    let r = post(
        &st,
        "10.0.0.2:5000",
        None,
        None,
        &inform_xml("SOAP-ENV", 1, "S1", true, &["2 PERIODIC"]),
    )
    .await;
    assert_eq!(r.status, StatusCode::OK);
    assert!(
        r.body.contains("InformResponse")
            && r.body.contains("cwmp-1-1")
            && r.body.contains(">inf-1<")
    );
    let cookie = r.cookie.expect("cookie sesi");
    assert_eq!(st.store.len(), 1);
    let r = post(&st, "10.0.0.2:5000", Some(&cookie), None, "").await;
    assert_eq!(r.status, StatusCode::NO_CONTENT);
    assert_eq!(st.store.len(), 0);
}

#[tokio::test]
async fn full_rpc_exchange_correlates_ids() {
    let q = TestQueue::with(vec![
        AcsRequest::GetParameterValues {
            names: vec!["InternetGatewayDevice.DeviceInfo.".into()],
        },
        AcsRequest::SetParameterValues {
            params: vec![ParamValue {
                name: "X.Y".into(),
                value: "1".into(),
                xsd_type: "boolean".into(),
            }],
            parameter_key: "k".into(),
        },
        AcsRequest::Reboot {
            command_key: "rb1".into(),
        },
    ]);
    let st = state(q.clone(), None, 10);
    let c = post(
        &st,
        "10.0.0.3:1",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S2", true, &["6 CONNECTION REQUEST"]),
    )
    .await
    .cookie
    .unwrap();

    // CPE boleh mengirim permintaannya sendiri sebelum POST kosong.
    let r = post(
        &st,
        "10.0.0.3:1",
        Some(&c),
        None,
        &soap("cpe-1", "<cwmp:GetRPCMethods/>"),
    )
    .await;
    assert!(
        r.body.contains("GetRPCMethodsResponse")
            && r.body.contains("<string>Inform</string>")
            && r.body.contains(">cpe-1<")
    );

    let r = post(&st, "10.0.0.3:1", Some(&c), None, "").await;
    assert!(r.body.contains("<cwmp:GetParameterValues>"));
    let id1 = request_id(&r.body);

    let r = post(&st, "10.0.0.3:1", Some(&c), None, &soap(&id1, "<cwmp:GetParameterValuesResponse><ParameterList><ParameterValueStruct><Name>a</Name><Value>b</Value></ParameterValueStruct></ParameterList></cwmp:GetParameterValuesResponse>")).await;
    assert!(r.body.contains("<cwmp:SetParameterValues>"));
    let id2 = request_id(&r.body);
    assert_ne!(id1, id2);

    // Fault dari CPE untuk SPV.
    let r = post(&st, "10.0.0.3:1", Some(&c), None, &soap(&id2, "<soapenv:Fault><faultcode>Client</faultcode><faultstring>CWMP fault</faultstring><detail><cwmp:Fault><FaultCode>9008</FaultCode><FaultString>non-writable</FaultString></cwmp:Fault></detail></soapenv:Fault>")).await;
    assert!(r.body.contains("<cwmp:Reboot>"));
    let id3 = request_id(&r.body);

    // Jawaban ID salah → ProtocolError, bukan sukses.
    let r = post(
        &st,
        "10.0.0.3:1",
        Some(&c),
        None,
        &soap("salah", "<cwmp:RebootResponse/>"),
    )
    .await;
    assert_eq!(r.status, StatusCode::NO_CONTENT);
    let _ = id3;

    let done = q.done();
    assert_eq!(done.len(), 3);
    assert!(
        matches!(&done[0], (1, Outcome::Response(Response::GetParameterValues { params: p })) if p.len() == 1)
    );
    assert!(matches!(&done[1], (2, Outcome::Fault(f)) if f.code == 9008));
    assert!(matches!(&done[2], (3, Outcome::ProtocolError(_))));
    assert_eq!(st.store.len(), 0);
}

#[tokio::test]
async fn wrong_response_type_is_protocol_error() {
    let q = TestQueue::with(vec![AcsRequest::GetParameterValues {
        names: vec!["A.".into()],
    }]);
    let st = state(q.clone(), None, 10);
    let c = post(
        &st,
        "10.0.0.4:1",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S3", true, &["2 PERIODIC"]),
    )
    .await
    .cookie
    .unwrap();
    let r = post(&st, "10.0.0.4:1", Some(&c), None, "").await;
    let id = request_id(&r.body);
    post(
        &st,
        "10.0.0.4:1",
        Some(&c),
        None,
        &soap(&id, "<cwmp:RebootResponse/>"),
    )
    .await;
    assert!(
        matches!(&q.done()[0], (1, Outcome::ProtocolError(m)) if m.contains("GetParameterValues"))
    );
}

#[tokio::test]
async fn empty_post_while_awaiting_is_unknown_outcome() {
    let q = TestQueue::with(vec![
        AcsRequest::FactoryReset,
        AcsRequest::Reboot {
            command_key: String::new(),
        },
    ]);
    let st = state(q.clone(), None, 10);
    let c = post(
        &st,
        "10.0.0.5:1",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S4", true, &["2 PERIODIC"]),
    )
    .await
    .cookie
    .unwrap();
    post(&st, "10.0.0.5:1", Some(&c), None, "").await;
    let r = post(&st, "10.0.0.5:1", Some(&c), None, "").await;
    assert_eq!(r.status, StatusCode::NO_CONTENT);
    assert!(matches!(&q.done()[0], (1, Outcome::Unknown(_))));
    // Tugas kedua tidak tersentuh (tetap di antrean untuk sesi berikutnya).
    assert_eq!(q.pending.lock().unwrap().len(), 1);
}

#[tokio::test]
async fn invalid_request_from_queue_is_skipped_not_sent() {
    let q = TestQueue::with(vec![
        AcsRequest::AddObject {
            object: "tanpa-titik".into(),
            parameter_key: String::new(),
        },
        AcsRequest::GetRpcMethods,
    ]);
    let st = state(q.clone(), None, 10);
    let c = post(
        &st,
        "10.0.0.6:1",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S5", true, &["2 PERIODIC"]),
    )
    .await
    .cookie
    .unwrap();
    let r = post(&st, "10.0.0.6:1", Some(&c), None, "").await;
    assert!(r.body.contains("<cwmp:GetRPCMethods/>"));
    assert!(matches!(&q.done()[0], (1, Outcome::ProtocolError(m)) if m.contains("tidak valid")));
}

#[tokio::test]
async fn unknown_cpe_request_gets_fault_8000() {
    let st = state(TestQueue::with(vec![]), None, 10);
    let c = post(
        &st,
        "10.0.0.7:1",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S6", true, &["2 PERIODIC"]),
    )
    .await
    .cookie
    .unwrap();
    let r = post(
        &st,
        "10.0.0.7:1",
        Some(&c),
        None,
        &soap(
            "cpe-9",
            "<cwmp:RequestDownload><FileType>x</FileType></cwmp:RequestDownload>",
        ),
    )
    .await;
    assert_eq!(r.status, StatusCode::OK);
    assert!(r.body.contains("<FaultCode>8000</FaultCode>"));
}

#[tokio::test]
async fn transfer_complete_is_acknowledged() {
    let st = state(TestQueue::with(vec![]), None, 10);
    let c = post(
        &st,
        "10.0.0.8:1",
        None,
        None,
        &inform_xml(
            "SOAP-ENV",
            0,
            "S7",
            true,
            &["7 TRANSFER COMPLETE", "M Download"],
        ),
    )
    .await
    .cookie
    .unwrap();
    let r = post(&st, "10.0.0.8:1", Some(&c), None, &soap("cpe-2", "<cwmp:TransferComplete><CommandKey>fw1</CommandKey><FaultStruct><FaultCode>0</FaultCode><FaultString></FaultString></FaultStruct><StartTime>2026-12-11T00:00:00Z</StartTime><CompleteTime>2026-12-11T00:01:00Z</CompleteTime></cwmp:TransferComplete>")).await;
    assert!(r.body.contains("<cwmp:TransferCompleteResponse/>"));
}

#[tokio::test]
async fn cookieless_cpe_falls_back_to_unique_peer_ip() {
    let q = TestQueue::with(vec![AcsRequest::GetRpcMethods]);
    let st = state(q, None, 10);
    post(
        &st,
        "10.0.1.1:1",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S8", true, &["2 PERIODIC"]),
    )
    .await;
    let r = post(&st, "10.0.1.1:2", None, None, "").await;
    assert!(r.body.contains("<cwmp:GetRPCMethods/>"), "{}", r.body);

    // Dua CPE di balik IP (NAT) yang sama tanpa cookie: tidak boleh ditebak.
    let st = state(TestQueue::with(vec![AcsRequest::GetRpcMethods]), None, 10);
    post(
        &st,
        "10.0.2.1:1",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S9", true, &["2 PERIODIC"]),
    )
    .await;
    post(
        &st,
        "10.0.2.1:2",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S10", true, &["2 PERIODIC"]),
    )
    .await;
    let r = post(
        &st,
        "10.0.2.1:3",
        None,
        None,
        &soap("x", "<cwmp:RebootResponse/>"),
    )
    .await;
    assert_eq!(r.status, StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn new_inform_from_same_device_replaces_session() {
    let q = TestQueue::with(vec![AcsRequest::FactoryReset]);
    let st = state(q.clone(), None, 10);
    let c1 = post(
        &st,
        "10.0.0.9:1",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S11", true, &["2 PERIODIC"]),
    )
    .await
    .cookie
    .unwrap();
    post(&st, "10.0.0.9:1", Some(&c1), None, "").await; // FactoryReset terkirim, menunggu
    let c2 = post(
        &st,
        "10.0.0.9:9",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S11", true, &["1 BOOT"]),
    )
    .await
    .cookie
    .unwrap();
    assert_ne!(c1, c2);
    assert_eq!(st.store.len(), 1);
    assert!(matches!(&q.done()[0], (1, Outcome::Unknown(m)) if m.contains("FactoryReset")));
}

#[tokio::test]
async fn idle_session_expires_with_unknown_outcome() {
    let q = TestQueue::with(vec![AcsRequest::Reboot {
        command_key: String::new(),
    }]);
    let st = state(q.clone(), None, 10);
    let c = post(
        &st,
        "10.0.0.10:1",
        None,
        None,
        &inform_xml("SOAP-ENV", 0, "S12", true, &["2 PERIODIC"]),
    )
    .await
    .cookie
    .unwrap();
    post(&st, "10.0.0.10:1", Some(&c), None, "").await;
    tokio::time::sleep(Duration::from_millis(80)).await;
    st.sweep().await;
    assert_eq!(st.store.len(), 0);
    assert!(matches!(&q.done()[0], (1, Outcome::Unknown(m)) if m.contains("timeout")));
    assert!(
        st.metrics
            .render(0)
            .contains("acs_cwmp_sessions_expired_total 1")
    );
}

#[tokio::test]
async fn session_limit_returns_503() {
    let st = state(TestQueue::with(vec![]), None, 1);
    assert_eq!(
        post(
            &st,
            "10.0.3.1:1",
            None,
            None,
            &inform_xml("SOAP-ENV", 0, "A", true, &["2 PERIODIC"])
        )
        .await
        .status,
        StatusCode::OK
    );
    assert_eq!(
        post(
            &st,
            "10.0.3.2:1",
            None,
            None,
            &inform_xml("SOAP-ENV", 0, "B", true, &["2 PERIODIC"])
        )
        .await
        .status,
        StatusCode::SERVICE_UNAVAILABLE
    );
}

#[tokio::test]
async fn basic_auth_enforced_when_configured() {
    let st = state(TestQueue::with(vec![]), Some(("acs", "pw-123")), 10);
    let x = inform_xml("SOAP-ENV", 0, "S13", true, &["2 PERIODIC"]);
    let r = post(&st, "10.0.4.1:1", None, None, &x).await;
    assert_eq!(r.status, StatusCode::UNAUTHORIZED);
    let wrong = format!("Basic {}", base64_encode("acs:salah"));
    assert_eq!(
        post(&st, "10.0.4.1:1", None, Some(&wrong), &x).await.status,
        StatusCode::UNAUTHORIZED
    );
    let ok = format!("Basic {}", base64_encode("acs:pw-123"));
    assert_eq!(
        post(&st, "10.0.4.1:1", None, Some(&ok), &x).await.status,
        StatusCode::OK
    );
}

#[tokio::test]
async fn malformed_and_orphan_messages() {
    let st = state(TestQueue::with(vec![]), None, 10);
    assert_eq!(
        post(&st, "10.0.5.1:1", None, None, "<bukan xml")
            .await
            .status,
        StatusCode::BAD_REQUEST
    );
    assert_eq!(
        post(&st, "10.0.5.1:1", None, None, "").await.status,
        StatusCode::NO_CONTENT
    );
    assert_eq!(
        post(
            &st,
            "10.0.5.1:1",
            None,
            None,
            &soap("1", "<cwmp:RebootResponse/>")
        )
        .await
        .status,
        StatusCode::BAD_REQUEST
    );
    let m = st.metrics.render(0);
    assert!(
        m.contains("acs_cwmp_parse_errors_total 1")
            && m.contains("acs_cwmp_orphan_requests_total 2"),
        "{m}"
    );
}

fn base64_encode(s: &str) -> String {
    use base64::Engine;
    base64::engine::general_purpose::STANDARD.encode(s)
}

// ---------- Phase 13: pembatasan per IP ----------

#[tokio::test]
async fn informs_rate_limited_per_ip() {
    use salfanet_acs::cwmp::limit::LimitConfig;
    let st = state_limited(
        TestQueue::with(vec![]),
        None,
        100,
        LimitConfig {
            informs_per_min: 2,
            ..LimitConfig::off()
        },
    );
    let x = inform_xml("SOAP-ENV", 0, "R1", true, &["2 PERIODIC"]);
    for _ in 0..2 {
        assert_eq!(
            post(&st, "10.0.8.1:1", None, None, &x).await.status,
            StatusCode::OK
        );
    }
    let r = post(&st, "10.0.8.1:1", None, None, &x).await;
    assert_eq!(r.status, StatusCode::TOO_MANY_REQUESTS);
    // IP lain tetap dilayani.
    assert_eq!(
        post(&st, "10.0.8.2:1", None, None, &x).await.status,
        StatusCode::OK
    );
    assert_eq!(
        st.metrics
            .rate_limited
            .load(std::sync::atomic::Ordering::Relaxed),
        1
    );
}

#[tokio::test]
async fn repeated_wrong_credentials_block_ip_even_with_right_password() {
    use salfanet_acs::cwmp::limit::LimitConfig;
    let st = state_limited(
        TestQueue::with(vec![]),
        Some(("acs", "pw-123")),
        100,
        LimitConfig {
            auth_fail_max: 3,
            ..LimitConfig::off()
        },
    );
    let x = inform_xml("SOAP-ENV", 0, "B1", true, &["2 PERIODIC"]);
    // Tanpa header Authorization (tantangan awal CPE) tidak dihitung.
    for _ in 0..5 {
        assert_eq!(
            post(&st, "10.0.9.1:1", None, None, &x).await.status,
            StatusCode::UNAUTHORIZED
        );
    }
    let wrong = format!("Basic {}", base64_encode("acs:salah"));
    for _ in 0..3 {
        assert_eq!(
            post(&st, "10.0.9.1:1", None, Some(&wrong), &x).await.status,
            StatusCode::UNAUTHORIZED
        );
    }
    let ok = format!("Basic {}", base64_encode("acs:pw-123"));
    let r = post(&st, "10.0.9.1:1", None, Some(&ok), &x).await;
    assert_eq!(r.status, StatusCode::TOO_MANY_REQUESTS, "IP diblokir");
    assert_eq!(
        post(&st, "10.0.9.2:1", None, Some(&ok), &x).await.status,
        StatusCode::OK
    );
}
