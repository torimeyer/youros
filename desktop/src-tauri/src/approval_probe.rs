use crate::engine_auth::generate_nonce;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::fmt;
use std::fs;
use std::io::{Read, Write};
use std::path::Path;
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};
use subtle::ConstantTimeEq;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

pub const HELPER_TIMEOUT: Duration = Duration::from_secs(20);

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ApprovalError {
    HelperBinaryReadFailed(String),
    HelperDigestMismatch,
    SessionLockedBeforePrompt,
    SessionLockedAfterPrompt,
    UnissuedChallenge,
    ReplayNonceRejected,
    UserCancelled,
    UserDenied,
    InvalidChallenge(String),
    ReceiptBindingMismatch,
    HelperExecutionFailed(String),
}

impl fmt::Display for ApprovalError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::HelperBinaryReadFailed(msg) => {
                write!(f, "Could not read approval helper binary: {msg}")
            }
            Self::HelperDigestMismatch => {
                write!(f, "Approval helper binary SHA-256 digest did not match.")
            }
            Self::SessionLockedBeforePrompt => {
                write!(f, "Desktop session is locked before approval prompt.")
            }
            Self::SessionLockedAfterPrompt => {
                write!(f, "Desktop session became locked before approval completed.")
            }
            Self::UnissuedChallenge => {
                write!(f, "Approval challenge was not issued by this gate.")
            }
            Self::ReplayNonceRejected => {
                write!(f, "Approval challenge nonce has already been used.")
            }
            Self::UserCancelled => {
                write!(f, "User cancelled the OS approval prompt.")
            }
            Self::UserDenied => {
                write!(f, "User denied the OS approval prompt.")
            }
            Self::InvalidChallenge(msg) => write!(f, "Invalid approval challenge: {msg}"),
            Self::ReceiptBindingMismatch => {
                write!(f, "Approval receipt did not match challenge binding.")
            }
            Self::HelperExecutionFailed(msg) => write!(f, "Approval helper failed: {msg}"),
        }
    }
}

