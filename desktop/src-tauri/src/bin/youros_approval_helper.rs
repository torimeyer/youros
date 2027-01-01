use serde::{Deserialize, Serialize};
use std::io::{self, Read};
use std::process::ExitCode;

const EXIT_OK: u8 = 0;
const EXIT_DENIED_OR_CANCELLED: u8 = 1;
const EXIT_LOCKED: u8 = 2;
const EXIT_UNSUPPORTED: u8 = 3;

#[derive(Debug, Clone, Serialize, Deserialize)]
struct SessionCheckOutput {
    unlocked: bool,
    supported: bool,
    reason: String,
}

#[derive(Debug, Clone, Deserialize)]
struct ApprovalChallengeInput {
    action: String,
    target_hash: String,
    nonce: String,
    #[serde(default)]
    display_reason: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
struct ApprovalResponseOutput {
    action: String,
    target_hash: String,
    nonce: String,
    outcome: &'static str,
}

#[allow(dead_code)]
enum PromptOutcome {
    Approved,
    Denied,
    Cancelled,
    Unsupported(String),
}

fn emit_json<T: Serialize>(value: &T) {
    if let Ok(text) = serde_json::to_string(value) {
        println!("{text}");
    }
}

fn run_check_session() -> ExitCode {
    let status = platform::check_session();
    emit_json(&status);
    if !status.supported {
        ExitCode::from(EXIT_UNSUPPORTED)
    } else if !status.unlocked {
        ExitCode::from(EXIT_LOCKED)
    } else {
        ExitCode::from(EXIT_OK)
    }
}

fn run_approve() -> ExitCode {
    let mut raw = String::new();
    if io::stdin().read_to_string(&mut raw).is_err() {
        eprintln!("Failed to read approval challenge from stdin.");
        return ExitCode::from(EXIT_DENIED_OR_CANCELLED);
    }

    let challenge: ApprovalChallengeInput = match serde_json::from_str(&raw) {
        Ok(parsed) => parsed,
        Err(err) => {
            eprintln!("Invalid approval challenge JSON: {err}");
            return ExitCode::from(EXIT_DENIED_OR_CANCELLED);
        }
    };

    if challenge.action.trim().is_empty()
        || challenge.target_hash.trim().is_empty()
        || challenge.nonce.trim().is_empty()
    {
        eprintln!("Approval challenge must include non-empty action, target_hash, and nonce.");
        return ExitCode::from(EXIT_DENIED_OR_CANCELLED);
    }

    // 1. Check active unlocked console BEFORE prompting.
    let before = platform::check_session();
    if !before.supported {
        emit_json(&ApprovalResponseOutput {
            action: challenge.action,
            target_hash: challenge.target_hash,
            nonce: challenge.nonce,
            outcome: "denied",
        });
        return ExitCode::from(EXIT_UNSUPPORTED);
    }
    if !before.unlocked {
        emit_json(&ApprovalResponseOutput {
            action: challenge.action,
            target_hash: challenge.target_hash,
            nonce: challenge.nonce,
            outcome: "denied",
        });
        return ExitCode::from(EXIT_LOCKED);
    }

    // 2. Prompt the desktop owner via OS-native authentication.
    let reason = challenge
        .display_reason
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("Approve this protected yourOS owner action.");

    let prompt_result = platform::prompt_owner(reason, &challenge.nonce);

    // 3. Re-check active unlocked console AFTER prompting.
    let after = platform::check_session();
    if !after.supported {
        emit_json(&ApprovalResponseOutput {
            action: challenge.action,
            target_hash: challenge.target_hash,
            nonce: challenge.nonce,
            outcome: "denied",
        });
        return ExitCode::from(EXIT_UNSUPPORTED);
    }
    if !after.unlocked {
        emit_json(&ApprovalResponseOutput {
            action: challenge.action,
            target_hash: challenge.target_hash,
            nonce: challenge.nonce,
            outcome: "denied",
        });
        return ExitCode::from(EXIT_LOCKED);
    }

    match prompt_result {
        PromptOutcome::Approved => {
            emit_json(&ApprovalResponseOutput {
                action: challenge.action,
                target_hash: challenge.target_hash,
                nonce: challenge.nonce,
                outcome: "approved",
            });
            ExitCode::from(EXIT_OK)
        }
        PromptOutcome::Cancelled => {
            emit_json(&ApprovalResponseOutput {
                action: challenge.action,
                target_hash: challenge.target_hash,
                nonce: challenge.nonce,
                outcome: "cancelled",
            });
            ExitCode::from(EXIT_DENIED_OR_CANCELLED)
        }
        PromptOutcome::Denied => {
            emit_json(&ApprovalResponseOutput {
                action: challenge.action,
                target_hash: challenge.target_hash,
                nonce: challenge.nonce,
                outcome: "denied",
            });
            ExitCode::from(EXIT_DENIED_OR_CANCELLED)
        }
        PromptOutcome::Unsupported(reason) => {
            eprintln!("Owner approval unsupported: {reason}");
            emit_json(&ApprovalResponseOutput {
                action: challenge.action,
                target_hash: challenge.target_hash,
                nonce: challenge.nonce,
                outcome: "denied",
            });
            ExitCode::from(EXIT_UNSUPPORTED)
        }
    }
}

fn main() -> ExitCode {
    let mut args = std::env::args().skip(1);
    match args.next().as_deref() {
        Some("--check-session") if args.next().is_none() => run_check_session(),
        Some("--approve") if args.next().is_none() => run_approve(),
        _ => {
            eprintln!("Usage: youros-approval-helper [--check-session | --approve]");
            ExitCode::from(EXIT_UNSUPPORTED)
        }
    }
}

#[cfg(target_os = "macos")]
mod platform {
    use super::{PromptOutcome, SessionCheckOutput};

