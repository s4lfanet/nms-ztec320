//! Mengurai satu pesan syslog. RouterOS bawaan mengirim "topik1,topik2 isi pesan" (tanpa kepala);
//! perangkat lain mengirim bentuk BSD "<PRI>Bln tg jj:mm:dd host isi" atau RFC 5424.

pub const MAX_MSG: usize = 4096;

/// Tingkat: 0 darurat … 3 galat, 4 peringatan, 6 info, 7 debug (sama dengan syslog).
#[derive(Debug, PartialEq)]
pub struct Entry {
    pub severity: u8,
    pub topics: String,
    pub host: String,
    pub msg: String,
}

const MONTHS: [&str; 12] = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
];

fn topic_severity(topics: &str) -> Option<u8> {
    let has = |t: &str| topics.split(',').any(|x| x == t);
    if has("critical") {
        Some(2)
    } else if has("error") {
        Some(3)
    } else if has("warning") {
        Some(4)
    } else if has("info") {
        Some(6)
    } else if has("debug") {
        Some(7)
    } else {
        None
    }
}

/// Kata pertama berbentuk daftar topik RouterOS ("system,info,account").
fn split_topics(s: &str) -> (&str, &str) {
    let (first, rest) = s.split_once(' ').unwrap_or((s, ""));
    let looks = first.contains(',')
        && first.split(',').all(|t| {
            !t.is_empty()
                && t.bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        });
    if looks && topic_severity(first).is_some() {
        (first, rest)
    } else {
        ("", s)
    }
}

fn strip_bsd_time(s: &str) -> Option<&str> {
    let head = s.get(..16)?;
    let b = head.as_bytes();
    let ok = MONTHS.contains(&head.get(..3)?)
        && b[3] == b' '
        && b[9] == b':'
        && b[12] == b':'
        && b[15] == b' ';
    ok.then(|| &s[16..])
}

pub fn parse(raw: &[u8]) -> Option<Entry> {
    let text = String::from_utf8_lossy(&raw[..raw.len().min(MAX_MSG)]);
    let clean: String = text
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();
    let mut s = clean.trim();
    if s.is_empty() {
        return None;
    }
    let mut severity = None;
    if let Some(rest) = s.strip_prefix('<')
        && let Some((pri, after)) = rest.split_once('>')
        && let Ok(n) = pri.parse::<u16>()
        && n < 192
    {
        severity = Some((n % 8) as u8);
        s = after;
    }
    let mut host = "";
    if let Some(rest) = strip_bsd_time(s) {
        (host, s) = rest.split_once(' ').unwrap_or(("", rest));
    } else if let Some(rest) = s.strip_prefix("1 ") {
        // RFC 5424: versi, waktu, host, aplikasi, pid, msgid, data terstruktur, pesan
        let parts: Vec<&str> = rest.splitn(7, ' ').collect();
        if parts.len() == 7 && parts[0].contains('T') {
            host = if parts[1] == "-" { "" } else { parts[1] };
            s = parts[6].trim_start_matches('-').trim_start();
        }
    }
    let (topics, msg) = split_topics(s);
    Some(Entry {
        severity: topic_severity(topics).or(severity).unwrap_or(6),
        topics: topics.to_string(),
        host: host.to_string(),
        msg: msg.trim().to_string(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn routeros_default_format() {
        let e =
            parse(b"system,error,critical login failure for user admin from 10.0.0.9 via winbox")
                .unwrap();
        assert_eq!(
            (e.severity, e.topics.as_str()),
            (2, "system,error,critical")
        );
        assert!(e.msg.starts_with("login failure"));
    }

    #[test]
    fn bsd_and_rfc5424() {
        let e = parse(b"<134>Dec 26 19:00:00 R-Pusat ether1 link down").unwrap();
        assert_eq!(
            (e.severity, e.host.as_str(), e.msg.as_str()),
            (6, "R-Pusat", "ether1 link down")
        );
        let e = parse(b"<131>1 2026-12-26T19:00:00Z olt1 app - - - PON fault").unwrap();
        assert_eq!(
            (e.severity, e.host.as_str(), e.msg.as_str()),
            (3, "olt1", "PON fault")
        );
    }

    #[test]
    fn plain_text_and_garbage() {
        assert_eq!(parse(b"halo, dunia").unwrap().topics, "");
        assert_eq!(parse(b"   \n"), None);
        assert_eq!(parse(&vec![b'a'; 9000]).unwrap().msg.len(), MAX_MSG);
        assert!(parse(b"\xff\xfe<999>x").is_some());
    }
}