impl std::error::Error for ApprovalError {}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SessionCheckStage {
    BeforePrompt,
    AfterPrompt,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ApprovalChallenge {
    pub action: String,
    pub target_hash: String,
    pub nonce: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum HelperOutcome {
    Approved,
    Cancelled,
    Denied,
}

/// JSON message returned by the digest-verified OS approval helper over its
/// private anonymous stdout pipe (never via a shared file or engine_auth_secret).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct HelperPipeResponse {
    pub action: String,
    pub target_hash: String,
    pub nonce: String,
    pub outcome: HelperOutcome,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ApprovalReceipt {
    pub action: String,
    pub target_hash: String,
    pub nonce: String,
    pub os_verified: bool,
}

pub trait SessionLockChecker {
    fn is_session_unlocked(&self) -> bool;
}

/// Verify the desktop session is unlocked at the specified stage of an approval flow.
pub fn check_unlocked_session(
    checker: &dyn SessionLockChecker,
    stage: SessionCheckStage,
) -> Result<(), ApprovalError> {
    if checker.is_session_unlocked() {
        Ok(())
    } else {
        match stage {
            SessionCheckStage::BeforePrompt => Err(ApprovalError::SessionLockedBeforePrompt),
            SessionCheckStage::AfterPrompt => Err(ApprovalError::SessionLockedAfterPrompt),
        }
    }
}

/// Private anonymous stdin/stdout pipe transport between the desktop shell and
/// the digest-verified OS approval helper process.
pub trait ApprovalHelperTransport {
    fn invoke_over_private_pipe(
        &self,
        helper_path: &Path,
        challenge: &ApprovalChallenge,
    ) -> Result<HelperPipeResponse, ApprovalError>;
}

/// Production transport that spawns the verified helper binary with private
/// anonymous stdin/stdout pipes, writes the challenge JSON to stdin, and reads
/// the OS-verified JSON response from stdout.
pub struct StdioPipeTransport;

impl StdioPipeTransport {
    const DEFAULT_ARGS: &'static [&'static str] = &["--approve"];

    pub fn invoke_with_args_and_timeout(
        helper_path: &Path,
        args: &[&str],
        challenge: &ApprovalChallenge,
        timeout: Duration,
    ) -> Result<HelperPipeResponse, ApprovalError> {
        let mut cmd = Command::new(helper_path);
        cmd.args(args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());

        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd
            .spawn()
            .map_err(|err| ApprovalError::HelperExecutionFailed(err.to_string()))?;

        let payload = serde_json::to_vec(challenge)
            .map_err(|err| ApprovalError::HelperExecutionFailed(err.to_string()))?;

        if let Some(mut stdin) = child.stdin.take() {
            stdin
                .write_all(&payload)
                .map_err(|err| ApprovalError::HelperExecutionFailed(err.to_string()))?;
        }

        let stdout_handle = child.stdout.take().map(|mut stdout| {
            thread::spawn(move || {
                let mut buf = Vec::new();
                stdout.read_to_end(&mut buf).map(|_| buf)
            })
        });

        let deadline = Instant::now() + timeout;
        let status = loop {
            match child.try_wait() {
                Ok(Some(exit_status)) => break exit_status,
                Ok(None) => {
                    if Instant::now() >= deadline {
                        let _ = child.kill();
                        let _ = child.wait();
                        if let Some(handle) = stdout_handle {
                            let _ = handle.join();
                        }
                        return Err(ApprovalError::HelperExecutionFailed(format!(
                            "approval helper timed out after {} seconds",
                            timeout.as_secs()
                        )));
                    }
                    thread::sleep(Duration::from_millis(15));
                }
                Err(err) => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(ApprovalError::HelperExecutionFailed(err.to_string()));
                }
            }
        };

        let stdout_bytes = match stdout_handle {
            Some(handle) => handle
                .join()
                .map_err(|_| {
                    ApprovalError::HelperExecutionFailed("stdout reader thread panicked".to_string())
                })?
                .map_err(|err| ApprovalError::HelperExecutionFailed(err.to_string()))?,
            None => Vec::new(),
        };

        match status.code() {
            Some(0) | Some(1) | Some(2) => {
                let parsed =
                    serde_json::from_slice::<HelperPipeResponse>(&stdout_bytes).map_err(|err| {
                        ApprovalError::HelperExecutionFailed(format!(
                            "invalid pipe JSON (status {status}): {err}"
                        ))
                    })?;
                if status.code() != Some(0) && parsed.outcome == HelperOutcome::Approved {
                    return Err(ApprovalError::HelperExecutionFailed(format!(
                        "helper returned approved outcome with non-zero status {status}"
                    )));
                }
                Ok(parsed)
            }
            _ => Err(ApprovalError::HelperExecutionFailed(format!(
                "helper exited with status {status}"
            ))),
        }
    }

    fn invoke_with_timeout(
        helper_path: &Path,
        challenge: &ApprovalChallenge,
        timeout: Duration,
    ) -> Result<HelperPipeResponse, ApprovalError> {
        Self::invoke_with_args_and_timeout(helper_path, Self::DEFAULT_ARGS, challenge, timeout)
    }
}

impl ApprovalHelperTransport for StdioPipeTransport {
    fn invoke_over_private_pipe(
        &self,
        helper_path: &Path,
        challenge: &ApprovalChallenge,
    ) -> Result<HelperPipeResponse, ApprovalError> {
        Self::invoke_with_timeout(helper_path, challenge, HELPER_TIMEOUT)
    }
}

pub fn sha256_file_hex(path: &Path) -> Result<String, ApprovalError> {
    let bytes = fs::read(path)
        .map_err(|err| ApprovalError::HelperBinaryReadFailed(format!("{}: {err}", path.display())))?;
    let digest = Sha256::digest(&bytes);
    Ok(hex::encode(digest))
}

pub fn verify_helper_binary_digest(
    helper_path: &Path,
    expected_sha256_hex: &str,
) -> Result<(), ApprovalError> {
    let actual_hex = sha256_file_hex(helper_path)?;
    let actual_bytes = hex::decode(&actual_hex).map_err(|_| ApprovalError::HelperDigestMismatch)?;
    let expected_bytes =
        hex::decode(expected_sha256_hex.trim()).map_err(|_| ApprovalError::HelperDigestMismatch)?;

    if actual_bytes.len() != expected_bytes.len() {
        return Err(ApprovalError::HelperDigestMismatch);
    }
    if bool::from(actual_bytes.ct_eq(&expected_bytes)) {
        Ok(())
    } else {
        Err(ApprovalError::HelperDigestMismatch)
    }
}

