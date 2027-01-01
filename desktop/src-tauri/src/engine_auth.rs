use hmac::{Hmac, Mac};
use rand::rngs::OsRng;
use rand::RngCore;
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::pki_types::{CertificateDer, ServerName, UnixTime};
use rustls::{
    CertificateError, ClientConfig, ClientConnection, DigitallySignedStruct, SignatureScheme,
    Stream,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fmt;
use std::fs;
use std::io::{BufReader, Read, Write};
use std::net::{IpAddr, Ipv4Addr, SocketAddr, TcpStream};
use std::path::Path;
use std::process::Command;
use std::sync::Arc;
use std::time::Duration;
use subtle::ConstantTimeEq;

type HmacSha256 = Hmac<Sha256>;

pub const EXPECTED_ENGINE_SERVICE: &str = "youros-engine";
pub const VERIFY_CHALLENGE_PATH: &str = "/api/engine/verify-challenge";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EngineAuthError {
    InvalidNonce(String),
    MissingSecret(String),
    InvalidSecret(String),
    MissingOwnerRecord(String),
    InvalidOwnerRecord(String),
    HmacMismatch,
    OwnerServiceMismatch { expected: String, actual: String },
    OwnerInstanceMismatch { expected: String, actual: String },
    OwnerPidMismatch { expected: u32, actual: u32 },
    OwnerPortMismatch { expected: Option<u16>, actual: u16 },
    OwnerProtocolMismatch { expected: String, actual: String },
    PortMismatch { expected: u16, actual: u16 },
    OwnerProcessNotAlive(u32),
    NetworkError(String),
    TlsConfigError(String),
    InvalidResponse(String),
}

impl fmt::Display for EngineAuthError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidNonce(msg) => write!(f, "Invalid challenge nonce: {msg}"),
            Self::MissingSecret(msg) => write!(f, "Could not read engine_auth_secret: {msg}"),
            Self::InvalidSecret(msg) => write!(f, "Invalid engine_auth_secret: {msg}"),
            Self::MissingOwnerRecord(msg) => write!(f, "Could not read engine_owner.json: {msg}"),
            Self::InvalidOwnerRecord(msg) => write!(f, "Invalid engine_owner.json: {msg}"),
            Self::HmacMismatch => write!(f, "Engine challenge HMAC did not match."),
            Self::OwnerServiceMismatch { expected, actual } => write!(
                f,
                "Engine service '{actual}' did not match expected '{expected}'."
            ),
            Self::OwnerInstanceMismatch { expected, actual } => write!(
                f,
                "Engine instance_id '{actual}' did not match engine_owner.json '{expected}'."
            ),
            Self::OwnerPidMismatch { expected, actual } => write!(
                f,
                "Engine pid {actual} did not match engine_owner.json pid {expected}."
            ),
            Self::OwnerPortMismatch { expected, actual } => write!(
                f,
                "Engine port {actual} did not match engine_owner.json port {:?}.",
                expected
            ),
            Self::OwnerProtocolMismatch { expected, actual } => write!(
                f,
                "Engine protocol '{actual}' did not match engine_owner.json protocol '{expected}'."
            ),
            Self::PortMismatch { expected, actual } => {
                write!(f, "Engine port {actual} did not match expected port {expected}.")
            }
            Self::OwnerProcessNotAlive(pid) => {
                write!(f, "Engine process pid {pid} is not running locally.")
            }
            Self::NetworkError(msg) => write!(f, "Could not reach local engine: {msg}"),
            Self::TlsConfigError(msg) => {
                write!(f, "Could not configure pinned local TLS certificate: {msg}")
            }
            Self::InvalidResponse(msg) => write!(f, "Invalid engine challenge response: {msg}"),
        }
    }
}

