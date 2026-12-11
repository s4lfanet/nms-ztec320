//! Interop Fernet Rust ↔ NMS (Python `cryptography`, rumus kunci `encrypt_field`).
//! Token & kunci dibuat saat tes berjalan, tidak ada literal di repo. Dilewati bila
//! Python+cryptography tidak tersedia, kecuali `ACS_REQUIRE_PY_FERNET=1` (CI).

use std::process::Command;

use salfanet_acs::crypto::FieldCipher;

// Rumus kunci disalin dari backend/models.py::_get_fernet_key.
const PY: &str = r#"
import base64, hashlib, sys
from cryptography.fernet import Fernet
secret, mode, data = sys.argv[1], sys.argv[2], sys.argv[3]
f = Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))
print(f.encrypt(data.encode()).decode() if mode == 'enc' else f.decrypt(data.encode()).decode(), end='')
"#;

fn python(args: &[&str]) -> Option<String> {
    let out = Command::new("python3")
        .arg("-c")
        .arg(PY)
        .args(args)
        .output()
        .ok()?;
    out.status
        .success()
        .then(|| String::from_utf8_lossy(&out.stdout).into_owned())
}

#[test]
fn fernet_interop_with_nms_python() {
    let secret = ["kunci", "interop", &std::process::id().to_string()].join("-");
    let Some(py_token) = python(&[&secret, "enc", "dari-python"]) else {
        assert!(
            std::env::var("ACS_REQUIRE_PY_FERNET").is_err(),
            "python3 + cryptography wajib tersedia di CI"
        );
        eprintln!("python3/cryptography tidak tersedia — dilewati");
        return;
    };
    let c = FieldCipher::from_secret(&secret);
    // Python → Rust
    assert_eq!(c.decrypt(&py_token).as_deref(), Some("dari-python"));
    // Rust → Python
    let rs_token = c.encrypt("dari-rust");
    assert_eq!(
        python(&[&secret, "dec", &rs_token]).as_deref(),
        Some("dari-rust")
    );
    // Kunci berbeda ditolak kedua arah.
    assert!(
        FieldCipher::from_secret("lain")
            .decrypt(&py_token)
            .is_none()
    );
    assert!(python(&["lain", "dec", &rs_token]).is_none());
}