pub struct ApprovalGate {
    expected_helper_sha256_hex: String,
    /// Registry of active single-use challenges issued by this gate, keyed by nonce.
    issued_challenges: HashMap<String, ApprovalChallenge>,
    /// Burned nonces from every terminal outcome (approved, cancelled, denied, locked, failed).
    consumed_nonces: HashSet<String>,
}

impl ApprovalGate {
    pub fn new(expected_helper_sha256_hex: String) -> Self {
        Self {
            expected_helper_sha256_hex,
            issued_challenges: HashMap::new(),
            consumed_nonces: HashSet::new(),
        }
    }

    pub fn issue_challenge(
        &mut self,
        action: &str,
        target_hash: &str,
    ) -> Result<ApprovalChallenge, ApprovalError> {
        if action.trim().is_empty() || target_hash.trim().is_empty() {
            return Err(ApprovalError::InvalidChallenge(
                "action and target_hash must be non-empty".to_string(),
            ));
        }
        let challenge = ApprovalChallenge {
            action: action.trim().to_string(),
            target_hash: target_hash.trim().to_string(),
            nonce: generate_nonce(),
        };
        self.issued_challenges
            .insert(challenge.nonce.clone(), challenge.clone());
        Ok(challenge)
    }

    fn consume_issued_challenge(
        &mut self,
        challenge: &ApprovalChallenge,
    ) -> Result<ApprovalChallenge, ApprovalError> {
        if self.consumed_nonces.contains(&challenge.nonce) {
            return Err(ApprovalError::ReplayNonceRejected);
        }
        let Some(issued) = self.issued_challenges.remove(&challenge.nonce) else {
            return Err(ApprovalError::UnissuedChallenge);
        };
        // Burn the nonce immediately on any terminal attempt so it can never be replayed.
        self.consumed_nonces.insert(challenge.nonce.clone());
        if issued != *challenge {
            return Err(ApprovalError::ReceiptBindingMismatch);
        }
        Ok(issued)
    }

    /// Verify a private-pipe response for a previously issued challenge and burn the challenge
    /// regardless of whether the outcome is approved, cancelled, denied, or locked.
    pub fn verify_receipt(
        &mut self,
        challenge: &ApprovalChallenge,
        response: &HelperPipeResponse,
        session_checker: &dyn SessionLockChecker,
    ) -> Result<ApprovalReceipt, ApprovalError> {
        let issued = self.consume_issued_challenge(challenge)?;

        check_unlocked_session(session_checker, SessionCheckStage::AfterPrompt)?;

        match response.outcome {
            HelperOutcome::Approved => {}
            HelperOutcome::Cancelled => return Err(ApprovalError::UserCancelled),
            HelperOutcome::Denied => return Err(ApprovalError::UserDenied),
        }

        if response.action != issued.action
            || response.target_hash != issued.target_hash
            || response.nonce != issued.nonce
        {
            return Err(ApprovalError::ReceiptBindingMismatch);
        }

        Ok(ApprovalReceipt {
            action: issued.action,
            target_hash: issued.target_hash,
            nonce: issued.nonce,
            os_verified: true,
        })
    }