    pub fn check_session() -> SessionCheckOutput {
        SessionCheckOutput {
            unlocked: false,
            supported: false,
            reason: "use_native_darwin_local_auth".to_string(),
        }
    }

    pub fn prompt_owner(_display_reason: &str, _nonce: &str) -> PromptOutcome {
        PromptOutcome::Unsupported("use_native_darwin_local_auth".to_string())
    }
}

#[cfg(target_os = "linux")]
mod platform {
    use super::{PromptOutcome, SessionCheckOutput};
    use std::fs;
    use std::os::unix::fs::MetadataExt;
    use std::path::Path;
    use std::process::Command;

    const POLKIT_POLICY_PATH: &str = "/usr/share/polkit-1/actions/com.youros.desktop.policy";
    const POLKIT_ACTION_ID: &str = "com.youros.desktop.owner-approval";
    const LOGINCTL_CANDIDATES: &[&str] = &["/usr/bin/loginctl", "/bin/loginctl"];
    const GDBUS_CANDIDATES: &[&str] = &["/usr/bin/gdbus", "/bin/gdbus"];

    fn current_uid() -> u32 {
        unsafe { libc::getuid() }
    }

    fn verify_polkit_policy() -> Result<(), &'static str> {
        let sym_meta =
            fs::symlink_metadata(POLKIT_POLICY_PATH).map_err(|_| "polkit_policy_missing")?;
        if sym_meta.file_type().is_symlink() || !sym_meta.file_type().is_file() {
            return Err("polkit_policy_untrusted");
        }
        if sym_meta.uid() != 0 || (sym_meta.mode() & 0o022) != 0 {
            return Err("polkit_policy_untrusted");
        }
        let xml = fs::read_to_string(POLKIT_POLICY_PATH).map_err(|_| "polkit_policy_unreadable")?;
        let has_active = xml.contains("<allow_active>auth_self</allow_active>");
        let has_inactive = xml.contains("<allow_inactive>no</allow_inactive>");
        let has_any = xml.contains("<allow_any>no</allow_any>");
        let has_keep = xml.contains("auth_self_keep");
        if !has_active || !has_inactive || !has_any || has_keep {
            return Err("polkit_policy_invalid");
        }
        Ok(())
    }

