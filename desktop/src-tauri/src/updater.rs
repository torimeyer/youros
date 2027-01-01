use ed25519_dalek::{Signature, VerifyingKey};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::cmp::Ordering;
use std::fmt;
use subtle::ConstantTimeEq;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ReleaseChannel {
    Stable,
    Prerelease,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SemVer {
    pub major: u64,
    pub minor: u64,
    pub patch: u64,
    pub prerelease: Option<String>,
}

impl SemVer {
    pub fn parse(raw: &str) -> Result<Self, UpdateIntegrityError> {
        let trimmed = raw.trim().trim_start_matches('v');
        if trimmed.is_empty() {
            return Err(UpdateIntegrityError::InvalidVersion(raw.to_string()));
        }
        let without_build = trimmed.split('+').next().unwrap_or(trimmed);
        let (core, prerelease) = match without_build.split_once('-') {
            Some((c, pre)) if !pre.trim().is_empty() => (c, Some(pre.trim().to_string())),
            Some(_) => return Err(UpdateIntegrityError::InvalidVersion(raw.to_string())),
            None => (without_build, None),
        };

        let parts: Vec<&str> = core.split('.').collect();
        if parts.len() != 3 {
            return Err(UpdateIntegrityError::InvalidVersion(raw.to_string()));
        }
        let major = parts[0]
            .parse::<u64>()
            .map_err(|_| UpdateIntegrityError::InvalidVersion(raw.to_string()))?;
        let minor = parts[1]
            .parse::<u64>()
            .map_err(|_| UpdateIntegrityError::InvalidVersion(raw.to_string()))?;
        let patch = parts[2]
            .parse::<u64>()
            .map_err(|_| UpdateIntegrityError::InvalidVersion(raw.to_string()))?;

        Ok(Self {
            major,
            minor,
            patch,
            prerelease,
        })
    }

    pub fn channel(&self) -> ReleaseChannel {
        if self.prerelease.is_some() {
            ReleaseChannel::Prerelease
        } else {
            ReleaseChannel::Stable
        }
    }
}

impl fmt::Display for SemVer {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match &self.prerelease {
            Some(pre) => write!(f, "{}.{}.{}-{pre}", self.major, self.minor, self.patch),
            None => write!(f, "{}.{}.{}", self.major, self.minor, self.patch),
        }
    }
}

impl Ord for SemVer {
    fn cmp(&self, other: &Self) -> Ordering {
        self.major
            .cmp(&other.major)
            .then_with(|| self.minor.cmp(&other.minor))
            .then_with(|| self.patch.cmp(&other.patch))
            .then_with(|| compare_prerelease(self.prerelease.as_deref(), other.prerelease.as_deref()))
    }
}

