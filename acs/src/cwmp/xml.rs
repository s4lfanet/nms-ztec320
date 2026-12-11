//! DOM XML kecil untuk pesan SOAP CWMP, dibangun dengan batas keras.
//!
//! Keamanan: DOCTYPE ditolak (menutup XXE dan entity expansion), hanya 5 entity
//! bawaan XML + referensi karakter yang diterima, kedalaman dan jumlah elemen
//! dibatasi. Prefiks namespace di-resolve ke URI agar versi CWMP dikenali dari
//! namespace-nya, bukan dari nama prefiks (vendor memakai `cwmp`, `cwmp1`, dll.).

use std::collections::HashMap;

use quick_xml::events::{BytesStart, Event};
use quick_xml::{Reader, XmlVersion};

pub const MAX_DEPTH: usize = 32;
pub const MAX_ELEMENTS: usize = 100_000;
const XML10: XmlVersion = XmlVersion::Implicit1_0;

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum XmlError {
    #[error("DOCTYPE tidak diizinkan")]
    Doctype,
    #[error("entity '{0}' tidak diizinkan")]
    Entity(String),
    #[error("XML terlalu dalam")]
    TooDeep,
    #[error("XML terlalu banyak elemen")]
    TooManyElements,
    #[error("XML tidak valid: {0}")]
    Malformed(String),
    #[error("dokumen kosong")]
    Empty,
}

#[derive(Debug, Clone, Default)]
pub struct Node {
    /// Nama lokal (tanpa prefiks).
    pub name: String,
    /// URI namespace hasil resolve prefiks (kosong bila tanpa namespace).
    pub ns: String,
    /// Atribut berdasarkan nama lokal.
    pub attrs: Vec<(String, String)>,
    pub text: String,
    pub children: Vec<Node>,
}

impl Node {
    pub fn child(&self, name: &str) -> Option<&Node> {
        self.children.iter().find(|c| c.name == name)
    }
    pub fn children_named<'a>(&'a self, name: &'a str) -> impl Iterator<Item = &'a Node> + 'a {
        self.children.iter().filter(move |c| c.name == name)
    }
    /// Teks anak (trim); kosong bila tidak ada.
    pub fn child_text(&self, name: &str) -> String {
        self.child(name)
            .map(|c| c.text.trim().to_string())
            .unwrap_or_default()
    }
    pub fn attr(&self, local: &str) -> Option<&str> {
        self.attrs
            .iter()
            .find(|(k, _)| k == local)
            .map(|(_, v)| v.as_str())
    }
}

pub fn parse(input: &str) -> Result<Node, XmlError> {
    let mut reader = Reader::from_str(input);
    reader.config_mut().trim_text(false);
    reader.config_mut().expand_empty_elements = true;
    reader.config_mut().check_end_names = true;

    // Tumpukan node terbuka + tumpukan cakupan namespace (prefiks → URI).
    let mut stack: Vec<Node> = Vec::new();
    let mut scopes: Vec<HashMap<String, String>> = vec![HashMap::new()];
    let mut root: Option<Node> = None;
    let mut count = 0usize;

    loop {
        let ev = reader
            .read_event()
            .map_err(|e| XmlError::Malformed(e.to_string()))?;
        match ev {
            Event::DocType(_) => return Err(XmlError::Doctype),
            Event::Start(e) => {
                count += 1;
                if count > MAX_ELEMENTS {
                    return Err(XmlError::TooManyElements);
                }
                if stack.len() >= MAX_DEPTH {
                    return Err(XmlError::TooDeep);
                }
                if root.is_some() {
                    return Err(XmlError::Malformed("lebih dari satu elemen akar".into()));
                }
                let (node, scope) = open(&e, scopes.last().expect("cakupan akar"))?;
                scopes.push(scope);
                stack.push(node);
            }
            Event::End(_) => {
                let node = stack
                    .pop()
                    .ok_or_else(|| XmlError::Malformed("tag penutup tanpa pembuka".into()))?;
                scopes.pop();
                match stack.last_mut() {
                    Some(parent) => parent.children.push(node),
                    None => root = Some(node),
                }
            }
            Event::Text(t) => {
                if let Some(n) = stack.last_mut() {
                    n.text.push_str(&t.xml_content(XML10));
                }
            }
            Event::CData(t) => {
                if let Some(n) = stack.last_mut() {
                    n.text.push_str(&t.xml_content(XML10));
                }
            }
            Event::GeneralRef(r) => {
                let ch = match r
                    .resolve_char_ref()
                    .map_err(|e| XmlError::Malformed(e.to_string()))?
                {
                    Some(c) => c.to_string(),
                    None => {
                        let name = r.xml_content(XML10);
                        builtin_entity(&name)
                            .ok_or_else(|| XmlError::Entity(name.to_string()))?
                            .to_string()
                    }
                };
                if let Some(n) = stack.last_mut() {
                    n.text.push_str(&ch);
                }
            }
            Event::Eof => break,
            // Deklarasi XML, komentar, PI: diabaikan.
            _ => {}
        }
    }
    if !stack.is_empty() {
        return Err(XmlError::Malformed("elemen tidak ditutup".into()));
    }
    root.ok_or(XmlError::Empty)
}