    fn resolve_system_binary(candidates: &[&'static str]) -> Option<&'static str> {
        for &candidate in candidates {
            let path = Path::new(candidate);
            let Ok(sym_meta) = fs::symlink_metadata(path) else {
                continue;
            };
            if sym_meta.file_type().is_symlink() && sym_meta.uid() != 0 {
                continue;
            }
            let Ok(meta) = fs::metadata(path) else {
                continue;
            };
            if !meta.is_file() {
                continue;
            }
            if meta.uid() != 0 || (meta.mode() & 0o022) != 0 || (meta.mode() & 0o111) == 0 {
                continue;
            }
            return Some(candidate);
        }
        None
    }

    fn polkit_authority_reachable(gdbus_path: &str) -> bool {
        match Command::new(gdbus_path)
            .args([
                "introspect",
                "--system",
                "--dest",
                "org.freedesktop.PolicyKit1",
                "--object-path",
                "/org/freedesktop/PolicyKit1/Authority",
            ])
            .output()
        {
            Ok(out) => out.status.success(),
            Err(_) => false,
        }
    }

    fn build_cancellation_id(nonce: &str, pid: u32) -> String {
        let safe_nonce: String = nonce
            .chars()
            .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
            .take(64)
            .collect();
        if safe_nonce.is_empty() {
            format!("youros-pid-{pid}")
        } else {
            format!("youros-{safe_nonce}")
        }
    }

    fn process_start_time_ticks() -> Option<u64> {
        let stat_text = fs::read_to_string("/proc/self/stat").ok()?;
        let rparen = stat_text.rfind(')')?;
        let after_comm = stat_text.get(rparen + 2..)?;
        // Field 22 in /proc/self/stat is starttime; index 0 after comm is field 3 (state),
        // so field 22 is index 19.
        after_comm.split_whitespace().nth(19)?.parse::<u64>().ok()
    }

    fn session_is_active_unlocked_graphical(loginctl_path: &str, session_id: &str) -> bool {
        let output = match Command::new(loginctl_path)
            .args([
                "show-session",
                session_id,
                "-p",
                "Type",
                "-p",
                "State",
                "-p",
                "Active",
                "-p",
                "LockedHint",
                "-p",
                "Remote",
            ])
            .output()
        {
            Ok(out) if out.status.success() => out,
            _ => return false,
        };

        let text = String::from_utf8_lossy(&output.stdout);
        let mut session_type = "";
        let mut state = "";
        let mut active = "";
        let mut locked_hint = "";
        let mut remote = "";

        for line in text.lines() {
            if let Some((key, val)) = line.split_once('=') {
                let val = val.trim();
                match key.trim() {
                    "Type" => session_type = val,
                    "State" => state = val,
                    "Active" => active = val,
                    "LockedHint" => locked_hint = val,
                    "Remote" => remote = val,
                    _ => {}
                }
            }
        }

        let is_graphical = session_type == "x11" || session_type == "wayland";
        let is_active = active == "yes" && state == "active";
        let is_unlocked = locked_hint == "no";
        let is_local = remote == "no";

        is_graphical && is_active && is_unlocked && is_local
    }

    pub fn check_session() -> SessionCheckOutput {
        if let Err(reason) = verify_polkit_policy() {
            return SessionCheckOutput {
                unlocked: false,
                supported: false,
                reason: reason.to_string(),
            };
        }

        let Some(loginctl_path) = resolve_system_binary(LOGINCTL_CANDIDATES) else {
            return SessionCheckOutput {
                unlocked: false,
                supported: false,
                reason: "loginctl_unavailable".to_string(),
            };
        };

        let Some(gdbus_path) = resolve_system_binary(GDBUS_CANDIDATES) else {
            return SessionCheckOutput {
                unlocked: false,
                supported: false,
                reason: "gdbus_unavailable".to_string(),
            };
        };

        if !polkit_authority_reachable(gdbus_path) {
            return SessionCheckOutput {
                unlocked: false,
                supported: false,
                reason: "polkit_authority_unavailable".to_string(),
            };
        }

        let list_out = match Command::new(loginctl_path)
            .args(["list-sessions", "--no-legend", "--no-pager"])
            .output()
        {
            Ok(out) if out.status.success() => out,
            _ => {
                return SessionCheckOutput {
                    unlocked: false,
                    supported: false,
                    reason: "loginctl_unavailable".to_string(),
                };
            }
        };

        let my_uid = current_uid();
        let stdout = String::from_utf8_lossy(&list_out.stdout);
        for line in stdout.lines() {
            let mut cols = line.split_whitespace();
            let Some(session_id) = cols.next() else {
                continue;
            };
            let Some(uid_str) = cols.next() else {
                continue;
            };
            if uid_str.parse::<u32>().ok() != Some(my_uid) {
                continue;
            }
            if session_is_active_unlocked_graphical(loginctl_path, session_id) {
                return SessionCheckOutput {
                    unlocked: true,
                    supported: true,
                    reason: "active_graphical_session".to_string(),
                };
            }
        }

        SessionCheckOutput {
            unlocked: false,
            supported: true,
            reason: "session_locked_or_inactive".to_string(),
        }
    }

    pub fn prompt_owner(_display_reason: &str, nonce: &str) -> PromptOutcome {
        if let Err(reason) = verify_polkit_policy() {
            return PromptOutcome::Unsupported(reason.to_string());
        }

        let Some(gdbus_path) = resolve_system_binary(GDBUS_CANDIDATES) else {
            return PromptOutcome::Unsupported("gdbus_unavailable".to_string());
        };

        let pid = std::process::id();
        let uid = current_uid() as i32;
        let Some(start_time) = process_start_time_ticks() else {
            return PromptOutcome::Unsupported("proc_stat_unavailable".to_string());
        };

        let subject = format!(
            "('unix-process', {{'pid': <uint32 {pid}>, 'start-time': <uint64 {start_time}>, 'uid': <int32 {uid}>}})"
        );
        // Polkit rejects non-empty details dictionaries from unprivileged callers
        // (polkitbackendinteractiveauthority.c -> NotAuthorized). Keep details empty
        // so the root-owned policy message is presented to the current owner.
        let details = "{}";
        let cancellation_id = build_cancellation_id(nonce, pid);

        let mut child = match Command::new(&gdbus_path)
            .args([
                "call",
                "--system",
                "--dest",
                "org.freedesktop.PolicyKit1",
                "--object-path",
                "/org/freedesktop/PolicyKit1/Authority",
                "--method",
                "org.freedesktop.PolicyKit1.Authority.CheckAuthorization",
                &subject,
                POLKIT_ACTION_ID,
                details,
                "1",
                &cancellation_id,
            ])
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::piped())
            .spawn()
        {
            Ok(child) => child,
            Err(_) => {
                return PromptOutcome::Unsupported("gdbus_unavailable".to_string());
            }
        };

        // Wait up to 18s (below Python's 20s hard kill) so we can cancel the Polkit
        // prompt cleanly via CancelCheckAuthorization instead of leaving a dialog open.
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(18);
        let exited = loop {
            match child.try_wait() {
                Ok(Some(_status)) => break true,
                Ok(None) => {
                    if std::time::Instant::now() >= deadline {
                        let _ = Command::new(&gdbus_path)
                            .args([
                                "call",
                                "--system",
                                "--dest",
                                "org.freedesktop.PolicyKit1",
                                "--object-path",
                                "/org/freedesktop/PolicyKit1/Authority",
                                "--method",
                                "org.freedesktop.PolicyKit1.Authority.CancelCheckAuthorization",
                                &cancellation_id,
                            ])
                            .output();
                        let _ = child.kill();
                        let _ = child.wait();
                        break false;
                    }
                    std::thread::sleep(std::time::Duration::from_millis(50));
                }
                Err(_) => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return PromptOutcome::Denied;
                }
            }
        };

        if !exited {
            return PromptOutcome::Cancelled;
        }

        let output = match child.wait_with_output() {
            Ok(out) => out,
            Err(_) => return PromptOutcome::Denied,
        };

        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            if stderr.contains("ServiceUnknown")
                || stderr.contains("NotSupported")
                || stderr.contains("No such file")
            {
                return PromptOutcome::Unsupported("polkit_authority_unavailable".to_string());
            }
            return PromptOutcome::Denied;
        }