impl PartialOrd for SemVer {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

fn compare_prerelease(a: Option<&str>, b: Option<&str>) -> Ordering {
    match (a, b) {
        (None, None) => Ordering::Equal,
        (None, Some(_)) => Ordering::Greater,
        (Some(_), None) => Ordering::Less,
        (Some(pa), Some(pb)) => {
            let a_parts: Vec<&str> = pa.split('.').collect();
            let b_parts: Vec<&str> = pb.split('.').collect();
            for (x, y) in a_parts.iter().zip(b_parts.iter()) {
                let ord = match (x.parse::<u64>(), y.parse::<u64>()) {
                    (Ok(nx), Ok(ny)) => nx.cmp(&ny),
                    (Ok(_), Err(_)) => Ordering::Less,
                    (Err(_), Ok(_)) => Ordering::Greater,
                    (Err(_), Err(_)) => x.cmp(y),
                };
                if ord != Ordering::Equal {
                    return ord;
                }
            }
            a_parts.len().cmp(&b_parts.len())
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UpdateIntegrityError {
    InvalidVersion(String),
    ChannelMismatch {
        expected: ReleaseChannel,
        actual: ReleaseChannel,
    },
    DowngradeRejected {
        current: String,
        candidate: String,
    },
    MalformedChecksumLine(String),
    ArtifactMissingFromSums(String),
    ChecksumMismatch {
        expected: String,
        actual: String,
    },
    UnknownSigningKey(String),
    RevokedSigningKey(String),
    InvalidSignatureEnvelope(String),
}

impl fmt::Display for UpdateIntegrityError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidVersion(v) => write!(f, "Invalid semantic version: '{v}'."),
            Self::ChannelMismatch { expected, actual } => write!(
                f,
                "Release channel mismatch: expected {expected:?}, got {actual:?}."
            ),
            Self::DowngradeRejected { current, candidate } => write!(
                f,
                "Downgrade rejected: candidate {candidate} is older than installed {current}."
            ),
            Self::MalformedChecksumLine(line) => {
                write!(f, "Malformed SHA256SUMS-<platform>.txt line: '{line}'.")
            }
            Self::ArtifactMissingFromSums(name) => {
                write!(
                    f,
                    "Artifact '{name}' was not found in SHA256SUMS-<platform>.txt."
                )
            }
            Self::ChecksumMismatch { expected, actual } => write!(
                f,
                "Artifact SHA-256 mismatch: expected {expected}, computed {actual}."
            ),
            Self::UnknownSigningKey(id) => write!(f, "Unknown release signing key ID '{id}'."),
            Self::RevokedSigningKey(id) => write!(f, "Release signing key ID '{id}' is revoked."),
            Self::InvalidSignatureEnvelope(reason) => {
                write!(f, "Invalid release signature envelope: {reason}")
            }
        }
    }
}

impl std::error::Error for UpdateIntegrityError {}

/// Validates that a candidate release matches the allowed channel and is not a downgrade.
/// Returns `Ok(true)` if an upgrade is available, `Ok(false)` if already up to date.
pub fn validate_upgrade_candidate(
    current: &SemVer,
    candidate: &SemVer,
    allowed_channel: ReleaseChannel,
) -> Result<bool, UpdateIntegrityError> {
    let candidate_channel = candidate.channel();
    if allowed_channel == ReleaseChannel::Stable && candidate_channel != ReleaseChannel::Stable {
        return Err(UpdateIntegrityError::ChannelMismatch {
            expected: allowed_channel,
            actual: candidate_channel,
        });
    }
    match candidate.cmp(current) {
        Ordering::Less => Err(UpdateIntegrityError::DowngradeRejected {
            current: current.to_string(),
            candidate: candidate.to_string(),
        }),
        Ordering::Equal => Ok(false),
        Ordering::Greater => Ok(true),
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Sha256SumsEntry {
    pub sha256: String,
    pub filename: String,
}

pub type ChecksumEntry = Sha256SumsEntry;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ParsedChecksumsManifest {
    pub tag: Option<String>,
    pub channel: Option<ReleaseChannel>,
    pub platform: Option<String>,
    pub entries: Vec<ChecksumEntry>,
}

/// Parses a `SHA256SUMS-<platform>.txt` manifest (such as `SHA256SUMS-linux.txt`
/// or `SHA256SUMS-windows.txt`), extracting signed `# youros-release-*` headers
/// alongside checksum entries.
pub fn parse_sha256sums_manifest(
    content: &str,
) -> Result<ParsedChecksumsManifest, UpdateIntegrityError> {
    let mut tag: Option<String> = None;
    let mut channel: Option<ReleaseChannel> = None;
    let mut platform: Option<String> = None;
    let mut entries = Vec::new();

    for raw_line in content.lines() {
        let line = raw_line.trim();
        if line.is_empty() {
            continue;
        }
        if let Some(comment_body) = line.strip_prefix('#') {
            let header = comment_body.trim();
            if let Some(raw_tag) = header.strip_prefix("youros-release-tag:") {
                let value = raw_tag.trim();
                if value.is_empty() || tag.is_some() {
                    return Err(UpdateIntegrityError::MalformedChecksumLine(
                        line.to_string(),
                    ));
                }
                tag = Some(value.to_string());
            } else if let Some(raw_channel) = header.strip_prefix("youros-release-channel:") {
                if channel.is_some() {
                    return Err(UpdateIntegrityError::MalformedChecksumLine(
                        line.to_string(),
                    ));
                }
                let parsed_channel = match raw_channel.trim().to_ascii_lowercase().as_str() {
                    "stable" => ReleaseChannel::Stable,
                    "prerelease" => ReleaseChannel::Prerelease,
                    _ => {
                        return Err(UpdateIntegrityError::MalformedChecksumLine(
                            line.to_string(),
                        ))
                    }
                };
                channel = Some(parsed_channel);
            } else if let Some(raw_platform) = header.strip_prefix("youros-release-platform:") {
                let value = raw_platform.trim().to_ascii_lowercase();
                if value.is_empty() || platform.is_some() {
                    return Err(UpdateIntegrityError::MalformedChecksumLine(
                        line.to_string(),
                    ));
                }
                platform = Some(value);
            }
            continue;
        }
        let mut parts = line.splitn(2, char::is_whitespace);
        let hash_raw = parts.next().unwrap_or("").trim();
        let file_raw = parts.next().unwrap_or("").trim().trim_start_matches('*');

        if hash_raw.len() != 64
            || !hash_raw.bytes().all(|b| b.is_ascii_hexdigit())
            || file_raw.is_empty()
        {
            return Err(UpdateIntegrityError::MalformedChecksumLine(
                line.to_string(),
            ));
        }

        entries.push(Sha256SumsEntry {
            sha256: hash_raw.to_ascii_lowercase(),
            filename: file_raw.to_string(),
        });
    }

    Ok(ParsedChecksumsManifest {
        tag,
        channel,
        platform,
        entries,
    })
}

pub fn parse_sha256sums(content: &str) -> Result<Vec<Sha256SumsEntry>, UpdateIntegrityError> {
    parse_sha256sums_manifest(content).map(|manifest| manifest.entries)
}

pub fn verify_artifact_sha256(
    artifact_bytes: &[u8],
    expected_hex: &str,
) -> Result<(), UpdateIntegrityError> {
    let normalized_expected = expected_hex.trim().to_ascii_lowercase();
    if normalized_expected.len() != 64
        || !normalized_expected.bytes().all(|b| b.is_ascii_hexdigit())
    {
        return Err(UpdateIntegrityError::MalformedChecksumLine(
            expected_hex.to_string(),
        ));
    }

    let mut hasher = Sha256::new();
    hasher.update(artifact_bytes);
    let actual_hex = hex::encode(hasher.finalize());

    if bool::from(actual_hex.as_bytes().ct_eq(normalized_expected.as_bytes())) {
        Ok(())
    } else {
        Err(UpdateIntegrityError::ChecksumMismatch {
            expected: normalized_expected,
            actual: actual_hex,
        })
    }
}

pub fn verify_artifact_against_sums(
    sums_content: &str,
    artifact_filename: &str,
    artifact_bytes: &[u8],
) -> Result<(), UpdateIntegrityError> {
    let entries = parse_sha256sums(sums_content)?;
    let entry = entries
        .iter()
        .find(|item| item.filename == artifact_filename)
        .ok_or_else(|| {
            UpdateIntegrityError::ArtifactMissingFromSums(artifact_filename.to_string())
        })?;
    verify_artifact_sha256(artifact_bytes, &entry.sha256)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SigningKeyStatus {
    Active,
    Deprecated,
    Revoked,
}

pub type KeyStatus = SigningKeyStatus;

/// Compile-time embedded production Ed25519 release signing keys:
/// `(key_id, public_key_hex, status)`.
///
/// Active keys verify signed `SHA256SUMS-<platform>.txt` manifests published by
/// `.github/workflows/desktop-release.yml`. Unknown or revoked keys fail closed.
pub const PRODUCTION_RELEASE_KEYS: &[(&str, &str, KeyStatus)] = &[(
    "youros-release-2027",
    "9112f13127417611b6910adba054f636fb2af062b66e5688a00b32d642cdaca1",
    KeyStatus::Active,
)];

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ReleaseSigningKey {
    pub key_id: String,
    pub algorithm: String,
    pub public_key_hex: String,
    pub status: SigningKeyStatus,
}

#[derive(Debug, Clone, Default)]
pub struct ReleaseKeyRegistry {
    keys: Vec<ReleaseSigningKey>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ReleaseSignatureEnvelope {
    pub key_id: String,
    pub signature_hex: String,
    pub expected_tag: String,
    pub actual_tag: String,
    pub allowed_channel: ReleaseChannel,
}

impl ReleaseKeyRegistry {
    pub fn new(keys: Vec<ReleaseSigningKey>) -> Self {
        Self { keys }
    }

    /// Returns the embedded production Ed25519 release key registry.
    ///
    /// Fails closed (returns an empty registry that rejects every signature with
    /// [`UpdateIntegrityError::UnknownSigningKey`]) until real production Ed25519
    /// public keys are embedded in [`PRODUCTION_RELEASE_KEYS`] at release time.
    pub fn embedded_production() -> Self {
        let keys = PRODUCTION_RELEASE_KEYS
            .iter()
            .map(|(key_id, public_key_hex, status)| ReleaseSigningKey {
                key_id: (*key_id).to_string(),
                algorithm: "ed25519".to_string(),
                public_key_hex: (*public_key_hex).to_string(),
                status: *status,
            })
            .collect();
        Self { keys }
    }

    pub fn is_empty(&self) -> bool {
        self.keys.is_empty()
    }

    pub fn lookup_trusted_key(
        &self,
        key_id: &str,
    ) -> Result<&ReleaseSigningKey, UpdateIntegrityError> {
        let trimmed = key_id.trim();
        let Some(key) = self.keys.iter().find(|k| k.key_id == trimmed) else {
            return Err(UpdateIntegrityError::UnknownSigningKey(trimmed.to_string()));
        };
        if key.status == SigningKeyStatus::Revoked {
            return Err(UpdateIntegrityError::RevokedSigningKey(trimmed.to_string()));
        }
        Ok(key)
    }
}

/// Cryptographically verifies a signed `SHA256SUMS-<platform>.txt` (for example
/// `SHA256SUMS-linux.txt` or `SHA256SUMS-windows.txt`) manifest against the trusted
/// Ed25519 release key registry using strict verification, then enforces that the
/// signed `# youros-release-tag`, `# youros-release-channel`, and
/// `# youros-release-platform` headers inside `manifest_bytes` are present and
/// match the envelope metadata and `expected_platform`.
pub fn verify_signed_checksums_manifest<'a>(
    manifest_bytes: &[u8],
    envelope: &ReleaseSignatureEnvelope,
    registry: &'a ReleaseKeyRegistry,
    expected_platform: &str,
) -> Result<&'a ReleaseSigningKey, UpdateIntegrityError> {
    let key = registry.lookup_trusted_key(&envelope.key_id)?;
    if !key.algorithm.trim().eq_ignore_ascii_case("ed25519") {
        return Err(UpdateIntegrityError::InvalidSignatureEnvelope(format!(
            "unsupported signing algorithm '{}'",
            key.algorithm
        )));
    }

    let pk_bytes = hex::decode(key.public_key_hex.trim()).map_err(|err| {
        UpdateIntegrityError::InvalidSignatureEnvelope(format!("invalid public key hex: {err}"))
    })?;
    let pk_array: [u8; 32] = pk_bytes.try_into().map_err(|_| {
        UpdateIntegrityError::InvalidSignatureEnvelope(
            "Ed25519 public key must be exactly 32 bytes".to_string(),
        )
    })?;
    let verifying_key = VerifyingKey::from_bytes(&pk_array).map_err(|err| {
        UpdateIntegrityError::InvalidSignatureEnvelope(format!("invalid Ed25519 public key: {err}"))
    })?;

    let sig_bytes = hex::decode(envelope.signature_hex.trim()).map_err(|err| {
        UpdateIntegrityError::InvalidSignatureEnvelope(format!("invalid signature hex: {err}"))
    })?;
    let sig_array: [u8; 64] = sig_bytes.try_into().map_err(|_| {
        UpdateIntegrityError::InvalidSignatureEnvelope(
            "Ed25519 signature must be exactly 64 bytes".to_string(),
        )
    })?;
    let signature = Signature::from_bytes(&sig_array);

    // Verify the cryptographic signature over the raw manifest bytes first so no
    // unauthenticated header or checksum content is trusted.
    verifying_key
        .verify_strict(manifest_bytes, &signature)
        .map_err(|err| {
            UpdateIntegrityError::InvalidSignatureEnvelope(format!(
                "Ed25519 signature verification failed: {err}"
            ))
        })?;

    let manifest_str = std::str::from_utf8(manifest_bytes).map_err(|err| {
        UpdateIntegrityError::InvalidSignatureEnvelope(format!(
            "signed SHA256SUMS-<platform>.txt manifest is not valid UTF-8: {err}"
        ))
    })?;
    let parsed = parse_sha256sums_manifest(manifest_str)?;

    let signed_tag = parsed.tag.as_deref().ok_or_else(|| {
        UpdateIntegrityError::InvalidSignatureEnvelope(
            "signed SHA256SUMS-<platform>.txt is missing required '# youros-release-tag:' header"
                .to_string(),
        )
    })?;
    let signed_channel = parsed.channel.ok_or_else(|| {
        UpdateIntegrityError::InvalidSignatureEnvelope(
            "signed SHA256SUMS-<platform>.txt is missing required '# youros-release-channel:' header"
                .to_string(),
        )
    })?;
    let signed_platform = parsed.platform.as_deref().ok_or_else(|| {
        UpdateIntegrityError::InvalidSignatureEnvelope(
            "signed SHA256SUMS-<platform>.txt is missing required '# youros-release-platform:' header"
                .to_string(),
        )
    })?;

    let expected_platform_norm = expected_platform.trim().to_ascii_lowercase();
    if expected_platform_norm.is_empty() || signed_platform != expected_platform_norm {
        return Err(UpdateIntegrityError::InvalidSignatureEnvelope(format!(
            "platform mismatch: expected '{expected_platform_norm}', signed SHA256SUMS-<platform>.txt has '{signed_platform}'"
        )));
    }

    let expected_tag = envelope.expected_tag.trim();
    let actual_tag = envelope.actual_tag.trim();
    if expected_tag.is_empty() || expected_tag != actual_tag {
        return Err(UpdateIntegrityError::InvalidSignatureEnvelope(format!(
            "tag mismatch: expected '{expected_tag}', got '{actual_tag}'"
        )));
    }
    if signed_tag != expected_tag {
        return Err(UpdateIntegrityError::InvalidSignatureEnvelope(format!(
            "signed header tag mismatch: expected '{expected_tag}', signed SHA256SUMS-<platform>.txt has '{signed_tag}'"
        )));
    }

    let parsed_version = SemVer::parse(signed_tag)?;
    let semver_channel = parsed_version.channel();
    if signed_channel != semver_channel {
        return Err(UpdateIntegrityError::ChannelMismatch {
            expected: semver_channel,
            actual: signed_channel,
        });
    }
    if envelope.allowed_channel == ReleaseChannel::Stable
        && signed_channel != ReleaseChannel::Stable
    {
        return Err(UpdateIntegrityError::ChannelMismatch {
            expected: envelope.allowed_channel,
            actual: signed_channel,
        });
    }

    Ok(key)
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct LifecycleCheckStatus {
    pub safe: bool,
    pub requires_confirmation: bool,
    pub running_agents: u32,
    pub pending_approvals: u32,
    pub warning: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UpdateDeferralDecision {
    ProceedWithSelectiveBackup,
    DeferUpdate { reason: String },
}

/// Fail-closed update deferral policy matching `macos/Sources/YourOSCore/UpdateDeferralPolicy.swift`.
pub fn evaluate_update_deferral(
    lifecycle_check: Option<&LifecycleCheckStatus>,
    user_confirmed_override: bool,
) -> UpdateDeferralDecision {
    if user_confirmed_override {
        return UpdateDeferralDecision::ProceedWithSelectiveBackup;
    }

    let Some(check) = lifecycle_check else {
        return UpdateDeferralDecision::DeferUpdate {
            reason: "Cannot confirm whether agents or approvals are idle right now. Update is waiting until engine status is available.".to_string(),
        };
    };

    let is_busy = !check.safe
        || check.requires_confirmation
        || check.running_agents > 0
        || check.pending_approvals > 0;

    if !is_busy {
        return UpdateDeferralDecision::ProceedWithSelectiveBackup;
    }

    if let Some(warning) = check.warning.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        return UpdateDeferralDecision::DeferUpdate {
            reason: warning.to_string(),
        };
    }

    let mut parts = Vec::new();
    if check.running_agents > 0 {
        let noun = if check.running_agents == 1 {
            "agent is"
        } else {
            "agents are"
        };
        parts.push(format!("{} {noun} still running", check.running_agents));
    }
    if check.pending_approvals > 0 {
        let noun = if check.pending_approvals == 1 {
            "approval is"
        } else {
            "approvals are"
        };
        parts.push(format!("{} {noun} waiting", check.pending_approvals));
    }

    let reason = if parts.is_empty() {
        "Active work is in progress. Update is deferred until the engine is idle.".to_string()
    } else {
        format!("Update deferred while {}.", parts.join(" and "))
    };
    UpdateDeferralDecision::DeferUpdate { reason }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn semver_rejects_downgrade_and_channel_mismatch() {
        let current = SemVer::parse("1.2.0").unwrap();
        let newer = SemVer::parse("v1.3.0").unwrap();
        let older = SemVer::parse("1.1.9").unwrap();
        let pre = SemVer::parse("1.3.0-rc.1").unwrap();

        assert_eq!(
            validate_upgrade_candidate(&current, &newer, ReleaseChannel::Stable).unwrap(),
            true
        );
        assert_eq!(
            validate_upgrade_candidate(&current, &current, ReleaseChannel::Stable).unwrap(),
            false
        );

        assert!(matches!(
            validate_upgrade_candidate(&current, &older, ReleaseChannel::Stable),
            Err(UpdateIntegrityError::DowngradeRejected { .. })
        ));

        assert!(matches!(
            validate_upgrade_candidate(&current, &pre, ReleaseChannel::Stable),
            Err(UpdateIntegrityError::ChannelMismatch {
                expected: ReleaseChannel::Stable,
                actual: ReleaseChannel::Prerelease
            })
        ));

        assert_eq!(
            validate_upgrade_candidate(&current, &pre, ReleaseChannel::Prerelease).unwrap(),
            true
        );
        assert!(newer > pre);
    }

    #[test]
    fn sha256sums_parser_and_verification_detect_mismatch() {
        let payload = b"youros-desktop-release-artifact";
        let expected_hash = hex::encode(Sha256::digest(payload));
        let sums = format!(
            "# release checksums\n{expected_hash}  youros-desktop_1.3.0_amd64.deb\n"
        );

        verify_artifact_against_sums(&sums, "youros-desktop_1.3.0_amd64.deb", payload)
            .expect("matching artifact should pass");

        let mismatch = verify_artifact_against_sums(
            &sums,
            "youros-desktop_1.3.0_amd64.deb",
            b"tampered-bytes",
        );
        assert!(matches!(
            mismatch,
            Err(UpdateIntegrityError::ChecksumMismatch { .. })
        ));

        let missing = verify_artifact_against_sums(&sums, "other.exe", payload);
        assert!(matches!(
            missing,
            Err(UpdateIntegrityError::ArtifactMissingFromSums(_))
        ));
    }

    #[test]
    fn ed25519_manifest_verification_supports_rotation_and_rejects_tampering_wrong_or_revoked_keys()
    {
        use ed25519_dalek::{Signer, SigningKey};

        let deprecated_sk = SigningKey::from_bytes(&[0x11u8; 32]);
        let active_sk = SigningKey::from_bytes(&[0x22u8; 32]);
        let revoked_sk = SigningKey::from_bytes(&[0x33u8; 32]);
        let rogue_sk = SigningKey::from_bytes(&[0x44u8; 32]);

        let registry = ReleaseKeyRegistry::new(vec![
            ReleaseSigningKey {
                key_id: "release-2026".to_string(),
                algorithm: "ed25519".to_string(),
                public_key_hex: hex::encode(deprecated_sk.verifying_key().to_bytes()),
                status: SigningKeyStatus::Deprecated,
            },
            ReleaseSigningKey {
                key_id: "release-2027".to_string(),
                algorithm: "ed25519".to_string(),
                public_key_hex: hex::encode(active_sk.verifying_key().to_bytes()),
                status: SigningKeyStatus::Active,
            },
            ReleaseSigningKey {
                key_id: "release-compromised".to_string(),
                algorithm: "ed25519".to_string(),
                public_key_hex: hex::encode(revoked_sk.verifying_key().to_bytes()),
                status: SigningKeyStatus::Revoked,
            },
        ]);

        let manifest = concat!(
            "# youros-release-tag: v1.3.0\n",
            "# youros-release-channel: stable\n",
            "# youros-release-platform: linux\n",
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  youros-desktop_1.3.0_amd64.deb\n"
        )
        .as_bytes();
        let active_sig = hex::encode(active_sk.sign(manifest).to_bytes());
        let deprecated_sig = hex::encode(deprecated_sk.sign(manifest).to_bytes());
        let revoked_sig = hex::encode(revoked_sk.sign(manifest).to_bytes());
        let rogue_sig = hex::encode(rogue_sk.sign(manifest).to_bytes());

        // Active key valid signature with matching signed headers passes.
        let active_env = ReleaseSignatureEnvelope {
            key_id: "release-2027".to_string(),
            signature_hex: active_sig.clone(),
            expected_tag: "v1.3.0".to_string(),
            actual_tag: "v1.3.0".to_string(),
            allowed_channel: ReleaseChannel::Stable,
        };
        assert_eq!(
            verify_signed_checksums_manifest(manifest, &active_env, &registry, "linux")
                .expect("valid active signature must pass")
                .key_id,
            "release-2027"
        );

        // Deprecated key valid signature passes during rotation window.
        let deprecated_env = ReleaseSignatureEnvelope {
            key_id: "release-2026".to_string(),
            signature_hex: deprecated_sig,
            expected_tag: "v1.3.0".to_string(),
            actual_tag: "v1.3.0".to_string(),
            allowed_channel: ReleaseChannel::Stable,
        };
        assert_eq!(
            verify_signed_checksums_manifest(manifest, &deprecated_env, &registry, "linux")
                .expect("valid deprecated key signature must pass")
                .key_id,
            "release-2026"
        );

        // Tampered manifest bytes fail verification.
        let tampered_manifest = concat!(
            "# youros-release-tag: v1.3.0\n",
            "# youros-release-channel: stable\n",
            "# youros-release-platform: linux\n",
            "0000000000000000000000000000000000000000000000000000000000000000  youros-desktop_1.3.0_amd64.deb\n"
        )
        .as_bytes();
        assert!(matches!(
            verify_signed_checksums_manifest(tampered_manifest, &active_env, &registry, "linux"),
            Err(UpdateIntegrityError::InvalidSignatureEnvelope(_))
        ));

        // Signature from wrong key fails verification.
        let wrong_key_env = ReleaseSignatureEnvelope {
            key_id: "release-2027".to_string(),
            signature_hex: rogue_sig,
            expected_tag: "v1.3.0".to_string(),
            actual_tag: "v1.3.0".to_string(),
            allowed_channel: ReleaseChannel::Stable,
        };
        assert!(matches!(
            verify_signed_checksums_manifest(manifest, &wrong_key_env, &registry, "linux"),
            Err(UpdateIntegrityError::InvalidSignatureEnvelope(_))
        ));

        // Revoked key fails even with a mathematically valid signature.
        let revoked_env = ReleaseSignatureEnvelope {
            key_id: "release-compromised".to_string(),
            signature_hex: revoked_sig,
            expected_tag: "v1.3.0".to_string(),
            actual_tag: "v1.3.0".to_string(),
            allowed_channel: ReleaseChannel::Stable,
        };
        assert!(matches!(
            verify_signed_checksums_manifest(manifest, &revoked_env, &registry, "linux"),
            Err(UpdateIntegrityError::RevokedSigningKey(_))
        ));

        // Unknown key fails.
        let unknown_env = ReleaseSignatureEnvelope {
            key_id: "unknown-key".to_string(),
            signature_hex: active_sig.clone(),
            expected_tag: "v1.3.0".to_string(),
            actual_tag: "v1.3.0".to_string(),
            allowed_channel: ReleaseChannel::Stable,
        };
        assert!(matches!(
            verify_signed_checksums_manifest(manifest, &unknown_env, &registry, "linux"),
            Err(UpdateIntegrityError::UnknownSigningKey(_))
        ));

        // Tag mismatch and platform mismatch fail.
        let tag_mismatch_env = ReleaseSignatureEnvelope {
            key_id: "release-2027".to_string(),
            signature_hex: active_sig.clone(),
            expected_tag: "v1.3.0".to_string(),
            actual_tag: "v1.3.1".to_string(),
            allowed_channel: ReleaseChannel::Stable,
        };
        assert!(matches!(
            verify_signed_checksums_manifest(manifest, &tag_mismatch_env, &registry, "linux"),
            Err(UpdateIntegrityError::InvalidSignatureEnvelope(_))
        ));

        assert!(matches!(
            verify_signed_checksums_manifest(manifest, &active_env, &registry, "windows"),
            Err(UpdateIntegrityError::InvalidSignatureEnvelope(_))
        ));

        // Prerelease manifest presented to a stable channel fails with ChannelMismatch.
        let prerelease_manifest = concat!(
            "# youros-release-tag: v1.3.0-rc.1\n",
            "# youros-release-channel: prerelease\n",
            "# youros-release-platform: linux\n",
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  youros-desktop_1.3.0-rc.1_amd64.deb\n"
        )
        .as_bytes();
        let prerelease_sig = hex::encode(active_sk.sign(prerelease_manifest).to_bytes());
        let channel_mismatch_env = ReleaseSignatureEnvelope {
            key_id: "release-2027".to_string(),
            signature_hex: prerelease_sig,
            expected_tag: "v1.3.0-rc.1".to_string(),
            actual_tag: "v1.3.0-rc.1".to_string(),
            allowed_channel: ReleaseChannel::Stable,
        };
        assert!(matches!(
            verify_signed_checksums_manifest(
                prerelease_manifest,
                &channel_mismatch_env,
                &registry,
                "linux"
            ),
            Err(UpdateIntegrityError::ChannelMismatch {
                expected: ReleaseChannel::Stable,
                actual: ReleaseChannel::Prerelease
            })
        ));

        // Stable manifest presented to a prerelease channel passes (matching validate_upgrade_candidate).
        let prerelease_accepts_stable_env = ReleaseSignatureEnvelope {
            key_id: "release-2027".to_string(),
            signature_hex: active_sig,
            expected_tag: "v1.3.0".to_string(),
            actual_tag: "v1.3.0".to_string(),
            allowed_channel: ReleaseChannel::Prerelease,
        };
        assert_eq!(
            verify_signed_checksums_manifest(
                manifest,
                &prerelease_accepts_stable_env,
                &registry,
                "linux"
            )
            .expect("prerelease channel must accept signed stable manifest")
            .key_id,
            "release-2027"
        );
    }

    #[test]
    fn signed_manifest_headers_prevent_unsigned_envelope_replay_and_missing_headers() {
        use ed25519_dalek::{Signer, SigningKey};

        let active_sk = SigningKey::from_bytes(&[0x55u8; 32]);
        let registry = ReleaseKeyRegistry::new(vec![ReleaseSigningKey {
            key_id: "release-2027".to_string(),
            algorithm: "ed25519".to_string(),
            public_key_hex: hex::encode(active_sk.verifying_key().to_bytes()),
            status: SigningKeyStatus::Active,
        }]);

        let signed_prerelease = concat!(
            "# youros-release-tag: v1.3.0-rc.1\n",
            "# youros-release-channel: prerelease\n",
            "# youros-release-platform: windows\n",
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  youros-desktop_1.3.0-rc.1_x64-setup.exe\n"
        );
        let parsed = parse_sha256sums_manifest(signed_prerelease).expect("headers should parse");
        assert_eq!(parsed.tag.as_deref(), Some("v1.3.0-rc.1"));
        assert_eq!(parsed.channel, Some(ReleaseChannel::Prerelease));
        assert_eq!(parsed.platform.as_deref(), Some("windows"));
        assert_eq!(parsed.entries.len(), 1);

        let valid_sig = hex::encode(active_sk.sign(signed_prerelease.as_bytes()).to_bytes());

        // Matching envelope passes.
        let valid_env = ReleaseSignatureEnvelope {
            key_id: "release-2027".to_string(),
            signature_hex: valid_sig.clone(),
            expected_tag: "v1.3.0-rc.1".to_string(),
            actual_tag: "v1.3.0-rc.1".to_string(),
            allowed_channel: ReleaseChannel::Prerelease,
        };
        verify_signed_checksums_manifest(
            signed_prerelease.as_bytes(),
            &valid_env,
            &registry,
            "windows",
        )
        .expect("matching signed headers must pass");

        // Replaying valid signed manifest bytes with an edited unsigned .sig envelope tag fails closed.
        let replayed_tag_env = ReleaseSignatureEnvelope {
            key_id: "release-2027".to_string(),
            signature_hex: valid_sig.clone(),
            expected_tag: "v1.4.0".to_string(),
            actual_tag: "v1.4.0".to_string(),
            allowed_channel: ReleaseChannel::Stable,
        };
        assert!(matches!(
            verify_signed_checksums_manifest(
                signed_prerelease.as_bytes(),
                &replayed_tag_env,
                &registry,
                "windows"
            ),
            Err(UpdateIntegrityError::InvalidSignatureEnvelope(_))
        ));

        // Replaying valid signed manifest bytes with an edited unsigned .sig envelope channel fails closed.
        let replayed_channel_env = ReleaseSignatureEnvelope {
            key_id: "release-2027".to_string(),
            signature_hex: valid_sig,
            expected_tag: "v1.3.0-rc.1".to_string(),
            actual_tag: "v1.3.0-rc.1".to_string(),
            allowed_channel: ReleaseChannel::Stable,
        };
        assert!(matches!(
            verify_signed_checksums_manifest(
                signed_prerelease.as_bytes(),
                &replayed_channel_env,
                &registry,
                "windows"
            ),
            Err(UpdateIntegrityError::ChannelMismatch {
                expected: ReleaseChannel::Stable,
                actual: ReleaseChannel::Prerelease
            })
        ));

        // Missing any required signed header fails closed even with a valid signature.
        let missing_headers_cases = [
            // Missing tag
            concat!(
                "# youros-release-channel: stable\n",
                "# youros-release-platform: linux\n",
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  youros-desktop_1.3.0_amd64.deb\n"
            ),
            // Missing channel
            concat!(
                "# youros-release-tag: v1.3.0\n",
                "# youros-release-platform: linux\n",
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  youros-desktop_1.3.0_amd64.deb\n"
            ),
            // Missing platform
            concat!(
                "# youros-release-tag: v1.3.0\n",
                "# youros-release-channel: stable\n",
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  youros-desktop_1.3.0_amd64.deb\n"
            ),
        ];

        for body in missing_headers_cases {
            let sig = hex::encode(active_sk.sign(body.as_bytes()).to_bytes());
            let env = ReleaseSignatureEnvelope {
                key_id: "release-2027".to_string(),
                signature_hex: sig,
                expected_tag: "v1.3.0".to_string(),
                actual_tag: "v1.3.0".to_string(),
                allowed_channel: ReleaseChannel::Stable,
            };
            assert!(matches!(
                verify_signed_checksums_manifest(body.as_bytes(), &env, &registry, "linux"),
                Err(UpdateIntegrityError::InvalidSignatureEnvelope(_))
            ));
        }
    }

    #[test]
    fn embedded_production_registry_loads_active_key_and_rejects_untrusted_signatures() {
        use ed25519_dalek::{Signer, SigningKey};

        let registry = ReleaseKeyRegistry::embedded_production();
        assert!(!PRODUCTION_RELEASE_KEYS.is_empty());
        assert!(!registry.is_empty());
        let active_key = registry
            .lookup_trusted_key("youros-release-2027")
            .expect("embedded production key must be active");
        let raw_pub = hex::decode(&active_key.public_key_hex).expect("valid hex public key");
        let pub_arr: [u8; 32] = raw_pub.try_into().expect("32-byte Ed25519 public key");
        assert!(VerifyingKey::from_bytes(&pub_arr).is_ok());

        let sk = SigningKey::from_bytes(&[0x77u8; 32]);
        let manifest = concat!(
            "# youros-release-tag: v1.3.0\n",
            "# youros-release-channel: stable\n",
            "# youros-release-platform: linux\n",
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  youros-desktop_1.3.0_amd64.deb\n"
        )
        .as_bytes();
        // Forged signature claiming the real production key_id must fail closed.
        let forged_env = ReleaseSignatureEnvelope {
            key_id: "youros-release-2027".to_string(),
            signature_hex: hex::encode(sk.sign(manifest).to_bytes()),
            expected_tag: "v1.3.0".to_string(),
            actual_tag: "v1.3.0".to_string(),
            allowed_channel: ReleaseChannel::Stable,
        };
        assert!(matches!(
            verify_signed_checksums_manifest(manifest, &forged_env, &registry, "linux"),
            Err(UpdateIntegrityError::InvalidSignatureEnvelope(_))
        ));

        // Unknown key_id and empty registry must both fail closed.
        let unknown_env = ReleaseSignatureEnvelope {
            key_id: "unknown-key-id".to_string(),
            ..forged_env
        };
        assert!(matches!(
            verify_signed_checksums_manifest(manifest, &unknown_env, &registry, "linux"),
            Err(UpdateIntegrityError::UnknownSigningKey(id)) if id == "unknown-key-id"
        ));
        let empty_registry = ReleaseKeyRegistry::new(vec![]);
        assert!(matches!(
            verify_signed_checksums_manifest(manifest, &unknown_env, &empty_registry, "linux"),
            Err(UpdateIntegrityError::UnknownSigningKey(id)) if id == "unknown-key-id"
        ));
    }

    #[test]
    fn update_deferral_policy_fails_closed_for_unreachable_or_busy_engine() {
        assert!(matches!(
            evaluate_update_deferral(None, false),
            UpdateDeferralDecision::DeferUpdate { .. }
        ));

        let idle = LifecycleCheckStatus {
            safe: true,
            requires_confirmation: false,
            running_agents: 0,
            pending_approvals: 0,
            warning: None,
        };
        assert_eq!(
            evaluate_update_deferral(Some(&idle), false),
            UpdateDeferralDecision::ProceedWithSelectiveBackup
        );

        let running = LifecycleCheckStatus {
            safe: true,
            requires_confirmation: false,
            running_agents: 2,
            pending_approvals: 0,
            warning: None,
        };
        assert!(matches!(
            evaluate_update_deferral(Some(&running), false),
            UpdateDeferralDecision::DeferUpdate { reason } if reason.contains("2 agents are still running")
        ));

        let pending = LifecycleCheckStatus {
            safe: true,
            requires_confirmation: false,
            running_agents: 0,
            pending_approvals: 1,
            warning: None,
        };
        assert!(matches!(
            evaluate_update_deferral(Some(&pending), false),
            UpdateDeferralDecision::DeferUpdate { reason } if reason.contains("1 approval is waiting")
        ));

        let unsafe_flag = LifecycleCheckStatus {
            safe: false,
            requires_confirmation: true,
            running_agents: 0,
            pending_approvals: 0,
            warning: Some("Active build in progress".to_string()),
        };
        assert_eq!(
            evaluate_update_deferral(Some(&unsafe_flag), false),
            UpdateDeferralDecision::DeferUpdate {
                reason: "Active build in progress".to_string()
            }
        );

        // Explicit user override proceeds with selective backup.
        assert_eq!(
            evaluate_update_deferral(Some(&unsafe_flag), true),
            UpdateDeferralDecision::ProceedWithSelectiveBackup
        );
    }
}