impl std::error::Error for EngineAuthError {}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct EngineOwnerRecord {
    #[serde(default)]
    pub service: Option<String>,
    pub instance_id: String,
    pub pid: u32,
    #[serde(default)]
    pub port: Option<u16>,
    #[serde(default)]
    pub protocol: Option<String>,
    #[serde(default)]
    pub install_method: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct ChallengeResponse {
    #[serde(default)]
    pub service: Option<String>,
    pub instance_id: String,
    pub pid: u32,
    pub port: u16,
    #[serde(default)]
    pub protocol: Option<String>,
    #[serde(default)]
    pub api_schema_version: Option<u32>,
    pub hmac_sha256: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct VerifiedEngine {
    pub instance_id: String,
    pub pid: u32,
    pub port: u16,
    pub protocol: String,
}

/// Generate a cryptographically random 32-byte nonce encoded as 64 lowercase hex characters.
pub fn generate_nonce() -> String {
    let mut bytes = [0u8; 32];
    OsRng.fill_bytes(&mut bytes);
    hex::encode(bytes)
}

pub fn read_engine_auth_secret(path: &Path) -> Result<String, EngineAuthError> {
    let raw = fs::read_to_string(path)
        .map_err(|err| EngineAuthError::MissingSecret(format!("{}: {err}", path.display())))?;
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err(EngineAuthError::InvalidSecret(
            "secret file is empty".to_string(),
        ));
    }
    Ok(trimmed.to_string())
}

pub fn read_engine_owner_record(path: &Path) -> Result<EngineOwnerRecord, EngineAuthError> {
    let raw = fs::read_to_string(path)
        .map_err(|err| EngineAuthError::MissingOwnerRecord(format!("{}: {err}", path.display())))?;
    let record: EngineOwnerRecord = serde_json::from_str(&raw)
        .map_err(|err| EngineAuthError::InvalidOwnerRecord(err.to_string()))?;
    if record.instance_id.trim().is_empty() || record.pid == 0 {
        return Err(EngineAuthError::InvalidOwnerRecord(
            "owner record must contain non-empty instance_id and non-zero pid".to_string(),
        ));
    }
    Ok(record)
}

pub fn compute_challenge_hmac(
    secret: &str,
    nonce: &str,
    instance_id: &str,
    port: u16,
) -> Result<String, EngineAuthError> {
    let trimmed_secret = secret.trim();
    if trimmed_secret.is_empty() {
        return Err(EngineAuthError::InvalidSecret(
            "secret cannot be empty".to_string(),
        ));
    }
    validate_nonce(nonce)?;
    let message = format!("{nonce}:{instance_id}:{port}");
    let mut mac = HmacSha256::new_from_slice(trimmed_secret.as_bytes())
        .map_err(|err| EngineAuthError::InvalidSecret(err.to_string()))?;
    mac.update(message.as_bytes());
    Ok(hex::encode(mac.finalize().into_bytes()))
}

pub fn verify_challenge_hmac(
    secret: &str,
    nonce: &str,
    instance_id: &str,
    port: u16,
    provided_hex: &str,
) -> Result<(), EngineAuthError> {
    let expected_hex = compute_challenge_hmac(secret, nonce, instance_id, port)?;
    let expected_bytes = hex::decode(&expected_hex).map_err(|_| EngineAuthError::HmacMismatch)?;
    let provided_bytes =
        hex::decode(provided_hex.trim()).map_err(|_| EngineAuthError::HmacMismatch)?;

    if expected_bytes.len() != provided_bytes.len() {
        return Err(EngineAuthError::HmacMismatch);
    }

    if bool::from(expected_bytes.ct_eq(&provided_bytes)) {
        Ok(())
    } else {
        Err(EngineAuthError::HmacMismatch)
    }
}

fn normalize_protocol(raw: Option<&str>) -> Option<&'static str> {
    match raw.map(|s| s.trim().to_ascii_lowercase()).as_deref() {
        Some("http") => Some("http"),
        Some("https") => Some("https"),
        _ => None,
    }
}

pub fn verify_owner_record(
    owner: &EngineOwnerRecord,
    response: &ChallengeResponse,
) -> Result<(), EngineAuthError> {
    let owner_service = owner.service.as_deref().map(str::trim).unwrap_or("");
    if owner_service != EXPECTED_ENGINE_SERVICE {
        return Err(EngineAuthError::OwnerServiceMismatch {
            expected: EXPECTED_ENGINE_SERVICE.to_string(),
            actual: owner_service.to_string(),
        });
    }
    let response_service = response.service.as_deref().map(str::trim).unwrap_or("");
    if response_service != EXPECTED_ENGINE_SERVICE {
        return Err(EngineAuthError::OwnerServiceMismatch {
            expected: EXPECTED_ENGINE_SERVICE.to_string(),
            actual: response_service.to_string(),
        });
    }
    if owner.instance_id != response.instance_id {
        return Err(EngineAuthError::OwnerInstanceMismatch {
            expected: owner.instance_id.clone(),
            actual: response.instance_id.clone(),
        });
    }
    if owner.pid != response.pid {
        return Err(EngineAuthError::OwnerPidMismatch {
            expected: owner.pid,
            actual: response.pid,
        });
    }
    if owner.port != Some(response.port) {
        return Err(EngineAuthError::OwnerPortMismatch {
            expected: owner.port,
            actual: response.port,
        });
    }
    let owner_protocol = normalize_protocol(owner.protocol.as_deref());
    let response_protocol = normalize_protocol(response.protocol.as_deref());
    match (owner_protocol, response_protocol) {
        (Some(expected), Some(actual)) if expected == actual => Ok(()),
        (expected, actual) => Err(EngineAuthError::OwnerProtocolMismatch {
            expected: expected.unwrap_or("<missing>").to_string(),
            actual: actual.unwrap_or("<missing>").to_string(),
        }),
    }
}

/// Check whether a local process ID is currently alive on this host.
pub fn is_local_pid_alive(pid: u32) -> bool {
    if pid == 0 {
        return false;
    }

    #[cfg(unix)]
    {
        match Command::new("kill").args(["-0", &pid.to_string()]).output() {
            Ok(output) => {
                if output.status.success() {
                    return true;
                }
                let stderr = String::from_utf8_lossy(&output.stderr).to_ascii_lowercase();
                stderr.contains("operation not permitted") || stderr.contains("eperm")
            }
            Err(_) => false,
        }
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;

        let filter = format!("PID eq {pid}");
        match Command::new("tasklist")
            .args(["/FI", &filter, "/FO", "CSV", "/NH"])
            .creation_flags(CREATE_NO_WINDOW)
            .output()
        {
            Ok(output) if output.status.success() => {
                let stdout = String::from_utf8_lossy(&output.stdout);
                let token = format!(",\"{pid}\",");
                stdout.contains(&token)
            }
            _ => false,
        }
    }
}