        let stdout = String::from_utf8_lossy(&output.stdout);
        let trimmed = stdout.trim();
        if trimmed.starts_with("((true,") {
            PromptOutcome::Approved
        } else if trimmed.starts_with("((false, true,") {
            PromptOutcome::Unsupported("polkit_auth_agent_unavailable".to_string())
        } else if trimmed.contains("'polkit.dismissed': 'true'") {
            PromptOutcome::Cancelled
        } else {
            PromptOutcome::Denied
        }
    }
}

#[cfg(target_os = "windows")]
mod platform {
    use super::{PromptOutcome, SessionCheckOutput};
    use std::ffi::c_void;
    use std::mem;
    use std::ptr;
    use std::sync::atomic::{compiler_fence, Ordering};
    use std::time::{Duration, Instant};
    use windows::core::{factory, w, HSTRING, PCWSTR, PWSTR};
    use windows::Foundation::{AsyncStatus, IAsyncOperation};
    use windows::Security::Credentials::UI::{
        UserConsentVerificationResult, UserConsentVerifier, UserConsentVerifierAvailability,
    };
    use windows::Win32::Foundation::{
        CloseHandle, BOOL, ERROR_CANCELLED, ERROR_INSUFFICIENT_BUFFER, ERROR_SUCCESS, HANDLE,
        HINSTANCE, HWND, LPARAM, LRESULT, WPARAM,
    };
    use windows::Win32::Security::Credentials::{
        CredUIPromptForWindowsCredentialsW, CredUnPackAuthenticationBufferW, CREDUIWIN_GENERIC,
        CREDUI_INFOW, CRED_PACK_FLAGS,
    };
    use windows::Win32::Security::{
        EqualSid, GetTokenInformation, LogonUserW, TokenUser, LOGON32_LOGON_INTERACTIVE,
        LOGON32_PROVIDER_DEFAULT, TOKEN_QUERY, TOKEN_USER,
    };
    use windows::Win32::System::Com::{
        CoInitializeEx, CoTaskMemFree, CoUninitialize, COINIT_APARTMENTTHREADED,
    };
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::System::RemoteDesktop::{
        ProcessIdToSessionId, WTSActive, WTSConnectState, WTSFreeMemory,
        WTSGetActiveConsoleSessionId, WTSQuerySessionInformationW, WTS_CONNECTSTATE_CLASS,
        WTS_CURRENT_SERVER_HANDLE,
    };
    use windows::Win32::System::StationsAndDesktops::{
        CloseDesktop, GetUserObjectInformationW, OpenInputDesktop, DESKTOP_CONTROL_FLAGS,
        DESKTOP_READOBJECTS, UOI_NAME,
    };
    use windows::Win32::System::Threading::{
        GetCurrentProcess, GetCurrentProcessId, OpenProcessToken,
    };
    use windows::Win32::System::WinRT::IUserConsentVerifierInterop;
    use windows::Win32::UI::WindowsAndMessaging::{
        CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW,
        MsgWaitForMultipleObjects, PeekMessageW, RegisterClassW, SetForegroundWindow, ShowWindow,
        TranslateMessage, MSG, PM_REMOVE, QS_ALLINPUT, SW_SHOW, WNDCLASSW, WS_EX_TOOLWINDOW,
        WS_EX_TOPMOST, WS_POPUP,
    };