    pub fn run_probe(
        &mut self,
        helper_path: &Path,
        challenge: &ApprovalChallenge,
        session_checker: &dyn SessionLockChecker,
        transport: &dyn ApprovalHelperTransport,
    ) -> Result<ApprovalReceipt, ApprovalError> {
        // 1. Reject already-consumed nonces and unissued challenges before touching the helper.
        if self.consumed_nonces.contains(&challenge.nonce) {
            return Err(ApprovalError::ReplayNonceRejected);
        }
        match self.issued_challenges.get(&challenge.nonce) {
            Some(issued) if issued == challenge => {}
            Some(_) => {
                self.issued_challenges.remove(&challenge.nonce);
                self.consumed_nonces.insert(challenge.nonce.clone());
                return Err(ApprovalError::ReceiptBindingMismatch);
            }
            None => return Err(ApprovalError::UnissuedChallenge),
        }

        // 2. Verify helper binary SHA-256 digest before spawning.
        verify_helper_binary_digest(helper_path, &self.expected_helper_sha256_hex)?;

        // 3. Require an unlocked desktop session before prompting (burn challenge if locked).
        if let Err(err) = check_unlocked_session(session_checker, SessionCheckStage::BeforePrompt) {
            self.issued_challenges.remove(&challenge.nonce);
            self.consumed_nonces.insert(challenge.nonce.clone());
            return Err(err);
        }

        // 4. Invoke the verified helper over a private anonymous stdin/stdout pipe.
        let pipe_response = match transport.invoke_over_private_pipe(helper_path, challenge) {
            Ok(resp) => resp,
            Err(err) => {
                self.issued_challenges.remove(&challenge.nonce);
                self.consumed_nonces.insert(challenge.nonce.clone());
                return Err(err);
            }
        };

        // 5. Verify unlocked session after prompt, outcome, binding, and burn the challenge.
        self.verify_receipt(challenge, &pipe_response, session_checker)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;
    use std::env;

    struct SequenceLockChecker {
        states: Vec<bool>,
        index: Cell<usize>,
    }

    impl SequenceLockChecker {
        fn new(states: Vec<bool>) -> Self {
            Self {
                states,
                index: Cell::new(0),
            }
        }
    }

    impl SessionLockChecker for SequenceLockChecker {
        fn is_session_unlocked(&self) -> bool {
            let idx = self.index.get();
            self.index.set(idx + 1);
            self.states.get(idx).copied().unwrap_or(false)
        }
    }

    struct StubPipeTransport {
        outcome: HelperOutcome,
        called: Cell<bool>,
    }

    impl StubPipeTransport {
        fn new(outcome: HelperOutcome) -> Self {
            Self {
                outcome,
                called: Cell::new(false),
            }
        }
    }

    impl ApprovalHelperTransport for StubPipeTransport {
        fn invoke_over_private_pipe(
            &self,
            _helper_path: &Path,
            challenge: &ApprovalChallenge,
        ) -> Result<HelperPipeResponse, ApprovalError> {
            self.called.set(true);
            Ok(HelperPipeResponse {
                action: challenge.action.clone(),
                target_hash: challenge.target_hash.clone(),
                nonce: challenge.nonce.clone(),
                outcome: self.outcome,
            })
        }
    }

    fn write_temp_helper(name: &str, contents: &[u8]) -> std::path::PathBuf {
        let path = env::temp_dir().join(format!(
            "youros-approval-test-{}-{}-{name}",
            std::process::id(),
            generate_nonce()
        ));
        fs::write(&path, contents).expect("write temp helper binary");
        path
    }

    #[test]
    fn valid_helper_and_unlocked_session_produces_verified_receipt() {
        let helper = write_temp_helper("helper.bin", b"verified-os-approval-helper-v1");
        let digest = sha256_file_hex(&helper).unwrap();

        let mut gate = ApprovalGate::new(digest);
        let challenge = gate
            .issue_challenge("delete_workspace_file", "sha256:abc123")
            .unwrap();
        let checker = SequenceLockChecker::new(vec![true, true]);
        let transport = StubPipeTransport::new(HelperOutcome::Approved);

        let receipt = gate
            .run_probe(&helper, &challenge, &checker, &transport)
            .expect("valid probe must succeed");

        assert_eq!(receipt.nonce, challenge.nonce);
        assert!(receipt.os_verified);

        // Replaying the same single-use challenge must fail.
        let replay_checker = SequenceLockChecker::new(vec![true, true]);
        let replay_err = gate
            .run_probe(&helper, &challenge, &replay_checker, &transport)
            .expect_err("replayed nonce must be rejected");
        assert_eq!(replay_err, ApprovalError::ReplayNonceRejected);

        let _ = fs::remove_file(&helper);
    }

    #[test]
    fn unissued_challenge_is_rejected_by_verify_receipt_and_run_probe() {
        let helper = write_temp_helper("unissued.bin", b"verified-helper");
        let digest = sha256_file_hex(&helper).unwrap();
        let mut gate = ApprovalGate::new(digest);

        let fabricated = ApprovalChallenge {
            action: "approve_action".to_string(),
            target_hash: "sha256:forged".to_string(),
            nonce: generate_nonce(),
        };
        let response = HelperPipeResponse {
            action: fabricated.action.clone(),
            target_hash: fabricated.target_hash.clone(),
            nonce: fabricated.nonce.clone(),
            outcome: HelperOutcome::Approved,
        };
        let checker = SequenceLockChecker::new(vec![true, true]);
        assert_eq!(
            gate.verify_receipt(&fabricated, &response, &checker),
            Err(ApprovalError::UnissuedChallenge)
        );

        let transport = StubPipeTransport::new(HelperOutcome::Approved);
        assert_eq!(
            gate.run_probe(&helper, &fabricated, &checker, &transport),
            Err(ApprovalError::UnissuedChallenge)
        );
        assert!(!transport.called.get());

        let _ = fs::remove_file(&helper);
    }

    #[test]
    fn cancelled_and_denied_challenges_are_burned_and_cannot_be_replayed() {
        let helper = write_temp_helper("burn.bin", b"verified-helper");
        let digest = sha256_file_hex(&helper).unwrap();
        let mut gate = ApprovalGate::new(digest);

        // Cancelled outcome burns the challenge.
        let cancelled_challenge = gate
            .issue_challenge("delete_workspace_file", "sha256:cancel1")
            .unwrap();
        let checker = SequenceLockChecker::new(vec![true, true]);
        let cancel_transport = StubPipeTransport::new(HelperOutcome::Cancelled);
        assert_eq!(
            gate.run_probe(&helper, &cancelled_challenge, &checker, &cancel_transport),
            Err(ApprovalError::UserCancelled)
        );

        let approve_transport = StubPipeTransport::new(HelperOutcome::Approved);
        let replay_checker = SequenceLockChecker::new(vec![true, true]);
        assert_eq!(
            gate.run_probe(
                &helper,
                &cancelled_challenge,
                &replay_checker,
                &approve_transport
            ),
            Err(ApprovalError::ReplayNonceRejected)
        );

        // Denied outcome also burns the challenge.
        let denied_challenge = gate
            .issue_challenge("approve_connector", "sha256:deny1")
            .unwrap();
        let deny_checker = SequenceLockChecker::new(vec![true, true]);
        let deny_transport = StubPipeTransport::new(HelperOutcome::Denied);
        assert_eq!(
            gate.run_probe(&helper, &denied_challenge, &deny_checker, &deny_transport),
            Err(ApprovalError::UserDenied)
        );

        let replay_checker_2 = SequenceLockChecker::new(vec![true, true]);
        assert_eq!(
            gate.run_probe(
                &helper,
                &denied_challenge,
                &replay_checker_2,
                &approve_transport
            ),
            Err(ApprovalError::ReplayNonceRejected)
        );

        let _ = fs::remove_file(&helper);
    }

    #[test]
    fn tampered_helper_binary_is_rejected_before_spawning() {
        let helper = write_temp_helper("tampered.bin", b"tampered-binary-bytes");
        let expected_digest = hex::encode(Sha256::digest(b"original-binary-bytes"));

        let mut gate = ApprovalGate::new(expected_digest);
        let challenge = gate
            .issue_challenge("approve_connector", "sha256:def456")
            .unwrap();
        let checker = SequenceLockChecker::new(vec![true, true]);
        let transport = StubPipeTransport::new(HelperOutcome::Approved);

        let err = gate
            .run_probe(&helper, &challenge, &checker, &transport)
            .expect_err("tampered helper must fail");

        assert_eq!(err, ApprovalError::HelperDigestMismatch);
        assert!(!transport.called.get());
        let _ = fs::remove_file(&helper);
    }

    #[test]
    fn locked_session_before_or_after_prompt_is_rejected_and_burns_challenge() {
        let helper = write_temp_helper("session.bin", b"verified-helper");
        let digest = sha256_file_hex(&helper).unwrap();
        let mut gate = ApprovalGate::new(digest);
        let transport = StubPipeTransport::new(HelperOutcome::Approved);

        let ch_before = gate
            .issue_challenge("approve_action", "sha256:111")
            .unwrap();
        let locked_before = SequenceLockChecker::new(vec![false, true]);
        assert_eq!(
            gate.run_probe(&helper, &ch_before, &locked_before, &transport),
            Err(ApprovalError::SessionLockedBeforePrompt)
        );
        // Burned challenge cannot be replayed after unlocking.
        let unlocked = SequenceLockChecker::new(vec![true, true]);
        assert_eq!(
            gate.run_probe(&helper, &ch_before, &unlocked, &transport),
            Err(ApprovalError::ReplayNonceRejected)
        );

        let ch_after = gate
            .issue_challenge("approve_action", "sha256:222")
            .unwrap();
        let locked_after = SequenceLockChecker::new(vec![true, false]);
        assert_eq!(
            gate.run_probe(&helper, &ch_after, &locked_after, &transport),
            Err(ApprovalError::SessionLockedAfterPrompt)
        );
        let unlocked_2 = SequenceLockChecker::new(vec![true, true]);
        assert_eq!(
            gate.run_probe(&helper, &ch_after, &unlocked_2, &transport),
            Err(ApprovalError::ReplayNonceRejected)
        );

        let _ = fs::remove_file(&helper);
    }

    #[test]
    fn process_reading_engine_auth_secret_cannot_forge_pipe_response() {
        let verified_helper = write_temp_helper("verified.bin", b"signed-os-helper-binary");
        let verified_digest = sha256_file_hex(&verified_helper).unwrap();

        // A rogue process that reads engine_auth_secret tries to substitute a fake helper
        // binary or submit an unissued challenge. Neither succeeds because the gate never
        // trusts engine_auth_secret and verifies the helper binary digest before opening
        // a private anonymous stdin/stdout pipe.
        let rogue_helper = write_temp_helper(
            "rogue.bin",
            b"rogue-process-holding-engine_auth_secret-trying-to-approve",
        );

        let mut gate = ApprovalGate::new(verified_digest);
        let challenge = gate
            .issue_challenge("send_external_email", "sha256:payload999")
            .unwrap();
        let checker = SequenceLockChecker::new(vec![true, true]);
        let transport = StubPipeTransport::new(HelperOutcome::Approved);

        assert_eq!(
            gate.run_probe(&rogue_helper, &challenge, &checker, &transport),
            Err(ApprovalError::HelperDigestMismatch)
        );
        assert!(!transport.called.get());

        let _ = fs::remove_file(&verified_helper);
        let _ = fs::remove_file(&rogue_helper);
    }

    #[cfg(unix)]
    #[test]
    fn stdio_pipe_transport_exchanges_json_over_private_anonymous_pipe() {
        use std::os::unix::fs::PermissionsExt;

        let script = concat!(
            "#!/bin/sh\n",
            "if [ \"$1\" != \"--approve\" ]; then exit 9; fi\n",
            "python3 -c 'import json, sys; ",
            "ch = json.load(sys.stdin); ",
            "print(json.dumps({\"action\": ch[\"action\"], \"target_hash\": ch[\"target_hash\"], \"nonce\": ch[\"nonce\"], \"outcome\": \"approved\"}))'\n"
        );
        let helper = write_temp_helper("pipe-helper.sh", script.as_bytes());
        let mut perms = fs::metadata(&helper).unwrap().permissions();
        perms.set_mode(0o700);
        fs::set_permissions(&helper, perms).unwrap();

        let digest = sha256_file_hex(&helper).unwrap();
        let mut gate = ApprovalGate::new(digest);
        let challenge = gate
            .issue_challenge("approve_connector", "sha256:pipe-ok")
            .unwrap();
        let checker = SequenceLockChecker::new(vec![true, true]);

        let receipt = gate
            .run_probe(&helper, &challenge, &checker, &StdioPipeTransport)
            .expect("private anonymous pipe roundtrip must succeed");
        assert_eq!(receipt.action, "approve_connector");
        assert_eq!(receipt.target_hash, "sha256:pipe-ok");
        assert_eq!(receipt.nonce, challenge.nonce);
        assert!(receipt.os_verified);

        let _ = fs::remove_file(&helper);
    }

    #[derive(Deserialize)]
    struct ValidVectorFixture {
        challenge: ApprovalChallenge,
        response: HelperPipeResponse,
    }

    #[derive(Deserialize)]
    struct TamperedVectorFixture {
        name: String,
        challenge: ApprovalChallenge,
        response: HelperPipeResponse,
        expected_error: String,
    }

    #[derive(Deserialize)]
    struct PlatformDeviceVectorFixture {
        platform: String,
        device_id: String,
        actor: String,
        platform_label: String,
    }

    #[derive(Deserialize)]
    struct OwnerApprovalVectorsFixture {
        schema_version: u32,
        valid_vector: ValidVectorFixture,
        tampered_vectors: Vec<TamperedVectorFixture>,
        platform_device_vectors: Vec<PlatformDeviceVectorFixture>,
    }

    #[test]
    fn shared_owner_approval_vectors_contract_passes() {
        let raw = include_str!("../../../tests/desktop_contracts/owner_approval_vectors.json");
        let fixture: OwnerApprovalVectorsFixture =
            serde_json::from_str(raw).expect("parse owner_approval_vectors.json");
        assert_eq!(fixture.schema_version, 1);

        let mut gate = ApprovalGate::new("0".repeat(64));

        // 1. Valid vector produces verified receipt and burns nonce.
        gate.issued_challenges.insert(
            fixture.valid_vector.challenge.nonce.clone(),
            fixture.valid_vector.challenge.clone(),
        );
        let checker = SequenceLockChecker::new(vec![true]);
        let receipt = gate
            .verify_receipt(
                &fixture.valid_vector.challenge,
                &fixture.valid_vector.response,
                &checker,
            )
            .expect("valid vector must verify");
        assert_eq!(receipt.action, fixture.valid_vector.challenge.action);
        assert_eq!(
            receipt.target_hash,
            fixture.valid_vector.challenge.target_hash
        );
        assert_eq!(receipt.nonce, fixture.valid_vector.challenge.nonce);
        assert!(receipt.os_verified);

        // 2. All 5 tampered vectors are rejected with the expected error.
        assert_eq!(fixture.tampered_vectors.len(), 5);
        for vec_item in &fixture.tampered_vectors {
            gate.issued_challenges.insert(
                vec_item.challenge.nonce.clone(),
                vec_item.challenge.clone(),
            );
            let unlocked = SequenceLockChecker::new(vec![true]);
            let err = gate
                .verify_receipt(&vec_item.challenge, &vec_item.response, &unlocked)
                .expect_err(&format!("tampered vector '{}' must fail", vec_item.name));
            let expected = match vec_item.expected_error.as_str() {
                "binding_mismatch" => ApprovalError::ReceiptBindingMismatch,
                "denied" => ApprovalError::UserDenied,
                "cancelled" => ApprovalError::UserCancelled,
                other => panic!("unexpected expected_error '{other}'"),
            };
            assert_eq!(
                err, expected,
                "tampered vector '{}' returned wrong error",
                vec_item.name
            );
        }

        // 3. Platform device metadata covers darwin, win32, and linux.
        assert_eq!(fixture.platform_device_vectors.len(), 3);
        let expected_platforms = [
            ("darwin", "local_mac", "Mac owner", "Mac"),
            ("win32", "local_windows", "Windows owner", "Windows"),
            ("linux", "local_linux", "Linux owner", "Linux"),
        ];
        for (idx, (plat, dev, actor, label)) in expected_platforms.iter().enumerate() {
            let entry = &fixture.platform_device_vectors[idx];
            assert_eq!(entry.platform, *plat);
            assert_eq!(entry.device_id, *dev);
            assert_eq!(entry.actor, *actor);
            assert_eq!(entry.platform_label, *label);
        }
    }

    #[cfg(unix)]
    #[test]
    fn stdio_pipe_transport_kills_hung_helper_on_timeout() {
        use std::os::unix::fs::PermissionsExt;

        let script = "#!/bin/sh\nsleep 10\n";
        let helper = write_temp_helper("hung-helper.sh", script.as_bytes());
        let mut perms = fs::metadata(&helper).unwrap().permissions();
        perms.set_mode(0o700);
        fs::set_permissions(&helper, perms).unwrap();

        let challenge = ApprovalChallenge {
            action: "secret.save".to_string(),
            target_hash: "sha256:timeout".to_string(),
            nonce: "nonce-timeout-test".to_string(),
        };
        let err = StdioPipeTransport::invoke_with_timeout(
            &helper,
            &challenge,
            Duration::from_millis(100),
        )
        .expect_err("hung helper must time out");
        match err {
            ApprovalError::HelperExecutionFailed(msg) => {
                assert!(msg.contains("timed out"), "unexpected error message: {msg}");
            }
            other => panic!("expected HelperExecutionFailed, got {other:?}"),
        }

        let _ = fs::remove_file(&helper);
    }

    #[cfg(unix)]
    #[test]
    fn stdio_pipe_transport_parses_json_for_exit_codes_1_and_2_and_rejects_3() {
        use std::os::unix::fs::PermissionsExt;

        let make_script = |outcome: &str, code: u8| {
            format!(
                "#!/bin/sh\nif [ \"$1\" != \"--approve\" ]; then exit 9; fi\n\
                 python3 -c 'import json, sys; ch = json.load(sys.stdin); \
                 print(json.dumps({{\"action\": ch[\"action\"], \"target_hash\": ch[\"target_hash\"], \"nonce\": ch[\"nonce\"], \"outcome\": \"{outcome}\"}}))'\n\
                 exit {code}\n"
            )
        };

        // Exit code 1 with cancelled JSON -> UserCancelled
        let cancel_helper = write_temp_helper("cancel.sh", make_script("cancelled", 1).as_bytes());
        let mut perms = fs::metadata(&cancel_helper).unwrap().permissions();
        perms.set_mode(0o700);
        fs::set_permissions(&cancel_helper, perms).unwrap();
        let cancel_digest = sha256_file_hex(&cancel_helper).unwrap();
        let mut gate = ApprovalGate::new(cancel_digest);
        let ch = gate.issue_challenge("secret.save", "sha256:c1").unwrap();
        let checker = SequenceLockChecker::new(vec![true, true]);
        assert_eq!(
            gate.run_probe(&cancel_helper, &ch, &checker, &StdioPipeTransport),
            Err(ApprovalError::UserCancelled)
        );
        let _ = fs::remove_file(&cancel_helper);

        // Exit code 2 (locked) with denied JSON -> parsed cleanly as UserDenied
        let locked_helper = write_temp_helper("locked.sh", make_script("denied", 2).as_bytes());
        let mut perms2 = fs::metadata(&locked_helper).unwrap().permissions();
        perms2.set_mode(0o700);
        fs::set_permissions(&locked_helper, perms2).unwrap();
        let locked_digest = sha256_file_hex(&locked_helper).unwrap();
        let mut gate2 = ApprovalGate::new(locked_digest);
        let ch2 = gate2.issue_challenge("secret.save", "sha256:c2").unwrap();
        let checker2 = SequenceLockChecker::new(vec![true, true]);
        assert_eq!(
            gate2.run_probe(&locked_helper, &ch2, &checker2, &StdioPipeTransport),
            Err(ApprovalError::UserDenied)
        );
        let _ = fs::remove_file(&locked_helper);

        // Exit code 3 (unsupported) -> HelperExecutionFailed
        let unsup_helper = write_temp_helper("unsup.sh", make_script("denied", 3).as_bytes());
        let mut perms3 = fs::metadata(&unsup_helper).unwrap().permissions();
        perms3.set_mode(0o700);
        fs::set_permissions(&unsup_helper, perms3).unwrap();
        let unsup_digest = sha256_file_hex(&unsup_helper).unwrap();
        let mut gate3 = ApprovalGate::new(unsup_digest);
        let ch3 = gate3.issue_challenge("secret.save", "sha256:c3").unwrap();
        let checker3 = SequenceLockChecker::new(vec![true, true]);
        match gate3.run_probe(&unsup_helper, &ch3, &checker3, &StdioPipeTransport) {
            Err(ApprovalError::HelperExecutionFailed(msg)) => {
                assert!(msg.contains("exited with status"), "unexpected msg: {msg}");
            }
            other => panic!("expected HelperExecutionFailed, got {other:?}"),
        }
        let _ = fs::remove_file(&unsup_helper);
    }
}