pub fn verify_engine_challenge(
    secret: &str,
    owner: &EngineOwnerRecord,
    nonce: &str,
    expected_port: u16,
    response: &ChallengeResponse,
    require_live_pid: bool,
) -> Result<VerifiedEngine, EngineAuthError> {
    if response.port != expected_port {
        return Err(EngineAuthError::PortMismatch {
            expected: expected_port,
            actual: response.port,
        });
    }

    verify_challenge_hmac(
        secret,
        nonce,
        &response.instance_id,
        response.port,
        &response.hmac_sha256,
    )?;

    verify_owner_record(owner, response)?;

    if require_live_pid && !is_local_pid_alive(response.pid) {
        return Err(EngineAuthError::OwnerProcessNotAlive(response.pid));
    }

    let protocol = match response
        .protocol
        .as_deref()
        .map(|s| s.trim().to_ascii_lowercase())
        .as_deref()
    {
        Some("https") => "https".to_string(),
        _ => "http".to_string(),
    };

    Ok(VerifiedEngine {
        instance_id: response.instance_id.clone(),
        pid: response.pid,
        port: response.port,
        protocol,
    })
}

fn build_verify_challenge_request(port: u16, nonce: &str) -> String {
    let body = serde_json::json!({ "nonce": nonce }).to_string();
    format!(
        "POST {VERIFY_CHALLENGE_PATH} HTTP/1.1\r\n\
         Host: 127.0.0.1:{port}\r\n\
         Content-Type: application/json\r\n\
         Content-Length: {}\r\n\
         Connection: close\r\n\
         \r\n\
         {body}",
        body.len()
    )
}

fn parse_verify_challenge_response(raw_response: Vec<u8>) -> Result<ChallengeResponse, EngineAuthError> {
    let response_text = String::from_utf8(raw_response)
        .map_err(|err| EngineAuthError::InvalidResponse(err.to_string()))?;

    let (head, payload) = response_text
        .split_once("\r\n\r\n")
        .ok_or_else(|| EngineAuthError::InvalidResponse("missing HTTP header separator".into()))?;

    let status_line = head.lines().next().unwrap_or_default();
    if !status_line.contains(" 200 ") {
        return Err(EngineAuthError::InvalidResponse(format!(
            "unexpected HTTP status: {status_line}"
        )));
    }

    serde_json::from_str::<ChallengeResponse>(payload.trim())
        .map_err(|err| EngineAuthError::InvalidResponse(err.to_string()))
}

/// Load the exact DER bytes of the leaf certificate from a local PEM file.
/// Rejects missing, empty, or malformed PEM files and never disables TLS verification.
pub fn load_pinned_leaf_cert_der(cert_pem_path: &Path) -> Result<Vec<u8>, EngineAuthError> {
    let file = fs::File::open(cert_pem_path).map_err(|err| {
        EngineAuthError::TlsConfigError(format!(
            "could not open certificate '{}': {err}",
            cert_pem_path.display()
        ))
    })?;
    let mut reader = BufReader::new(file);

    for parsed in rustls_pemfile::certs(&mut reader) {
        let cert = parsed.map_err(|err| {
            EngineAuthError::TlsConfigError(format!(
                "invalid PEM certificate in '{}': {err}",
                cert_pem_path.display()
            ))
        })?;
        let der = cert.as_ref();
        if der.is_empty() {
            return Err(EngineAuthError::TlsConfigError(format!(
                "certificate file '{}' contained an empty DER certificate",
                cert_pem_path.display()
            )));
        }
        return Ok(der.to_vec());
    }

    Err(EngineAuthError::TlsConfigError(format!(
        "certificate file '{}' contained no valid PEM certificates",
        cert_pem_path.display()
    )))
}

/// Custom rustls verifier that pins strictly to the exact leaf certificate DER bytes
/// for loopback IP `127.0.0.1` while still cryptographically verifying TLS 1.2 and 1.3
/// handshake signatures using rustls's ring crypto provider.
#[derive(Debug)]
pub struct PinnedLeafCertVerifier {
    expected_der: Vec<u8>,
}

impl PinnedLeafCertVerifier {
    pub fn new(expected_der: Vec<u8>) -> Result<Self, EngineAuthError> {
        if expected_der.is_empty() {
            return Err(EngineAuthError::TlsConfigError(
                "pinned leaf certificate DER bytes cannot be empty".to_string(),
            ));
        }
        Ok(Self { expected_der })
    }
}

impl ServerCertVerifier for PinnedLeafCertVerifier {
    fn verify_server_cert(
        &self,
        end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        server_name: &ServerName<'_>,
        _ocsp_response: &[u8],
        _now: UnixTime,
    ) -> Result<ServerCertVerified, rustls::Error> {
        let is_loopback_ip = match server_name {
            ServerName::IpAddress(ip) => IpAddr::from(*ip) == IpAddr::V4(Ipv4Addr::LOCALHOST),
            _ => false,
        };
        if !is_loopback_ip {
            return Err(rustls::Error::InvalidCertificate(
                CertificateError::NotValidForName,
            ));
        }

        let actual = end_entity.as_ref();
        let exact_match = actual.len() == self.expected_der.len()
            && bool::from(actual.ct_eq(self.expected_der.as_slice()));
        if !exact_match {
            return Err(rustls::Error::InvalidCertificate(
                CertificateError::UnknownIssuer,
            ));
        }

        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        #[allow(deprecated)]
        let algs = rustls::crypto::ring::default_provider().signature_verification_algorithms;
        rustls::crypto::verify_tls12_signature(message, cert, dss, &algs)
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        #[allow(deprecated)]
        let algs = rustls::crypto::ring::default_provider().signature_verification_algorithms;
        rustls::crypto::verify_tls13_signature(message, cert, dss, &algs)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        #[allow(deprecated)]
        let algs = rustls::crypto::ring::default_provider().signature_verification_algorithms;
        algs.supported_schemes()
    }
}