    const NO_CONSOLE_SESSION: u32 = 0xFFFF_FFFF;
    const PROMPT_TIMEOUT: Duration = Duration::from_secs(20);

    struct TransientOwnerWindow {
        hwnd: HWND,
    }

    impl TransientOwnerWindow {
        fn create() -> Option<Self> {
            unsafe {
                let hmodule = GetModuleHandleW(None).ok()?;
                let hinstance = HINSTANCE(hmodule.0);
                let class_name = w!("YourOSApprovalOwnerWindow");
                let wnd_class = WNDCLASSW {
                    lpfnWndProc: Some(owner_wnd_proc),
                    hInstance: hinstance,
                    lpszClassName: class_name,
                    ..Default::default()
                };
                let _ = RegisterClassW(&wnd_class);

                let hwnd = CreateWindowExW(
                    WS_EX_TOOLWINDOW | WS_EX_TOPMOST,
                    class_name,
                    w!("yourOS Approval"),
                    WS_POPUP,
                    0,
                    0,
                    1,
                    1,
                    None,
                    None,
                    Some(hinstance),
                    None,
                )
                .ok()?;

                let _ = ShowWindow(hwnd, SW_SHOW);
                let _ = SetForegroundWindow(hwnd);
                Some(Self { hwnd })
            }
        }
    }

    impl Drop for TransientOwnerWindow {
        fn drop(&mut self) {
            unsafe {
                let _ = DestroyWindow(self.hwnd);
            }
        }
    }

    unsafe extern "system" fn owner_wnd_proc(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        DefWindowProcW(hwnd, msg, wparam, lparam)
    }

