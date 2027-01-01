use crate::engine_auth::generate_nonce;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::fmt;
use std::fs;
use std::io::{Read, Write};
use std::path::Path;
use std::process::{Command, Stdio};
use subtle::ConstantTimeEq;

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

impl ApprovalHelperTransport for StdioPipeTransport {
    fn invoke_over_private_pipe(
        &self,
        helper_path: &Path,
        challenge: &ApprovalChallenge,
    ) -> Result<HelperPipeResponse, ApprovalError> {
        let mut child = Command::new(helper_path)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|err| ApprovalError::HelperExecutionFailed(err.to_string()))?;

        let payload = serde_json::to_vec(challenge)
            .map_err(|err| ApprovalError::HelperExecutionFailed(err.to_string()))?;

        if let Some(mut stdin) = child.stdin.take() {
            stdin
                .write_all(&payload)
                .map_err(|err| ApprovalError::HelperExecutionFailed(err.to_string()))?;
        }

        let mut stdout_bytes = Vec::new();
        if let Some(mut stdout) = child.stdout.take() {
            stdout
                .read_to_end(&mut stdout_bytes)
                .map_err(|err| ApprovalError::HelperExecutionFailed(err.to_string()))?;
        }

        let status = child
            .wait()
            .map_err(|err| ApprovalError::HelperExecutionFailed(err.to_string()))?;
        if !status.success() {
            return Err(ApprovalError::HelperExecutionFailed(format!(
                "helper exited with status {status}"
            )));
        }

        serde_json::from_slice::<HelperPipeResponse>(&stdout_bytes)
            .map_err(|err| ApprovalError::HelperExecutionFailed(format!("invalid pipe JSON: {err}")))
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
}
