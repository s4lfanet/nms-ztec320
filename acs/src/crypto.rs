//! Enkripsi nilai rahasia yang kompatibel dengan `encrypt_field()` NMS
//! (`backend/models.py`): Fernet dengan kunci `urlsafe_b64(sha256(secret))`,
//! `secret` = `CREDENTIAL_ENCRYPTION_KEY`, atau `SECRET_KEY` bila kosong.
//!
//! Berbeda dengan NMS, tidak ada kunci cadangan bawaan: tanpa kunci, tugas
//! yang membawa rahasia ditolak (tidak pernah disimpan sebagai teks biasa).

use base64::Engine;
use sha2::{Digest, Sha256};

#[derive(Clone)]
pub struct FieldCipher {
    fernet: fernet::Fernet,
}

impl std::fmt::Debug for FieldCipher {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("FieldCipher(***)")
    }
}

impl FieldCipher {
    pub fn from_secret(secret: &str) -> Self {
        let digest = Sha256::digest(secret.as_bytes());
        let key = base64::engine::general_purpose::URL_SAFE.encode(digest);
        Self {
            fernet: fernet::Fernet::new(&key).expect("kunci Fernet 32 byte selalu valid"),
        }
    }

    /// Kunci dari env, mengikuti urutan NMS. `None` bila keduanya kosong.
    pub fn from_lookup(get: impl Fn(&str) -> Option<String>) -> Option<Self> {
        let pick = |k: &str| {
            get(k)
                .map(|v| v.trim().to_string())
                .filter(|v| !v.is_empty())
        };
        pick("CREDENTIAL_ENCRYPTION_KEY")
            .or_else(|| pick("SECRET_KEY"))
            .map(|s| Self::from_secret(&s))
    }

    pub fn encrypt(&self, plain: &str) -> String {
        self.fernet.encrypt(plain.as_bytes())
    }

    pub fn decrypt(&self, token: &str) -> Option<String> {
        let bytes = self.fernet.decrypt(token).ok()?;
        String::from_utf8(bytes).ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Dibuat dengan `encrypt_field('payload-dari-python')` di NMS,
    /// `CREDENTIAL_ENCRYPTION_KEY=kunci-uji-acs-123`.
    const PY_TOKEN: &str = "gAAAAABrG0HxNJCKrrAT1Tauu_oHmtajg6XCDpDIekXquGHhvg1yDTOHBy5iRfXCrJycrvW5ssQ51kOnFf9Pzo9DsU0qxfcoIt_DX7OiciJOmqmw1_BQuzw=";

    #[test]
    fn decrypts_token_made_by_nms_python() {
        let c = FieldCipher::from_secret("kunci-uji-acs-123");
        assert_eq!(c.decrypt(PY_TOKEN).as_deref(), Some("payload-dari-python"));
        assert_eq!(
            FieldCipher::from_secret("kunci-lain").decrypt(PY_TOKEN),
            None
        );
    }

    #[test]
    fn round_trip_and_key_precedence() {
        let c = FieldCipher::from_lookup(|k| match k {
            "CREDENTIAL_ENCRYPTION_KEY" => Some("a".into()),
            "SECRET_KEY" => Some("b".into()),
            _ => None,
        })
        .unwrap();
        let t = c.encrypt("halo");
        assert_eq!(
            FieldCipher::from_secret("a").decrypt(&t).as_deref(),
            Some("halo")
        );
        assert!(FieldCipher::from_secret("b").decrypt(&t).is_none());
        assert!(FieldCipher::from_lookup(|_| Some("  ".into())).is_none());
        assert_eq!(format!("{c:?}"), "FieldCipher(***)");
    }
}