    fn wait_async_with_message_pump<T: windows::core::RuntimeType>(
        op: &IAsyncOperation<T>,
        timeout: Duration,
    ) -> Option<windows::core::Result<T>> {
        let deadline = Instant::now() + timeout;
        loop {
            unsafe {
                let mut msg = MSG::default();
                while PeekMessageW(&mut msg, None, 0, 0, PM_REMOVE).as_bool() {
                    let _ = TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }

            match op.Status() {
                Ok(AsyncStatus::Started) => {}
                Ok(_) => return Some(op.GetResults()),
                Err(err) => return Some(Err(err)),
            }

            let now = Instant::now();
            if now >= deadline {
                let _ = op.Cancel();
                return None;
            }
            let remaining_ms = deadline
                .saturating_duration_since(now)
                .as_millis()
                .min(50) as u32;
            unsafe {
                let _ = MsgWaitForMultipleObjects(None, false, remaining_ms.max(1), QS_ALLINPUT);
            }
        }
    }

    pub fn check_session() -> SessionCheckOutput {
        unsafe {
            let active_session = WTSGetActiveConsoleSessionId();
            if active_session == NO_CONSOLE_SESSION {
                return SessionCheckOutput {
                    unlocked: false,
                    supported: true,
                    reason: "no_active_console_session".to_string(),
                };
            }

            let mut current_session: u32 = NO_CONSOLE_SESSION;
            if ProcessIdToSessionId(GetCurrentProcessId(), &mut current_session).is_err()
                || current_session != active_session
            {
                return SessionCheckOutput {
                    unlocked: false,
                    supported: true,
                    reason: "not_in_active_console_session".to_string(),
                };
            }

            let mut buffer: PWSTR = PWSTR::null();
            let mut bytes_returned: u32 = 0;
            if WTSQuerySessionInformationW(
                Some(WTS_CURRENT_SERVER_HANDLE),
                active_session,
                WTSConnectState,
                &mut buffer,
                &mut bytes_returned,
            )
            .is_err()
            {
                return SessionCheckOutput {
                    unlocked: false,
                    supported: true,
                    reason: "wts_query_failed".to_string(),
                };
            }

            let is_active = if !buffer.is_null()
                && (bytes_returned as usize) >= mem::size_of::<WTS_CONNECTSTATE_CLASS>()
            {
                let state = *(buffer.0 as *const WTS_CONNECTSTATE_CLASS);
                state == WTSActive
            } else {
                false
            };
            if !buffer.is_null() {
                WTSFreeMemory(buffer.0 as *mut c_void);
            }

            if !is_active {
                return SessionCheckOutput {
                    unlocked: false,
                    supported: true,
                    reason: "console_session_not_active".to_string(),
                };
            }

            match OpenInputDesktop(DESKTOP_CONTROL_FLAGS(0), false, DESKTOP_READOBJECTS) {
                Ok(hdesk) => {
                    let mut name_buf = [0u16; 256];
                    let mut needed: u32 = 0;
                    let info_res = GetUserObjectInformationW(
                        HANDLE(hdesk.0),
                        UOI_NAME,
                        Some(name_buf.as_mut_ptr() as *mut c_void),
                        (name_buf.len() * mem::size_of::<u16>()) as u32,
                        Some(&mut needed),
                    );
                    let _ = CloseDesktop(hdesk);
                    if info_res.is_err() {
                        return SessionCheckOutput {
                            unlocked: false,
                            supported: true,
                            reason: "input_desktop_name_unavailable".to_string(),
                        };
                    }
                    let nul_pos = name_buf
                        .iter()
                        .position(|&c| c == 0)
                        .unwrap_or(name_buf.len());
                    let desktop_name = String::from_utf16_lossy(&name_buf[..nul_pos]);
                    if desktop_name.eq_ignore_ascii_case("Default") {
                        SessionCheckOutput {
                            unlocked: true,
                            supported: true,
                            reason: "active_console_unlocked".to_string(),
                        }
                    } else {
                        SessionCheckOutput {
                            unlocked: false,
                            supported: true,
                            reason: format!(
                                "input_desktop_not_default_{}",
                                desktop_name.to_ascii_lowercase()
                            ),
                        }
                    }
                }
                Err(_) => SessionCheckOutput {
                    unlocked: false,
                    supported: true,
                    reason: "input_desktop_locked".to_string(),
                },
            }
        }
    }

    fn token_user_buffer(token: HANDLE) -> Option<Vec<u8>> {
        unsafe {
            let mut required: u32 = 0;
            let _ = GetTokenInformation(token, TokenUser, None, 0, &mut required);
            if required == 0 {
                return None;
            }
            let mut buf = vec![0u8; required as usize];
            GetTokenInformation(
                token,
                TokenUser,
                Some(buf.as_mut_ptr() as *mut c_void),
                required,
                &mut required,
            )
            .ok()?;
            Some(buf)
        }
    }

    fn verify_token_matches_current_owner(logon_token: HANDLE) -> bool {
        unsafe {
            let mut process_token = HANDLE::default();
            if OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut process_token).is_err() {
                return false;
            }

            let matched = (|| {
                let proc_buf = token_user_buffer(process_token)?;
                let logon_buf = token_user_buffer(logon_token)?;
                let proc_user = &*(proc_buf.as_ptr() as *const TOKEN_USER);
                let logon_user = &*(logon_buf.as_ptr() as *const TOKEN_USER);
                Some(EqualSid(proc_user.User.Sid, logon_user.User.Sid).as_bool())
            })()
            .unwrap_or(false);

            let _ = CloseHandle(process_token);
            matched
        }
    }

    fn zero_wide_buffer(buf: &mut [u16]) {
        for slot in buf.iter_mut() {
            unsafe {
                ptr::write_volatile(slot, 0);
            }
        }
    }