fn build_pinned_tls_client_config(cert_pem_path: &Path) -> Result<ClientConfig, EngineAuthError> {
    let expected_der = load_pinned_leaf_cert_der(cert_pem_path)?;
    let verifier = Arc::new(PinnedLeafCertVerifier::new(expected_der)?);
    #[allow(deprecated)]
    let crypto_provider = Arc::new(rustls::crypto::ring::default_provider());
    let tls_config = ClientConfig::builder_with_provider(crypto_provider)
        .with_safe_default_protocol_versions()
        .map_err(|err| EngineAuthError::TlsConfigError(err.to_string()))?
        .dangerous()
        .with_custom_certificate_verifier(verifier)
        .with_no_client_auth();
    Ok(tls_config)
}

fn read_der_tlv(input: &[u8]) -> Result<(u8, &[u8], &[u8], &[u8]), EngineAuthError> {
    if input.len() < 2 {
        return Err(EngineAuthError::TlsConfigError(
            "truncated ASN.1 DER element".to_string(),
        ));
    }
    let tag = input[0];
    let first_len = input[1];
    let (content_len, header_len) = if first_len & 0x80 == 0 {
        (first_len as usize, 2usize)
    } else {
        let count = (first_len & 0x7f) as usize;
        if count == 0 || count > 4 || input.len() < 2 + count {
            return Err(EngineAuthError::TlsConfigError(
                "invalid ASN.1 DER length encoding".to_string(),
            ));
        }
        let mut len = 0usize;
        for &b in &input[2..2 + count] {
            len = (len << 8) | (b as usize);
        }
        (len, 2 + count)
    };
    let end = header_len
        .checked_add(content_len)
        .ok_or_else(|| EngineAuthError::TlsConfigError("ASN.1 DER length overflow".to_string()))?;
    if end > input.len() {
        return Err(EngineAuthError::TlsConfigError(
            "ASN.1 DER element exceeds buffer".to_string(),
        ));
    }
    Ok((tag, &input[..end], &input[header_len..end], &input[end..]))
}