fn builtin_entity(name: &str) -> Option<&'static str> {
    Some(match name {
        "amp" => "&",
        "lt" => "<",
        "gt" => ">",
        "quot" => "\"",
        "apos" => "'",
        _ => return None,
    })
}

fn open(
    e: &BytesStart<'_>,
    parent_scope: &HashMap<String, String>,
) -> Result<(Node, HashMap<String, String>), XmlError> {
    let mut scope = parent_scope.clone();
    let mut attrs = Vec::new();
    let mut raw_attrs = Vec::new();
    for a in e.attributes() {
        let a = a.map_err(|e| XmlError::Malformed(e.to_string()))?;
        let key = AsRef::<str>::as_ref(&a.key).to_string();
        let val = a
            .normalized_value(XML10)
            .map_err(|err| match err {
                quick_xml::Error::Escape(x) => XmlError::Entity(x.to_string()),
                other => XmlError::Malformed(other.to_string()),
            })?
            .into_owned();
        if key == "xmlns" {
            scope.insert(String::new(), val);
        } else if let Some(p) = key.strip_prefix("xmlns:") {
            scope.insert(p.to_string(), val);
        } else {
            raw_attrs.push((key, val));
        }
    }
    for (k, v) in raw_attrs {
        let local = k.rsplit(':').next().unwrap_or(&k).to_string();
        attrs.push((local, v));
    }
    let qname = AsRef::<str>::as_ref(&e.name()).to_string();
    let (prefix, local) = match qname.split_once(':') {
        Some((p, l)) => (p.to_string(), l.to_string()),
        None => (String::new(), qname.clone()),
    };
    let ns = scope.get(&prefix).cloned().unwrap_or_default();
    Ok((
        Node {
            name: local,
            ns,
            attrs,
            text: String::new(),
            children: Vec::new(),
        },
        scope,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_namespaces_and_entities() {
        let n = parse(r#"<?xml version="1.0"?><a:Root xmlns:a="urn:x"><b x:t="v" xmlns:x="urn:y">1 &amp; 2 &#65;</b></a:Root>"#).unwrap();
        assert_eq!(n.name, "Root");
        assert_eq!(n.ns, "urn:x");
        let b = n.child("b").unwrap();
        assert_eq!(b.text, "1 & 2 A");
        assert_eq!(b.attr("t"), Some("v"));
    }

    #[test]
    fn rejects_doctype_and_custom_entities() {
        let xxe = r#"<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><r>&x;</r>"#;
        assert_eq!(parse(xxe).unwrap_err(), XmlError::Doctype);
        assert!(matches!(
            parse("<r>&x;</r>").unwrap_err(),
            XmlError::Entity(_)
        ));
        assert!(matches!(
            parse(r#"<r a="&x;"/>"#).unwrap_err(),
            XmlError::Entity(_) | XmlError::Malformed(_)
        ));
    }

    #[test]
    fn limits_depth_and_mismatched_tags() {
        let deep = "<a>".repeat(MAX_DEPTH + 1) + &"</a>".repeat(MAX_DEPTH + 1);
        assert_eq!(parse(&deep).unwrap_err(), XmlError::TooDeep);
        assert!(parse("<a><b></a></b>").is_err());
        assert!(parse("<a>").is_err());
        assert_eq!(parse("").unwrap_err(), XmlError::Empty);
    }
}