    fn prompt_local_account_fallback(hwnd: HWND, display_reason: &str) -> PromptOutcome {
        let mut message_wide: Vec<u16> = display_reason
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect();
        let caption_wide: Vec<u16> = "yourOS Owner Approval"
            .encode_utf16()
            .chain(std::iter::once(0))
            .collect();

        let ui_info = CREDUI_INFOW {
            cbSize: mem::size_of::<CREDUI_INFOW>() as u32,
            hwndParent: hwnd,
            pszMessageText: PCWSTR(message_wide.as_ptr()),
            pszCaptionText: PCWSTR(caption_wide.as_ptr()),
            hbmBanner: Default::default(),
        };

        let mut auth_package: u32 = 0;
        let mut out_auth_buffer: *mut c_void = ptr::null_mut();
        let mut out_auth_buffer_size: u32 = 0;
        let mut save = BOOL(0);

        let cred_status = unsafe {
            CredUIPromptForWindowsCredentialsW(
                Some(&ui_info),
                0,
                &mut auth_package,
                None,
                0,
                &mut out_auth_buffer,
                &mut out_auth_buffer_size,
                Some(&mut save),
                CREDUIWIN_GENERIC,
            )
        };

        if cred_status == ERROR_CANCELLED.0 {
            return PromptOutcome::Cancelled;
        }
        if cred_status != ERROR_SUCCESS.0 || out_auth_buffer.is_null() {
            return PromptOutcome::Unsupported(format!("credui_failed_{cred_status}"));
        }

        let mut user_buf = vec![0u16; 256];
        let mut domain_buf = vec![0u16; 256];
        let mut pass_buf = vec![0u16; 256];
        let mut user_len = user_buf.len() as u32;
        let mut domain_len = domain_buf.len() as u32;
        let mut pass_len = pass_buf.len() as u32;

        let mut unpack_res = unsafe {
            CredUnPackAuthenticationBufferW(
                CRED_PACK_FLAGS(0),
                out_auth_buffer,
                out_auth_buffer_size,
                Some(PWSTR(user_buf.as_mut_ptr())),
                &mut user_len,
                Some(PWSTR(domain_buf.as_mut_ptr())),
                Some(&mut domain_len),
                Some(PWSTR(pass_buf.as_mut_ptr())),
                &mut pass_len,
            )
        };

        if let Err(ref err) = unpack_res {
            if err.code() == ERROR_INSUFFICIENT_BUFFER.to_hresult() {
                zero_wide_buffer(&mut user_buf);
                zero_wide_buffer(&mut domain_buf);
                zero_wide_buffer(&mut pass_buf);
                if (user_len as usize) > user_buf.len() {
                    user_buf.resize(user_len as usize, 0);
                }
                if (domain_len as usize) > domain_buf.len() {
                    domain_buf.resize(domain_len as usize, 0);
                }
                if (pass_len as usize) > pass_buf.len() {
                    pass_buf.resize(pass_len as usize, 0);
                }
                user_len = user_buf.len() as u32;
                domain_len = domain_buf.len() as u32;
                pass_len = pass_buf.len() as u32;
                unpack_res = unsafe {
                    CredUnPackAuthenticationBufferW(
                        CRED_PACK_FLAGS(0),
                        out_auth_buffer,
                        out_auth_buffer_size,
                        Some(PWSTR(user_buf.as_mut_ptr())),
                        &mut user_len,
                        Some(PWSTR(domain_buf.as_mut_ptr())),
                        Some(&mut domain_len),
                        Some(PWSTR(pass_buf.as_mut_ptr())),
                        &mut pass_len,
                    )
                };
            }
        }

        unsafe {
            if out_auth_buffer_size > 0 {
                let bytes = out_auth_buffer as *mut u8;
                for i in 0..(out_auth_buffer_size as usize) {
                    ptr::write_volatile(bytes.add(i), 0);
                }
                compiler_fence(Ordering::SeqCst);
            }
            CoTaskMemFree(Some(out_auth_buffer as *const c_void));
        }

        if unpack_res.is_err() {
            zero_wide_buffer(&mut user_buf);
            zero_wide_buffer(&mut domain_buf);
            zero_wide_buffer(&mut pass_buf);
            zero_wide_buffer(&mut message_wide);
            return PromptOutcome::Denied;
        }

        let mut logon_token = HANDLE::default();
        let local_domain: [u16; 2] = ['.' as u16, 0];
        let user_nul = user_buf
            .iter()
            .position(|&c| c == 0)
            .unwrap_or(user_buf.len());
        let user_has_at = user_buf[..user_nul].contains(&('@' as u16));
        let domain_ptr = if domain_buf.first().copied().unwrap_or(0) == 0 {
            if user_has_at {
                PCWSTR::null()
            } else {
                PCWSTR(local_domain.as_ptr())
            }
        } else {
            PCWSTR(domain_buf.as_ptr())
        };

        let logon_ok = unsafe {
            LogonUserW(
                PCWSTR(user_buf.as_ptr()),
                domain_ptr,
                PCWSTR(pass_buf.as_ptr()),
                LOGON32_LOGON_INTERACTIVE,
                LOGON32_PROVIDER_DEFAULT,
                &mut logon_token,
            )
            .is_ok()
        };

        zero_wide_buffer(&mut user_buf);
        zero_wide_buffer(&mut domain_buf);
        zero_wide_buffer(&mut pass_buf);
        zero_wide_buffer(&mut message_wide);

        if !logon_ok {
            return PromptOutcome::Denied;
        }

        let sid_matches = verify_token_matches_current_owner(logon_token);
        unsafe {
            let _ = CloseHandle(logon_token);
        }

        if sid_matches {
            PromptOutcome::Approved
        } else {
            PromptOutcome::Denied
        }
    }