fn base64_encode(bytes: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(((bytes.len() + 2) / 3) * 4);
    for chunk in bytes.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = if chunk.len() > 1 { chunk[1] as u32 } else { 0 };
        let b2 = if chunk.len() > 2 { chunk[2] as u32 } else { 0 };
        let triple = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((triple >> 18) & 0x3f) as usize] as char);
        out.push(TABLE[((triple >> 12) & 0x3f) as usize] as char);
        if chunk.len() > 1 {
            out.push(TABLE[((triple >> 6) & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
        if chunk.len() > 2 {
            out.push(TABLE[(triple & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
    }
    out
}

/// Extract the X.509 SubjectPublicKeyInfo (SPKI) bytes from a DER certificate
/// and return its base64-encoded SHA-256 digest (used for WebView2 SPKI pinning).
pub fn extract_cert_spki_sha256_base64(cert_der: &[u8]) -> Result<String, EngineAuthError> {
    let (cert_tag, _, cert_content, _) = read_der_tlv(cert_der)?;
    if cert_tag != 0x30 {
        return Err(EngineAuthError::TlsConfigError(
            "expected X.509 Certificate SEQUENCE".to_string(),
        ));
    }
    let (tbs_tag, _, mut cursor, _) = read_der_tlv(cert_content)?;
    if tbs_tag != 0x30 {
        return Err(EngineAuthError::TlsConfigError(
            "expected X.509 TBSCertificate SEQUENCE".to_string(),
        ));
    }

    // Optional explicit version [0] (tag 0xA0).
    if let Some(&0xA0) = cursor.first() {
        let (_, _, _, rest) = read_der_tlv(cursor)?;
        cursor = rest;
    }

    // Skip serialNumber, signature, issuer, validity, subject (5 fields).
    for _ in 0..5 {
        let (_, _, _, rest) = read_der_tlv(cursor)?;
        cursor = rest;
    }

    let (spki_tag, spki_tlv, _, _) = read_der_tlv(cursor)?;
    if spki_tag != 0x30 {
        return Err(EngineAuthError::TlsConfigError(
            "expected X.509 SubjectPublicKeyInfo SEQUENCE".to_string(),
        ));
    }

    let digest = Sha256::digest(spki_tlv);
    Ok(base64_encode(&digest))
}

/// Send an HTTP/1.1 JSON request to the local loopback engine over HTTP or pinned HTTPS.
pub fn local_engine_json_request(
    port: u16,
    use_https: bool,
    cert_pem_path: Option<&Path>,
    method: &str,
    path: &str,
    json_body: Option<&serde_json::Value>,
    timeout: Duration,
) -> Result<serde_json::Value, EngineAuthError> {
    let body_str = json_body.map(|v| v.to_string()).unwrap_or_default();
    let request = if body_str.is_empty() {
        format!(
            "{method} {path} HTTP/1.1\r\n\
             Host: 127.0.0.1:{port}\r\n\
             Connection: close\r\n\
             \r\n"
        )
    } else {
        format!(
            "{method} {path} HTTP/1.1\r\n\
             Host: 127.0.0.1:{port}\r\n\
             Content-Type: application/json\r\n\
             Content-Length: {}\r\n\
             Connection: close\r\n\
             \r\n\
             {body_str}",
            body_str.len()
        )
    };

    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut tcp_stream = TcpStream::connect_timeout(&addr, timeout)
        .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;
    let _ = tcp_stream.set_read_timeout(Some(timeout));
    let _ = tcp_stream.set_write_timeout(Some(timeout));

    let mut raw_response = Vec::new();
    if use_https {
        let cert_path = cert_pem_path.ok_or_else(|| {
            EngineAuthError::TlsConfigError(
                "HTTPS local request requires a pinned certificate path".to_string(),
            )
        })?;
        let tls_config = build_pinned_tls_client_config(cert_path)?;
        let server_name = ServerName::try_from("127.0.0.1")
            .map_err(|err| EngineAuthError::TlsConfigError(err.to_string()))?;
        let mut conn = ClientConnection::new(Arc::new(tls_config), server_name)
            .map_err(|err| EngineAuthError::TlsConfigError(err.to_string()))?;
        let mut tls_stream = Stream::new(&mut conn, &mut tcp_stream);
        tls_stream
            .write_all(request.as_bytes())
            .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;
        tls_stream
            .flush()
            .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;
        match tls_stream.read_to_end(&mut raw_response) {
            Ok(_) => {}
            Err(err)
                if err.kind() == std::io::ErrorKind::UnexpectedEof && !raw_response.is_empty() => {}
            Err(err) => return Err(EngineAuthError::NetworkError(err.to_string())),
        }
    } else {
        tcp_stream
            .write_all(request.as_bytes())
            .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;
        tcp_stream
            .read_to_end(&mut raw_response)
            .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;
    }

    let response_text = String::from_utf8(raw_response)
        .map_err(|err| EngineAuthError::InvalidResponse(err.to_string()))?;
    let (head, payload) = response_text
        .split_once("\r\n\r\n")
        .ok_or_else(|| EngineAuthError::InvalidResponse("missing HTTP header separator".into()))?;
    let status_line = head.lines().next().unwrap_or_default();
    if !status_line.contains(" 200 ") && !status_line.contains(" 201 ") {
        return Err(EngineAuthError::InvalidResponse(format!(
            "unexpected HTTP status: {status_line}"
        )));
    }
    serde_json::from_str::<serde_json::Value>(payload.trim())
        .map_err(|err| EngineAuthError::InvalidResponse(err.to_string()))
}

/// Send POST /api/engine/verify-challenge over loopback HTTP/1.1 with no external dependencies.
pub fn probe_http_verify_challenge(
    port: u16,
    nonce: &str,
    timeout: Duration,
) -> Result<ChallengeResponse, EngineAuthError> {
    validate_nonce(nonce)?;

    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&addr, timeout)
        .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));

    let request = build_verify_challenge_request(port, nonce);
    stream
        .write_all(request.as_bytes())
        .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;

    let mut raw_response = Vec::new();
    stream
        .read_to_end(&mut raw_response)
        .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;

    parse_verify_challenge_response(raw_response)
}

/// Send POST /api/engine/verify-challenge over loopback HTTPS using PinnedLeafCertVerifier
/// pinned strictly to `cert_pem_path` (such as `<profile.youros_home>/localhost.crt`).
pub fn probe_https_challenge_response(
    port: u16,
    cert_pem_path: &Path,
    nonce: &str,
    timeout: Duration,
) -> Result<ChallengeResponse, EngineAuthError> {
    validate_nonce(nonce)?;

    let tls_config = build_pinned_tls_client_config(cert_pem_path)?;

    let server_name = ServerName::try_from("127.0.0.1")
        .map_err(|err| EngineAuthError::TlsConfigError(err.to_string()))?;
    let mut conn = ClientConnection::new(Arc::new(tls_config), server_name)
        .map_err(|err| EngineAuthError::TlsConfigError(err.to_string()))?;

    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut tcp_stream = TcpStream::connect_timeout(&addr, timeout)
        .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;
    let _ = tcp_stream.set_read_timeout(Some(timeout));
    let _ = tcp_stream.set_write_timeout(Some(timeout));

    let request = build_verify_challenge_request(port, nonce);
    let mut tls_stream = Stream::new(&mut conn, &mut tcp_stream);
    tls_stream
        .write_all(request.as_bytes())
        .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;
    tls_stream
        .flush()
        .map_err(|err| EngineAuthError::NetworkError(err.to_string()))?;

    let mut raw_response = Vec::new();
    match tls_stream.read_to_end(&mut raw_response) {
        Ok(_) => {}
        Err(err) if err.kind() == std::io::ErrorKind::UnexpectedEof && !raw_response.is_empty() => {}
        Err(err) => return Err(EngineAuthError::NetworkError(err.to_string())),
    }

    parse_verify_challenge_response(raw_response)
}

/// Probe and verify an HTTPS local engine challenge using a strictly pinned local certificate.
pub fn probe_https_verify_challenge(
    port: u16,
    cert_pem_path: &Path,
    expected_secret: &str,
    expected_instance_id: &str,
    expected_pid: u32,
) -> Result<VerifiedEngine, EngineAuthError> {
    let nonce = generate_nonce();
    let response =
        probe_https_challenge_response(port, cert_pem_path, &nonce, Duration::from_secs(2))?;
    let owner = EngineOwnerRecord {
        service: Some(EXPECTED_ENGINE_SERVICE.to_string()),
        instance_id: expected_instance_id.to_string(),
        pid: expected_pid,
        port: Some(port),
        protocol: Some("https".to_string()),
        install_method: None,
    };
    verify_engine_challenge(expected_secret, &owner, &nonce, port, &response, true)
}

fn validate_nonce(nonce: &str) -> Result<(), EngineAuthError> {
    if nonce.len() < 16 || nonce.len() > 128 {
        return Err(EngineAuthError::InvalidNonce(
            "nonce must be between 16 and 128 ASCII characters".to_string(),
        ));
    }
    if !nonce
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return Err(EngineAuthError::InvalidNonce(
            "nonce contains non-URL-safe characters".to_string(),
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    use std::thread;

    #[test]
    fn generated_nonce_is_32_byte_hex_and_unique() {
        let a = generate_nonce();
        let b = generate_nonce();
        assert_eq!(a.len(), 64);
        assert_eq!(b.len(), 64);
        assert!(a.chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(a, b);
    }

    #[test]
    fn hmac_challenge_verifies_valid_and_rejects_tampered() {
        let secret = "super-secret-engine-key-0123456789abcdef";
        let nonce = generate_nonce();
        let instance_id = "inst-abc-123";
        let port = 18765;

        let digest = compute_challenge_hmac(secret, &nonce, instance_id, port)
            .expect("HMAC should compute");

        assert!(verify_challenge_hmac(secret, &nonce, instance_id, port, &digest).is_ok());
        assert_eq!(
            verify_challenge_hmac(secret, &nonce, "other-instance", port, &digest),
            Err(EngineAuthError::HmacMismatch)
        );
        assert_eq!(
            verify_challenge_hmac(secret, &nonce, instance_id, 8000, &digest),
            Err(EngineAuthError::HmacMismatch)
        );
        assert_eq!(
            verify_challenge_hmac("wrong-secret", &nonce, instance_id, port, &digest),
            Err(EngineAuthError::HmacMismatch)
        );
    }

    #[test]
    fn owner_record_verification_checks_instance_and_pid() {
        let current_pid = std::process::id();
        let secret = "engine-secret-for-owner-test";
        let nonce = generate_nonce();
        let digest = compute_challenge_hmac(secret, &nonce, "inst-live", 18765).unwrap();

        let owner = EngineOwnerRecord {
            service: Some("youros-engine".to_string()),
            instance_id: "inst-live".to_string(),
            pid: current_pid,
            port: Some(18765),
            protocol: Some("http".to_string()),
            install_method: None,
        };

        let response = ChallengeResponse {
            service: Some("youros-engine".to_string()),
            instance_id: "inst-live".to_string(),
            pid: current_pid,
            port: 18765,
            protocol: Some("http".to_string()),
            api_schema_version: Some(1),
            hmac_sha256: digest.clone(),
        };

        let verified = verify_engine_challenge(secret, &owner, &nonce, 18765, &response, true)
            .expect("valid challenge and live PID must pass");
        assert_eq!(verified.instance_id, "inst-live");
        assert_eq!(verified.pid, current_pid);

        let wrong_pid_owner = EngineOwnerRecord {
            pid: current_pid.saturating_add(999_999),
            ..owner.clone()
        };
        assert!(matches!(
            verify_engine_challenge(secret, &wrong_pid_owner, &nonce, 18765, &response, false),
            Err(EngineAuthError::OwnerPidMismatch { .. })
        ));

        let wrong_inst_owner = EngineOwnerRecord {
            instance_id: "different-instance".to_string(),
            ..owner.clone()
        };
        assert!(matches!(
            verify_engine_challenge(secret, &wrong_inst_owner, &nonce, 18765, &response, false),
            Err(EngineAuthError::OwnerInstanceMismatch { .. })
        ));

        let wrong_service_owner = EngineOwnerRecord {
            service: Some("other-service".to_string()),
            ..owner.clone()
        };
        assert!(matches!(
            verify_engine_challenge(secret, &wrong_service_owner, &nonce, 18765, &response, false),
            Err(EngineAuthError::OwnerServiceMismatch { .. })
        ));

        let missing_service_owner = EngineOwnerRecord {
            service: None,
            ..owner.clone()
        };
        assert!(matches!(
            verify_engine_challenge(secret, &missing_service_owner, &nonce, 18765, &response, false),
            Err(EngineAuthError::OwnerServiceMismatch { .. })
        ));

        let wrong_port_owner = EngineOwnerRecord {
            port: Some(8000),
            ..owner.clone()
        };
        assert!(matches!(
            verify_engine_challenge(secret, &wrong_port_owner, &nonce, 18765, &response, false),
            Err(EngineAuthError::OwnerPortMismatch { .. })
        ));

        let missing_port_owner = EngineOwnerRecord {
            port: None,
            ..owner.clone()
        };
        assert!(matches!(
            verify_engine_challenge(secret, &missing_port_owner, &nonce, 18765, &response, false),
            Err(EngineAuthError::OwnerPortMismatch { .. })
        ));

        let wrong_protocol_owner = EngineOwnerRecord {
            protocol: Some("https".to_string()),
            ..owner.clone()
        };
        assert!(matches!(
            verify_engine_challenge(secret, &wrong_protocol_owner, &nonce, 18765, &response, false),
            Err(EngineAuthError::OwnerProtocolMismatch { .. })
        ));

        let missing_protocol_owner = EngineOwnerRecord {
            protocol: None,
            ..owner
        };
        assert!(matches!(
            verify_engine_challenge(secret, &missing_protocol_owner, &nonce, 18765, &response, false),
            Err(EngineAuthError::OwnerProtocolMismatch { .. })
        ));
    }

    #[test]
    fn local_pid_liveness_detects_current_process_and_zero() {
        assert!(is_local_pid_alive(std::process::id()));
        assert!(!is_local_pid_alive(0));
    }

    #[test]
    fn loopback_http_probe_verifies_end_to_end() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind loopback listener");
        let port = listener.local_addr().unwrap().port();
        let secret = "loopback-test-secret";
        let nonce = generate_nonce();
        let expected_hmac = compute_challenge_hmac(secret, &nonce, "inst-http", port).unwrap();
        let current_pid = std::process::id();

        let body = serde_json::json!({
            "service": "youros-engine",
            "instance_id": "inst-http",
            "pid": current_pid,
            "port": port,
            "protocol": "http",
            "api_schema_version": 1,
            "hmac_sha256": expected_hmac
        })
        .to_string();

        let server = thread::spawn(move || {
            let (mut socket, _) = listener.accept().expect("accept client");
            let mut buf = [0u8; 2048];
            let read_len = socket.read(&mut buf).expect("read request");
            let req_text = String::from_utf8_lossy(&buf[..read_len]);
            let request_line = req_text.lines().next().unwrap_or_default().trim().to_string();

            let reply = if request_line == "POST /api/engine/verify-challenge HTTP/1.1" {
                format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                )
            } else {
                let err_body = r#"{"detail":"Method Not Allowed"}"#;
                format!(
                    "HTTP/1.1 405 Method Not Allowed\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{err_body}",
                    err_body.len()
                )
            };
            socket.write_all(reply.as_bytes()).expect("write reply");
            request_line
        });

        let response =
            probe_http_verify_challenge(port, &nonce, Duration::from_secs(2)).expect("probe ok");
        let observed_request_line = server.join().expect("server thread joined");
        assert_eq!(
            observed_request_line,
            "POST /api/engine/verify-challenge HTTP/1.1"
        );

        let owner = EngineOwnerRecord {
            service: Some("youros-engine".to_string()),
            instance_id: "inst-http".to_string(),
            pid: current_pid,
            port: Some(port),
            protocol: Some("http".to_string()),
            install_method: None,
        };

        let verified = verify_engine_challenge(secret, &owner, &nonce, port, &response, true)
            .expect("full loopback verification must succeed");
        assert_eq!(verified.port, port);
        assert_eq!(verified.instance_id, "inst-http");
    }

    #[test]
    fn shared_contract_engine_auth_vectors_match_rust_hmac() {
        #[derive(Deserialize)]
        struct ValidVector {
            name: String,
            secret: String,
            nonce: String,
            instance_id: String,
            port: u16,
            message: String,
            expected_hmac_sha256: String,
        }

        #[derive(Deserialize)]
        struct TamperedVector {
            name: String,
            secret: String,
            nonce: String,
            instance_id: String,
            port: u16,
            provided_hmac_sha256: String,
        }

        #[derive(Deserialize)]
        struct InvalidNonceVector {
            name: String,
            nonce: String,
        }

        #[derive(Deserialize)]
        struct EngineAuthContract {
            valid_vectors: Vec<ValidVector>,
            tampered_vectors: Vec<TamperedVector>,
            invalid_nonce_vectors: Vec<InvalidNonceVector>,
        }

        let raw = include_str!("../../../tests/desktop_contracts/engine_auth_vectors.json");
        let contract: EngineAuthContract =
            serde_json::from_str(raw).expect("parse shared engine_auth_vectors.json");

        assert!(
            !contract.valid_vectors.is_empty(),
            "shared contract must include valid HMAC vectors"
        );

        for v in &contract.valid_vectors {
            assert_eq!(
                v.message,
                format!("{}:{}:{}", v.nonce, v.instance_id, v.port),
                "vector {} message mismatch",
                v.name
            );
            let computed = compute_challenge_hmac(&v.secret, &v.nonce, &v.instance_id, v.port)
                .unwrap_or_else(|err| panic!("vector {} failed to compute: {err}", v.name));
            assert_eq!(
                computed, v.expected_hmac_sha256,
                "vector {} digest mismatch",
                v.name
            );
            assert!(
                verify_challenge_hmac(
                    &v.secret,
                    &v.nonce,
                    &v.instance_id,
                    v.port,
                    &v.expected_hmac_sha256
                )
                .is_ok(),
                "vector {} failed verification",
                v.name
            );
        }

        for v in &contract.tampered_vectors {
            assert_eq!(
                verify_challenge_hmac(
                    &v.secret,
                    &v.nonce,
                    &v.instance_id,
                    v.port,
                    &v.provided_hmac_sha256
                ),
                Err(EngineAuthError::HmacMismatch),
                "tampered vector {} must fail with HmacMismatch",
                v.name
            );
        }

        for v in &contract.invalid_nonce_vectors {
            assert!(
                matches!(
                    compute_challenge_hmac("valid-test-secret", &v.nonce, "inst-test", 8000),
                    Err(EngineAuthError::InvalidNonce(_))
                ),
                "invalid nonce vector {} must fail with InvalidNonce",
                v.name
            );
        }
    }

    #[test]
    fn pinned_cert_loader_rejects_missing_empty_and_invalid_pem() {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = std::env::temp_dir().join(format!(
            "youros-tls-pin-test-{}-{nanos}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).expect("create temp dir");

        let missing = dir.join("missing.crt");
        assert!(matches!(
            load_pinned_leaf_cert_der(&missing),
            Err(EngineAuthError::TlsConfigError(_))
        ));

        let empty = dir.join("empty.crt");
        fs::write(&empty, "").expect("write empty pem");
        assert!(matches!(
            load_pinned_leaf_cert_der(&empty),
            Err(EngineAuthError::TlsConfigError(_))
        ));

        let invalid = dir.join("invalid.crt");
        fs::write(
            &invalid,
            "-----BEGIN CERTIFICATE-----\nNOT_VALID_BASE64_OR_DER!!!\n-----END CERTIFICATE-----\n",
        )
        .expect("write invalid pem");
        assert!(matches!(
            load_pinned_leaf_cert_der(&invalid),
            Err(EngineAuthError::TlsConfigError(_))
        ));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn pinned_leaf_cert_verifier_accepts_exact_der_and_rejects_mismatch_and_wrong_host() {
        let expected_der = vec![0x30, 0x82, 0x01, 0x0a, 0x11, 0x22, 0x33, 0x44];
        let mismatched_der = vec![0x30, 0x82, 0x01, 0x0a, 0x11, 0x22, 0x33, 0x45];
        let verifier = PinnedLeafCertVerifier::new(expected_der.clone())
            .expect("non-empty DER should build verifier");

        let loopback = ServerName::try_from("127.0.0.1").unwrap();
        let wrong_ip = ServerName::try_from("127.0.0.2").unwrap();
        let dns_name = ServerName::try_from("localhost").unwrap();
        let now = UnixTime::now();

        let exact_cert = CertificateDer::from(expected_der);
        let wrong_cert = CertificateDer::from(mismatched_der);

        assert!(
            verifier
                .verify_server_cert(&exact_cert, &[], &loopback, &[], now)
                .is_ok(),
            "exact pinned DER on 127.0.0.1 must succeed"
        );
        assert!(
            verifier
                .verify_server_cert(&wrong_cert, &[], &loopback, &[], now)
                .is_err(),
            "mismatched DER on 127.0.0.1 must be rejected"
        );
        assert!(
            verifier
                .verify_server_cert(&exact_cert, &[], &wrong_ip, &[], now)
                .is_err(),
            "non-127.0.0.1 IP must be rejected even with matching DER"
        );
        assert!(
            verifier
                .verify_server_cert(&exact_cert, &[], &dns_name, &[], now)
                .is_err(),
            "DNS server name must be rejected in favor of 127.0.0.1 IP"
        );
        assert!(
            !verifier.supported_verify_schemes().is_empty(),
            "signature verification schemes must be populated from ring provider"
        );
    }

    #[test]
    fn extract_cert_spki_sha256_base64_hashes_spki_and_rejects_malformed() {
        // Minimal synthetic X.509 DER structure with:
        // Certificate SEQUENCE -> TBSCertificate SEQUENCE ->
        // version[0], serial, sigAlg, issuer, validity, subject, SPKI SEQUENCE.
        let spki = [0x30u8, 0x04, 0x05, 0x00, 0x03, 0x00];
        let mut tbs_body = Vec::new();
        tbs_body.extend_from_slice(&[0xA0, 0x03, 0x02, 0x01, 0x02]); // version v3
        tbs_body.extend_from_slice(&[0x02, 0x01, 0x01]); // serial
        tbs_body.extend_from_slice(&[0x30, 0x00]); // signature
        tbs_body.extend_from_slice(&[0x30, 0x00]); // issuer
        tbs_body.extend_from_slice(&[0x30, 0x00]); // validity
        tbs_body.extend_from_slice(&[0x30, 0x00]); // subject
        tbs_body.extend_from_slice(&spki); // SubjectPublicKeyInfo

        let mut tbs = vec![0x30, tbs_body.len() as u8];
        tbs.extend_from_slice(&tbs_body);

        let mut cert_body = tbs;
        cert_body.extend_from_slice(&[0x30, 0x00]); // signatureAlgorithm
        cert_body.extend_from_slice(&[0x03, 0x01, 0x00]); // signatureValue

        let mut cert_der = vec![0x30, cert_body.len() as u8];
        cert_der.extend_from_slice(&cert_body);

        let expected = base64_encode(&Sha256::digest(&spki));
        let actual = extract_cert_spki_sha256_base64(&cert_der).expect("valid synthetic cert");
        assert_eq!(actual, expected);

        assert!(extract_cert_spki_sha256_base64(&[0x01, 0x02]).is_err());
    }
}