    pub fn prompt_owner(display_reason: &str, _nonce: &str) -> PromptOutcome {
        let com_init = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED).is_ok() };
        let Some(owner_window) = TransientOwnerWindow::create() else {
            if com_init {
                unsafe { CoUninitialize() };
            }
            return PromptOutcome::Unsupported("owner_hwnd_creation_failed".to_string());
        };

        let availability = UserConsentVerifier::CheckAvailabilityAsync()
            .ok()
            .and_then(|op| wait_async_with_message_pump(&op, PROMPT_TIMEOUT));

        let outcome = match availability {
            Some(Ok(UserConsentVerifierAvailability::Available)) => {
                match factory::<UserConsentVerifier, IUserConsentVerifierInterop>() {
                    Ok(interop) => {
                        let message = HSTRING::from(display_reason);
                        let op_res: windows::core::Result<
                            IAsyncOperation<UserConsentVerificationResult>,
                        > = unsafe {
                            interop.RequestVerificationForWindowAsync(owner_window.hwnd, &message)
                        };
                        match op_res
                            .ok()
                            .and_then(|op| wait_async_with_message_pump(&op, PROMPT_TIMEOUT))
                        {
                            Some(Ok(UserConsentVerificationResult::Verified)) => {
                                PromptOutcome::Approved
                            }
                            Some(Ok(UserConsentVerificationResult::Canceled)) => {
                                PromptOutcome::Cancelled
                            }
                            Some(Ok(UserConsentVerificationResult::NotConfiguredForUser))
                            | Some(Ok(UserConsentVerificationResult::DeviceNotPresent)) => {
                                prompt_local_account_fallback(owner_window.hwnd, display_reason)
                            }
                            Some(Ok(UserConsentVerificationResult::DisabledByPolicy)) => {
                                PromptOutcome::Unsupported(
                                    "windows_hello_disabled_by_policy".to_string(),
                                )
                            }
                            Some(Ok(_)) | Some(Err(_)) | None => PromptOutcome::Denied,
                        }
                    }
                    Err(_) => PromptOutcome::Unsupported(
                        "windows_hello_interop_unavailable".to_string(),
                    ),
                }
            }
            Some(Ok(UserConsentVerifierAvailability::NotConfiguredForUser))
            | Some(Ok(UserConsentVerifierAvailability::DeviceNotPresent)) => {
                prompt_local_account_fallback(owner_window.hwnd, display_reason)
            }
            Some(Ok(UserConsentVerifierAvailability::DisabledByPolicy)) => {
                PromptOutcome::Unsupported("windows_hello_disabled_by_policy".to_string())
            }
            Some(Ok(_)) | Some(Err(_)) | None => {
                PromptOutcome::Unsupported("windows_hello_unavailable".to_string())
            }
        };

        drop(owner_window);
        if com_init {
            unsafe { CoUninitialize() };
        }
        outcome
    }
}

#[cfg(not(any(target_os = "macos", target_os = "linux", target_os = "windows")))]
mod platform {
    use super::{PromptOutcome, SessionCheckOutput};

    pub fn check_session() -> SessionCheckOutput {
        SessionCheckOutput {
            unlocked: false,
            supported: false,
            reason: "unsupported_platform".to_string(),
        }
    }

    pub fn prompt_owner(_display_reason: &str, _nonce: &str) -> PromptOutcome {
        PromptOutcome::Unsupported("unsupported_platform".to_string())
    }
}
