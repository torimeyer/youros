pub mod approval_probe;
pub mod bridge_gate;
pub mod diagnostics;
pub mod engine_auth;
pub mod migration;
pub mod notifications;
pub mod runtime_profile;
pub mod supervisor;
pub mod tray;
pub mod updater;

use crate::bridge_gate::{
    classify_webview_navigation, BridgeCommand, BridgeGate, BridgeInvokeRequest, DesktopPlatform,
    FrameContext, NavigationDecision, VerifiedOrigin, ALLOWED_COMMANDS,
};
use crate::diagnostics::{
    build_diagnostic_bundle, scrub_log_text, write_diagnostic_bundle_locally, CliReadinessEntry,
    DiagnosticBundle, DiagnosticExportOptions, DiagnosticMetadata, DIAGNOSTIC_SCHEMA_VERSION,
};
use crate::engine_auth::{
    generate_nonce, is_local_pid_alive, load_pinned_leaf_cert_der, probe_http_verify_challenge,
    probe_https_challenge_response, read_engine_auth_secret, read_engine_owner_record,
    verify_engine_challenge, EngineAuthError, EngineOwnerRecord,
};
use crate::migration::{read_migration_journal, MigrationPhase};
use crate::runtime_profile::{RuntimeIsolationError, RuntimeMode, RuntimeProfile};
use crate::supervisor::clear_intentional_stop_marker;
use crate::tray::{
    focus_or_show_primary_window, is_managed_service_active, setup_tray, should_hide_on_close,
    TrayAvailability,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::env;
use std::io::{ErrorKind, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Manager, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use tauri_plugin_dialog::DialogExt;
use url::Url;

static DIAGNOSTIC_EXPORT_SEQ: AtomicU64 = AtomicU64::new(1);

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

pub struct ShellState {
    pub profile_result: Result<RuntimeProfile, RuntimeIsolationError>,
    pub bridge_gate: Mutex<BridgeGate>,
    pub engine_child: Mutex<Option<Child>>,
    pub tray_supported: AtomicBool,
    pub dev_instance_lock: Mutex<Option<PathBuf>>,
    pub last_diagnostic_preview: Mutex<Option<(String, DiagnosticBundle)>>,
}

impl Drop for ShellState {
    fn drop(&mut self) {
        if let Ok(mut guard) = self.dev_instance_lock.lock() {
            if let Some(lock_path) = guard.take() {
                release_profile_instance_lock(&lock_path);
            }
        }
    }
}

impl ShellState {
    pub fn from_profile_result(
        profile_result: Result<RuntimeProfile, RuntimeIsolationError>,
    ) -> Self {
        Self {
            profile_result,
            bridge_gate: Mutex::new(BridgeGate::new()),
            engine_child: Mutex::new(None),
            tray_supported: AtomicBool::new(false),
            dev_instance_lock: Mutex::new(None),
            last_diagnostic_preview: Mutex::new(None),
        }
    }

    pub fn set_tray_availability(&self, availability: &TrayAvailability) {
        self.tray_supported
            .store(should_hide_on_close(availability), Ordering::SeqCst);
    }

    pub fn is_tray_supported(&self) -> bool {
        self.tray_supported.load(Ordering::SeqCst)
    }

    pub fn from_environment() -> Self {
        let user_home = detect_user_home();
        let env_profile = env::var("YOUROS_RUNTIME_PROFILE").ok();
        let env_dev_mode = env::var("YOUROS_DEV_MODE").ok();
        let env_home = env::var("YOUROS_HOME").ok().map(PathBuf::from);
        let env_port = env::var("YOUROS_PORT")
            .ok()
            .and_then(|raw| raw.trim().parse::<u16>().ok());

        let identifier = if cfg!(debug_assertions) {
            runtime_profile::DEV_BUNDLE_IDENTIFIER
        } else {
            runtime_profile::RELEASE_BUNDLE_IDENTIFIER
        };

        let profile_result = RuntimeProfile::resolve(
            Some(identifier),
            env_profile.as_deref(),
            env_dev_mode.as_deref(),
            env_home.as_deref(),
            env_port,
            &user_home,
        );

        Self::from_profile_result(profile_result)
    }

    pub fn validated_profile(&self) -> Result<&RuntimeProfile, String> {
        self.profile_result
            .as_ref()
            .map_err(|err| format!("Runtime isolation check failed: {err}"))
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BundledEngineLaunchSpec {
    pub executable: PathBuf,
    pub args: Vec<String>,
    pub cwd: PathBuf,
    pub env: Vec<(String, String)>,
    pub windows_no_window: bool,
}

fn resolve_bundled_python(bundle_root: &Path, platform: DesktopPlatform) -> PathBuf {
    let manifest_path = bundle_root.join("bundle-manifest.json");
    if let Ok(raw) = std::fs::read_to_string(&manifest_path) {
        if let Ok(parsed) = serde_json::from_str::<Value>(&raw) {
            if let Some(rel) = parsed.get("python_relpath").and_then(Value::as_str) {
                let candidate = bundle_root.join(rel);
                if candidate.is_file() {
                    return candidate;
                }
            }
        }
    }
    match platform {
        DesktopPlatform::Windows => {
            let pythonw = bundle_root.join("runtime").join("python").join("pythonw.exe");
            if pythonw.is_file() {
                pythonw
            } else {
                bundle_root.join("runtime").join("python").join("python.exe")
            }
        }
        DesktopPlatform::Linux => bundle_root
            .join("runtime")
            .join("python")
            .join("bin")
            .join("python3.13"),
    }
}

pub fn build_bundled_engine_spec(
    bundle_root: &Path,
    profile: &RuntimeProfile,
    platform: DesktopPlatform,
    existing_path: Option<&str>,
    _existing_pythonpath: Option<&str>,
) -> BundledEngineLaunchSpec {
    let executable = resolve_bundled_python(bundle_root, platform);

    let install_method = match platform {
        DesktopPlatform::Windows => "windows_app",
        DesktopPlatform::Linux => "linux_app",
    };

    let path_sep = match platform {
        DesktopPlatform::Windows => ";",
        DesktopPlatform::Linux => ":",
    };

    // Match the exact layout produced by scripts/assemble-desktop-runtime.py
    let api_dir = bundle_root.join("api");
    let dist_dir = bundle_root.join("dist");
    let assets_dir = bundle_root.join("assets");
    let migrations_dir = assets_dir.join("migrations");
    let site_packages_dir = bundle_root.join("runtime").join("site-packages");
    let bin_dir = bundle_root.join("runtime").join("bin");

    let combined_path = prepend_search_path(&bin_dir, existing_path, path_sep);
    // Keep bundled PYTHONPATH clean and isolated from any host Python packages.
    let bundled_pythonpath = format!(
        "{}{}{}",
        api_dir.to_string_lossy(),
        path_sep,
        site_packages_dir.to_string_lossy()
    );
    let port_str = profile.port.to_string();

    let env_vars = vec![
        ("YOUROS_BUNDLE_MODE".to_string(), "1".to_string()),
        (
            "YOUROS_APP_INSTALL_DIR".to_string(),
            bundle_root.to_string_lossy().into_owned(),
        ),
        (
            "YOUROS_INSTALL_METHOD".to_string(),
            install_method.to_string(),
        ),
        (
            "YOUROS_DIST_DIR".to_string(),
            dist_dir.to_string_lossy().into_owned(),
        ),
        (
            "YOUROS_APP_ASSETS_DIR".to_string(),
            assets_dir.to_string_lossy().into_owned(),
        ),
        (
            "YOUROS_MIGRATIONS_DIR".to_string(),
            migrations_dir.to_string_lossy().into_owned(),
        ),
        (
            "YOUROS_BIN_DIR".to_string(),
            bin_dir.to_string_lossy().into_owned(),
        ),
        (
            "YOUROS_HOME".to_string(),
            profile.youros_home.to_string_lossy().into_owned(),
        ),
        (
            "YOUROS_DATA_DIR".to_string(),
            profile.youros_home.to_string_lossy().into_owned(),
        ),
        ("YOUROS_PORT".to_string(), port_str.clone()),
        ("PORT".to_string(), port_str.clone()),
        ("PYTHONPATH".to_string(), bundled_pythonpath),
        ("PYTHONDONTWRITEBYTECODE".to_string(), "1".to_string()),
        ("PYTHONUTF8".to_string(), "1".to_string()),
        ("PYTHONNOUSERSITE".to_string(), "1".to_string()),
        ("PATH".to_string(), combined_path),
    ];

    let run_server = api_dir.join("run_server.py");
    let mut args = Vec::new();
    if platform == DesktopPlatform::Windows {
        args.push("-X".to_string());
        args.push("utf8".to_string());
    }
    args.extend([
        run_server.to_string_lossy().into_owned(),
        "--host".to_string(),
        "127.0.0.1".to_string(),
        "--port".to_string(),
        port_str,
        "--no-access-log".to_string(),
    ]);

    BundledEngineLaunchSpec {
        executable,
        args,
        cwd: api_dir,
        env: env_vars,
        windows_no_window: platform == DesktopPlatform::Windows,
    }
}

fn prepend_search_path(prefix: &Path, existing: Option<&str>, separator: &str) -> String {
    let prefix_str = prefix.to_string_lossy();
    match existing.map(str::trim).filter(|s| !s.is_empty()) {
        Some(rest) => format!("{prefix_str}{separator}{rest}"),
        None => prefix_str.into_owned(),
    }
}

pub fn spawn_bundled_engine(spec: &BundledEngineLaunchSpec) -> Result<Child, String> {
    if !spec.executable.is_file() {
        return Err(format!(
            "Bundled Python runtime was not found at '{}'.",
            spec.executable.display()
        ));
    }

    let mut cmd = Command::new(&spec.executable);
    cmd.args(&spec.args);
    if spec.cwd.is_dir() {
        cmd.current_dir(&spec.cwd);
    }
    for (key, value) in &spec.env {
        cmd.env(key, value);
    }

    #[cfg(target_os = "windows")]
    if spec.windows_no_window {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    cmd.spawn()
        .map_err(|err| format!("Could not launch bundled engine: {err}"))
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct OsBrowserLaunchCommand {
    pub program: &'static str,
    pub args: Vec<String>,
}

/// Build an OS browser launch command without invoking a shell (never cmd.exe).
pub fn browser_launch_command(
    url: &Url,
    platform: DesktopPlatform,
) -> Result<OsBrowserLaunchCommand, String> {
    let scheme = url.scheme().to_ascii_lowercase();
    if scheme != "http" && scheme != "https" && scheme != "mailto" {
        return Err(format!(
            "Refused to open URL with unsupported scheme '{scheme}'."
        ));
    }

    let target = url.as_str().to_string();
    match platform {
        DesktopPlatform::Windows => Ok(OsBrowserLaunchCommand {
            program: "rundll32.exe",
            args: vec!["url.dll,FileProtocolHandler".to_string(), target],
        }),
        DesktopPlatform::Linux => {
            #[cfg(target_os = "macos")]
            {
                Ok(OsBrowserLaunchCommand {
                    program: "open",
                    args: vec![target],
                })
            }
            #[cfg(not(target_os = "macos"))]
            {
                Ok(OsBrowserLaunchCommand {
                    program: "xdg-open",
                    args: vec![target],
                })
            }
        }
    }
}

/// Validate a folder path returned by the native OS folder picker dialog.
pub fn validate_picked_workspace_folder(
    selected: Option<PathBuf>,
    create_if_missing: bool,
) -> Value {
    let Some(path) = selected else {
        return json!({
            "ok": true,
            "cancelled": true,
            "path": Value::Null
        });
    };

    if path.as_os_str().is_empty() || !path.is_absolute() {
        return json!({
            "ok": false,
            "error": "invalid_workspace_folder_path",
            "path": Value::Null
        });
    }

    if path.exists() && !path.is_dir() {
        return json!({
            "ok": false,
            "error": "selected_path_is_not_a_directory",
            "path": Value::Null
        });
    }

    if !path.exists() {
        if create_if_missing {
            if let Err(err) = std::fs::create_dir_all(&path) {
                return json!({
                    "ok": false,
                    "error": format!("could_not_create_folder: {err}"),
                    "path": Value::Null
                });
            }
        } else {
            return json!({
                "ok": false,
                "error": "selected_folder_does_not_exist",
                "path": Value::Null
            });
        }
    }

    json!({
        "ok": true,
        "cancelled": false,
        "path": path.to_string_lossy()
    })
}

fn current_extra_usernames() -> Vec<String> {
    env::var("USER")
        .or_else(|_| env::var("USERNAME"))
        .ok()
        .into_iter()
        .collect()
}

fn detect_cli_entry(binary_name: &str) -> CliReadinessEntry {
    const CLI_DETECT_TIMEOUT: Duration = Duration::from_secs(2);
    let mut cmd = Command::new(binary_name);
    cmd.arg("--version")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = match cmd.spawn() {
        Ok(child) => child,
        Err(_) => {
            return CliReadinessEntry {
                name: binary_name.to_string(),
                installed: false,
                version: None,
            };
        }
    };

    let deadline = Instant::now() + CLI_DETECT_TIMEOUT;
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break Some(status),
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    break None;
                }
                std::thread::sleep(Duration::from_millis(25));
            }
            Err(_) => {
                let _ = child.kill();
                let _ = child.wait();
                break None;
            }
        }
    };

    let Some(exit_status) = status else {
        return CliReadinessEntry {
            name: binary_name.to_string(),
            installed: false,
            version: None,
        };
    };

    if !exit_status.success() {
        return CliReadinessEntry {
            name: binary_name.to_string(),
            installed: false,
            version: None,
        };
    }

    let mut stdout_buf = String::new();
    let mut stderr_buf = String::new();
    if let Some(mut out) = child.stdout.take() {
        let _ = out.read_to_string(&mut stdout_buf);
    }
    if let Some(mut err) = child.stderr.take() {
        let _ = err.read_to_string(&mut stderr_buf);
    }

    let extra_users = current_extra_usernames();
    let extra_refs: Vec<&str> = extra_users.iter().map(String::as_str).collect();
    let version = stdout_buf
        .lines()
        .chain(stderr_buf.lines())
        .map(str::trim)
        .find(|line| !line.is_empty())
        .map(|line| {
            let scrubbed = scrub_log_text(line, &extra_refs);
            scrubbed.chars().take(80).collect::<String>()
        });

    CliReadinessEntry {
        name: binary_name.to_string(),
        installed: true,
        version,
    }
}

pub fn collect_cli_readiness() -> Vec<CliReadinessEntry> {
    ["claude", "codex", "gemini"]
        .iter()
        .map(|name| detect_cli_entry(name))
        .collect()
}

/// Atomically acquire a profile-scoped lock file at `<profile.youros_home>/desktop.lock`
/// for dev builds using `create_new(true)` so simultaneous launches cannot race and dev
/// instances never collide with production's global `com.getyouros.desktop` lock.
pub fn acquire_profile_instance_lock(profile: &RuntimeProfile) -> Result<Option<PathBuf>, String> {
    std::fs::create_dir_all(&profile.youros_home).map_err(|err| {
        format!(
            "Could not create profile home directory '{}': {err}",
            profile.youros_home.display()
        )
    })?;
    let lock_path = profile.youros_home.join("desktop.lock");

    for attempt in 0..2 {
        match std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&lock_path)
        {
            Ok(mut file) => {
                if let Err(err) = writeln!(file, "{}", std::process::id()) {
                    let _ = std::fs::remove_file(&lock_path);
                    return Err(format!(
                        "Could not write profile lock file '{}': {err}",
                        lock_path.display()
                    ));
                }
                return Ok(Some(lock_path));
            }
            Err(err) if err.kind() == ErrorKind::AlreadyExists => {
                if let Ok(raw) = std::fs::read_to_string(&lock_path) {
                    if let Ok(existing_pid) = raw.trim().parse::<u32>() {
                        if existing_pid != std::process::id() && is_local_pid_alive(existing_pid) {
                            return Ok(None);
                        }
                    }
                }
                if attempt == 0 {
                    // Lock belongs to a dead process or was left empty; remove stale lock and retry atomically.
                    let _ = std::fs::remove_file(&lock_path);
                    continue;
                }
                // Another live instance won the atomic create_new race.
                return Ok(None);
            }
            Err(err) => {
                return Err(format!(
                    "Could not create profile lock file '{}': {err}",
                    lock_path.display()
                ));
            }
        }
    }

    Ok(None)
}

pub fn release_profile_instance_lock(lock_path: &Path) {
    let _ = std::fs::remove_file(lock_path);
}

/// Returns `true` only when the live engine owner record explicitly reports `install_method == "terminal"`,
/// preventing false positives for managed `systemd --user` (`linux_app`) or Windows Scheduled Task (`windows_app`) engines.
pub fn is_terminal_engine_owner(owner: &EngineOwnerRecord) -> bool {
    if !is_local_pid_alive(owner.pid) {
        return false;
    }
    owner
        .install_method
        .as_deref()
        .map(|method| method.trim().eq_ignore_ascii_case("terminal"))
        .unwrap_or(false)
}

fn now_unix_seconds_string() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    format!("{secs}")
}

fn now_unix_millis_string() -> String {
    let millis = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    format!("{millis}")
}

pub fn next_diagnostic_export_filename() -> String {
    let ms = now_unix_millis_string();
    let seq = DIAGNOSTIC_EXPORT_SEQ.fetch_add(1, Ordering::Relaxed);
    format!("youros-diagnostics-{ms}-{seq}.json")
}

pub fn resolve_diagnostic_background_mode(
    tray_supported: bool,
    managed_service_active: bool,
    child_process_active: bool,
) -> String {
    if managed_service_active && tray_supported {
        "tray_and_service".to_string()
    } else if managed_service_active {
        "managed_service".to_string()
    } else if child_process_active && tray_supported {
        "tray_and_child_process".to_string()
    } else if child_process_active {
        "child_process".to_string()
    } else if tray_supported {
        "tray_only".to_string()
    } else {
        "window_session".to_string()
    }
}

#[cfg(target_os = "linux")]
fn apply_linux_webkit_env_overrides() {
    // On some Linux GPU/Wayland setups, WebKitGTK DMABUF rendering can fail or show a blank
    // surface. Honor YOUROS_DISABLE_DMABUF=1|true without altering headless CI defaults.
    if env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_some() {
        return;
    }
    if let Ok(raw) = env::var("YOUROS_DISABLE_DMABUF") {
        let normalized = raw.trim().to_ascii_lowercase();
        if normalized == "1" || normalized == "true" || normalized == "yes" {
            env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
        }
    }
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct EngineProbeStatus {
    pub ready: bool,
    pub profile_mode: String,
    pub expected_url: String,
    pub verified_url: Option<String>,
    pub auth_secret_present: bool,
    pub owner_record_present: bool,
    pub instance_id: Option<String>,
    pub pid: Option<u32>,
    pub port: u16,
    pub platform: String,
    pub message: String,
}

fn probe_local_engine_blocking(profile: &RuntimeProfile) -> (EngineProbeStatus, Option<VerifiedOrigin>) {
    let platform = DesktopPlatform::current().as_str().to_string();
    let secret_path = profile.engine_auth_secret_path();
    let owner_path = profile.engine_owner_record_path();
    let auth_secret_present = secret_path.is_file();
    let owner_record_present = owner_path.is_file();
    let expected_url = profile.origin_url(None).to_string();
    let profile_mode = match profile.mode {
        RuntimeMode::Release => "release".to_string(),
        RuntimeMode::Development => "development".to_string(),
    };

    let secret = match read_engine_auth_secret(&secret_path) {
        Ok(value) => value,
        Err(err) => {
            return (
                EngineProbeStatus {
                    ready: false,
                    profile_mode,
                    expected_url,
                    verified_url: None,
                    auth_secret_present,
                    owner_record_present,
                    instance_id: None,
                    pid: None,
                    port: profile.port,
                    platform,
                    message: format!("Engine key is not ready yet: {err}"),
                },
                None,
            );
        }
    };

    let owner = match read_engine_owner_record(&owner_path) {
        Ok(record) => record,
        Err(err) => {
            return (
                EngineProbeStatus {
                    ready: false,
                    profile_mode,
                    expected_url,
                    verified_url: None,
                    auth_secret_present,
                    owner_record_present,
                    instance_id: None,
                    pid: None,
                    port: profile.port,
                    platform,
                    message: format!("Engine owner record is not ready yet: {err}"),
                },
                None,
            );
        }
    };

    let nonce = generate_nonce();
    let wants_https = owner
        .protocol
        .as_deref()
        .map(|proto| proto.trim().eq_ignore_ascii_case("https"))
        .unwrap_or(false);
    let cert_path = profile.youros_home.join("localhost.crt");

    let probe_result = if wants_https {
        if cert_path.is_file() {
            probe_https_challenge_response(profile.port, &cert_path, &nonce, Duration::from_secs(2))
        } else {
            Err(EngineAuthError::TlsConfigError(format!(
                "HTTPS engine requires pinned certificate at '{}'",
                cert_path.display()
            )))
        }
    } else {
        probe_http_verify_challenge(profile.port, &nonce, Duration::from_secs(2))
    };

    let response = match probe_result {
        Ok(resp) => resp,
        Err(err) => {
            return (
                EngineProbeStatus {
                    ready: false,
                    profile_mode,
                    expected_url,
                    verified_url: None,
                    auth_secret_present,
                    owner_record_present,
                    instance_id: Some(owner.instance_id),
                    pid: Some(owner.pid),
                    port: profile.port,
                    platform,
                    message: format!("Local engine did not answer the challenge: {err}"),
                },
                None,
            );
        }
    };

    match verify_engine_challenge(&secret, &owner, &nonce, profile.port, &response, true) {
        Ok(verified) => {
            let verified_url = profile.origin_url(Some(&verified.protocol));
            let origin = VerifiedOrigin::from_url(&verified_url);
            (
                EngineProbeStatus {
                    ready: true,
                    profile_mode,
                    expected_url,
                    verified_url: Some(verified_url.to_string()),
                    auth_secret_present,
                    owner_record_present,
                    instance_id: Some(verified.instance_id),
                    pid: Some(verified.pid),
                    port: verified.port,
                    platform,
                    message: "Local engine ownership is verified and ready to launch.".to_string(),
                },
                origin,
            )
        }
        Err(err) => (
            EngineProbeStatus {
                ready: false,
                profile_mode,
                expected_url,
                verified_url: None,
                auth_secret_present,
                owner_record_present,
                instance_id: Some(owner.instance_id),
                pid: Some(owner.pid),
                port: profile.port,
                platform,
                message: format!("Engine verification failed: {err}"),
            },
            None,
        ),
    }
}

#[tauri::command]
async fn probe_local_engine(state: State<'_, ShellState>) -> Result<EngineProbeStatus, String> {
    let platform = DesktopPlatform::current().as_str().to_string();
    let profile = match state.validated_profile() {
        Ok(profile) => profile.clone(),
        Err(message) => {
            lock_bridge(&state);
            return Ok(EngineProbeStatus {
                ready: false,
                profile_mode: "blocked".to_string(),
                expected_url: String::new(),
                verified_url: None,
                auth_secret_present: false,
                owner_record_present: false,
                instance_id: None,
                pid: None,
                port: 0,
                platform,
                message,
            });
        }
    };

    let (status, verified_origin) =
        tauri::async_runtime::spawn_blocking(move || probe_local_engine_blocking(&profile))
            .await
            .map_err(|err| format!("Engine probe task failed: {err}"))?;

    if let Some(origin) = verified_origin {
        if let Ok(mut gate) = state.bridge_gate.lock() {
            gate.unlock(origin);
        }
    } else {
        lock_bridge(&state);
    }

    Ok(status)
}

pub(crate) fn launch_bundled_engine_internal(
    app: &AppHandle,
    state: &ShellState,
) -> Result<Value, String> {
    let profile = state.validated_profile()?;
    let mut slot = state
        .engine_child
        .lock()
        .map_err(|_| "Engine process lock failed.".to_string())?;
    if let Some(existing) = slot.as_mut() {
        if let Ok(None) = existing.try_wait() {
            return Ok(json!({
                "ok": true,
                "alreadyRunning": true,
                "pid": existing.id(),
                "port": profile.port
            }));
        }
        *slot = None;
    }

    let resource_dir = app
        .path()
        .resource_dir()
        .map_err(|err| format!("Could not resolve desktop resource directory: {err}"))?;
    let bundle_root = resource_dir.join("bundle");
    let existing_path = env::var("PATH").ok();
    let spec = build_bundled_engine_spec(
        &bundle_root,
        profile,
        DesktopPlatform::current(),
        existing_path.as_deref(),
        None,
    );
    let child = spawn_bundled_engine(&spec)?;
    let pid = child.id();
    *slot = Some(child);
    Ok(json!({
        "ok": true,
        "alreadyRunning": false,
        "pid": pid,
        "port": profile.port,
        "executable": spec.executable.to_string_lossy()
    }))
}

#[tauri::command]
fn launch_bundled_engine(app: AppHandle, state: State<'_, ShellState>) -> Result<Value, String> {
    launch_bundled_engine_internal(&app, &state)
}

#[tauri::command]
fn open_verified_engine(app: AppHandle, state: State<'_, ShellState>) -> Result<Value, String> {
    let profile = state.validated_profile()?.clone();
    let (target_url, init_script) = {
        let gate = state
            .bridge_gate
            .lock()
            .map_err(|_| "Native bridge state lock failed.".to_string())?;
        let origin = gate
            .verified_origin()
            .cloned()
            .ok_or_else(|| "Local engine must be verified before opening the app.".to_string())?;
        let script = gate
            .initialization_script(DesktopPlatform::current())
            .map_err(|err| err.to_string())?;
        let parsed = Url::parse(&format!("{}/", origin.js_origin()))
            .map_err(|err| format!("Invalid verified engine URL: {err}"))?;
        (parsed, script)
    };

    if let Some(existing) = app.get_webview_window("youros-app") {
        let _ = existing.unminimize();
        let _ = existing.set_focus();
        return Ok(json!({ "ok": true, "url": target_url.as_str() }));
    }

    // Fail closed if the verified engine uses HTTPS on 127.0.0.1 and localhost.crt is
    // missing or malformed. Never pass conflicting `additional_browser_args` on a second
    // WebView2 window while `main` is still open on the same user data directory.
    if target_url.scheme() == "https" && target_url.host_str() == Some("127.0.0.1") {
        let cert_path = profile.youros_home.join("localhost.crt");
        let _ = load_pinned_leaf_cert_der(&cert_path).map_err(|err| {
            format!("HTTPS local window requires a valid pinned localhost.crt: {err}")
        })?;
    }

    let builder =
        WebviewWindowBuilder::new(&app, "youros-app", WebviewUrl::External(target_url.clone()))
            .title("yourOS")
            .inner_size(1280.0, 820.0)
            .min_inner_size(920.0, 620.0)
            .resizable(true)
            .center()
            .initialization_script(&init_script);

    builder
        .build()
        .map_err(|err| format!("Could not open verified yourOS window: {err}"))?;

    if let Some(startup_window) = app.get_webview_window("main") {
        let _ = startup_window.close();
    }

    Ok(json!({ "ok": true, "url": target_url.as_str() }))
}

#[tauri::command]
async fn check_cli_readiness() -> Result<Vec<CliReadinessEntry>, String> {
    tauri::async_runtime::spawn_blocking(collect_cli_readiness)
        .await
        .map_err(|err| format!("CLI readiness check failed: {err}"))
}

fn load_bundle_manifest_json(app: &AppHandle) -> Option<Value> {
    let resource_dir = app.path().resource_dir().ok()?;
    let manifest_path = resource_dir.join("bundle").join("bundle-manifest.json");
    let raw = std::fs::read_to_string(&manifest_path).ok()?;
    serde_json::from_str::<Value>(&raw).ok()
}

fn build_diagnostic_bundle_for_profile(
    profile: &RuntimeProfile,
    bundle_manifest: Option<Value>,
    tray_supported: bool,
    child_process_active: bool,
    engine_healthy: bool,
    include_logs: bool,
) -> DiagnosticBundle {
    let profile_mode = match profile.mode {
        RuntimeMode::Release => "release".to_string(),
        RuntimeMode::Development => "development".to_string(),
    };

    // Engine logs are written to `<profile.youros_home>/logs/backend.log`.
    let raw_logs = if include_logs {
        let log_path = profile.youros_home.join("logs").join("backend.log");
        std::fs::read_to_string(&log_path).ok().map(|content| {
            let lines: Vec<&str> = content.lines().collect();
            let start = lines.len().saturating_sub(200);
            lines[start..].join("\n")
        })
    } else {
        None
    };

    let managed_service_active = is_managed_service_active(profile);
    let background_mode = resolve_diagnostic_background_mode(
        tray_supported,
        managed_service_active,
        child_process_active,
    );

    let metadata = DiagnosticMetadata {
        schema_version: DIAGNOSTIC_SCHEMA_VERSION,
        generated_at: now_unix_seconds_string(),
        os: env::consts::OS.to_string(),
        arch: env::consts::ARCH.to_string(),
        app_version: env!("CARGO_PKG_VERSION").to_string(),
        runtime_profile: profile_mode,
        bundle_manifest,
        background_mode,
        engine_healthy,
        cli_readiness: collect_cli_readiness(),
    };

    let options = DiagnosticExportOptions {
        include_logs,
        extra_usernames_to_scrub: current_extra_usernames(),
    };
    build_diagnostic_bundle(metadata, raw_logs.as_deref(), &options)
}

#[tauri::command]
async fn preview_diagnostic_report(
    app: AppHandle,
    state: State<'_, ShellState>,
    include_logs: Option<bool>,
) -> Result<Value, String> {
    let profile = state.validated_profile()?.clone();
    let include_logs = include_logs.unwrap_or(false);
    let tray_supported = state.is_tray_supported();
    let child_process_active = state
        .engine_child
        .lock()
        .ok()
        .and_then(|mut slot| {
            slot.as_mut()
                .map(|child| matches!(child.try_wait(), Ok(None)))
        })
        .unwrap_or(false);
    let engine_healthy = state
        .bridge_gate
        .lock()
        .ok()
        .and_then(|gate| gate.verified_origin().cloned())
        .is_some();
    let bundle_manifest = load_bundle_manifest_json(&app);
    let manifest_loaded = bundle_manifest.is_some();

    let bundle = tauri::async_runtime::spawn_blocking(move || {
        build_diagnostic_bundle_for_profile(
            &profile,
            bundle_manifest,
            tray_supported,
            child_process_active,
            engine_healthy,
            include_logs,
        )
    })
    .await
    .map_err(|err| format!("Diagnostic preview task failed: {err}"))?;

    let preview_id = format!(
        "diag-{}-{}",
        now_unix_millis_string(),
        DIAGNOSTIC_EXPORT_SEQ.fetch_add(1, Ordering::Relaxed)
    );
    let preview_text = bundle.preview_text.clone();
    let logs_included = bundle.scrubbed_logs.is_some();

    if let Ok(mut slot) = state.last_diagnostic_preview.lock() {
        *slot = Some((preview_id.clone(), bundle));
    }

    Ok(json!({
        "ok": true,
        "previewId": preview_id,
        "previewText": preview_text,
        "logsIncluded": logs_included,
        "bundleManifestLoaded": manifest_loaded
    }))
}

#[tauri::command]
async fn export_diagnostic_report(
    state: State<'_, ShellState>,
    preview_id: Option<String>,
    include_logs: Option<bool>,
) -> Result<Value, String> {
    let profile = state.validated_profile()?.clone();

    // Always save the exact DiagnosticBundle snapshot that the user previewed
    // rather than rebuilding or rereading newer unpreviewed logs.
    let bundle = {
        let guard = state
            .last_diagnostic_preview
            .lock()
            .map_err(|_| "Diagnostic preview state lock failed.".to_string())?;
        let Some((ref stored_id, ref stored_bundle)) = *guard else {
            return Err(
                "Preview the diagnostic report before saving so you can inspect the exact snapshot."
                    .to_string(),
            );
        };
        if let Some(ref requested_id) = preview_id {
            if requested_id != stored_id {
                return Err(
                    "Diagnostic preview is out of date. Click Preview Report again before saving."
                        .to_string(),
                );
            }
        }
        if let Some(requested_logs) = include_logs {
            if requested_logs != stored_bundle.scrubbed_logs.is_some() {
                return Err(
                    "Diagnostic log option changed after preview. Click Preview Report again before saving."
                        .to_string(),
                );
            }
        }
        stored_bundle.clone()
    };

    let (saved_path, preview_text, logs_included) =
        tauri::async_runtime::spawn_blocking(move || -> Result<(PathBuf, String, bool), String> {
            let export_path = profile
                .youros_home
                .join("diagnostics")
                .join(next_diagnostic_export_filename());
            let saved = write_diagnostic_bundle_locally(&bundle, &export_path)?;
            Ok((saved, bundle.preview_text, bundle.scrubbed_logs.is_some()))
        })
        .await
        .map_err(|err| format!("Diagnostic export task failed: {err}"))??;

    Ok(json!({
        "ok": true,
        "path": saved_path.to_string_lossy(),
        "previewText": preview_text,
        "logsIncluded": logs_included
    }))
}

pub fn inspect_migration_status_blocking(profile: &RuntimeProfile) -> Value {
    // Read-only status inspection: never run no-op recovery hooks that overwrite
    // an interrupted journal to `rolled_back`.
    let journal_result = read_migration_journal(profile);
    let owner_path = profile.engine_owner_record_path();
    let terminal_engine_detected = match read_engine_owner_record(&owner_path) {
        Ok(owner) => is_terminal_engine_owner(&owner),
        Err(_) => false,
    };

    match journal_result {
        Ok(Some(journal)) => {
            let interrupted_recovery_required = !matches!(
                journal.phase,
                MigrationPhase::Completed | MigrationPhase::RolledBack
            );
            json!({
                "ok": true,
                "terminalEngineDetected": terminal_engine_detected,
                "hasJournal": true,
                "phase": journal.phase,
                "migrationId": journal.migration_id,
                "lastError": journal.last_error,
                "interrupted_recovery_required": interrupted_recovery_required,
                "interruptedRecoveryRequired": interrupted_recovery_required,
                "reversible": true
            })
        }
        Ok(None) => json!({
            "ok": true,
            "terminalEngineDetected": terminal_engine_detected,
            "hasJournal": false,
            "phase": Value::Null,
            "interrupted_recovery_required": false,
            "interruptedRecoveryRequired": false,
            "reversible": true
        }),
        Err(err) => json!({
            "ok": false,
            "terminalEngineDetected": terminal_engine_detected,
            "hasJournal": true,
            "interrupted_recovery_required": false,
            "interruptedRecoveryRequired": false,
            "message": err,
            "reversible": true
        }),
    }
}

#[tauri::command]
async fn get_migration_status(state: State<'_, ShellState>) -> Result<Value, String> {
    let profile = match state.validated_profile() {
        Ok(profile) => profile.clone(),
        Err(err) => {
            return Ok(json!({
                "ok": false,
                "terminalEngineDetected": false,
                "hasJournal": false,
                "interrupted_recovery_required": false,
                "interruptedRecoveryRequired": false,
                "message": err
            }));
        }
    };

    let status =
        tauri::async_runtime::spawn_blocking(move || inspect_migration_status_blocking(&profile))
            .await
            .map_err(|err| format!("Migration status check failed: {err}"))?;
    Ok(status)
}

#[tauri::command]
async fn repair_bundled_runtime(
    app: AppHandle,
    state: State<'_, ShellState>,
) -> Result<Value, String> {
    let profile = state.validated_profile()?.clone();
    let resource_dir = app
        .path()
        .resource_dir()
        .map_err(|err| format!("Could not resolve desktop resource directory: {err}"))?;
    let bundle_root = resource_dir.join("bundle");

    tauri::async_runtime::spawn_blocking(move || {
        let platform = DesktopPlatform::current();
        let manifest_path = bundle_root.join("bundle-manifest.json");
        let python_path = resolve_bundled_python(&bundle_root, platform);
        let run_server_path = bundle_root.join("api").join("run_server.py");
        let dist_dir = bundle_root.join("dist");

        let manifest_present = manifest_path.is_file();
        let python_present = python_path.is_file();
        let api_present = run_server_path.is_file();
        let dist_present = dist_dir.is_dir();

        let mut repaired_items: Vec<String> = Vec::new();
        // Clear any stale intentional-stop marker without touching user data in profile.youros_home.
        if crate::supervisor::has_intentional_stop_marker(&profile) {
            if clear_intentional_stop_marker(&profile).is_ok() {
                repaired_items.push("cleared_intentional_stop_marker".to_string());
            }
        }
        // Clear stale desktop.lock if its recorded PID is no longer alive.
        let lock_path = profile.youros_home.join("desktop.lock");
        if lock_path.is_file() {
            if let Ok(raw) = std::fs::read_to_string(&lock_path) {
                if let Ok(pid) = raw.trim().parse::<u32>() {
                    if pid != std::process::id() && !is_local_pid_alive(pid) {
                        if std::fs::remove_file(&lock_path).is_ok() {
                            repaired_items.push("removed_stale_desktop_lock".to_string());
                        }
                    }
                }
            }
        }

        let bundle_intact = manifest_present && python_present && api_present && dist_present;
        let message = if bundle_intact {
            if repaired_items.is_empty() {
                "Bundled runtime integrity verified. Your local workspace data was preserved untouched.".to_string()
            } else {
                "Bundled runtime verified and stale startup markers cleared. Your local workspace data was preserved untouched.".to_string()
            }
        } else {
            "Bundled runtime files are incomplete. Reinstalling the desktop app will restore them without touching your data in ~/.youros.".to_string()
        };

        Ok(json!({
            "ok": bundle_intact,
            "bundleRoot": bundle_root.to_string_lossy(),
            "manifestPresent": manifest_present,
            "pythonPresent": python_present,
            "apiPresent": api_present,
            "distPresent": dist_present,
            "userDataPreserved": true,
            "repairedItems": repaired_items,
            "message": message
        }))
    })
    .await
    .map_err(|err| format!("Runtime repair task failed: {err}"))?
}

#[tauri::command]
async fn your_os_bridge_invoke(
    app: AppHandle,
    window: WebviewWindow,
    state: State<'_, ShellState>,
    request: BridgeInvokeRequest,
    frame_origin: String,
    is_main_frame: bool,
) -> Result<Value, String> {
    let parsed_frame_url = Url::parse(&frame_origin)
        .map_err(|_| "Native bridge rejected an invalid frame origin.".to_string())?;
    let parsed_frame_origin = VerifiedOrigin::from_url(&parsed_frame_url)
        .ok_or_else(|| "Native bridge could not resolve frame origin.".to_string())?;

    // Cross-check against the actual webview URL so subframes cannot spoof the main origin.
    let actual_window_url = window
        .url()
        .map_err(|err| format!("Could not read current window URL: {err}"))?;
    let actual_window_origin = VerifiedOrigin::from_url(&actual_window_url)
        .ok_or_else(|| "Current window URL has no verifiable origin.".to_string())?;
    if actual_window_origin != parsed_frame_origin {
        return Err("Native bridge rejected mismatched window origin.".to_string());
    }

    let frame_context = FrameContext {
        is_main_frame,
        origin: actual_window_origin,
    };

    let command = {
        let gate = state
            .bridge_gate
            .lock()
            .map_err(|_| "Native bridge state lock failed.".to_string())?;
        gate.validate_invoke(&frame_context, &request)
            .map_err(|err| err.to_string())?
    };

    match command {
        BridgeCommand::GetShellCapabilities => Ok(json!({
            "ok": true,
            "isDesktopApp": true,
            "platform": DesktopPlatform::current().as_str(),
            "allowedCommands": ALLOWED_COMMANDS
        })),
        BridgeCommand::FocusMainWindow => {
            let _ = window.unminimize();
            window
                .set_focus()
                .map_err(|err| format!("Could not focus main window: {err}"))?;
            Ok(json!({ "ok": true }))
        }
        BridgeCommand::OpenExternalUrl(url) => {
            open_url_in_os_browser(&url)?;
            Ok(json!({ "ok": true, "url": url.as_str() }))
        }
        BridgeCommand::PickWorkspaceFolder { create_if_missing } => {
            let app_handle = app.clone();
            let picked = tauri::async_runtime::spawn_blocking(move || {
                app_handle
                    .dialog()
                    .file()
                    .blocking_pick_folder()
                    .and_then(|fp| fp.into_path().ok())
            })
            .await
            .map_err(|err| format!("Workspace folder picker failed: {err}"))?;
            Ok(validate_picked_workspace_folder(picked, create_if_missing))
        }
    }
}

fn lock_bridge(state: &State<'_, ShellState>) {
    if let Ok(mut gate) = state.bridge_gate.lock() {
        gate.lock();
    }
}

fn detect_user_home() -> PathBuf {
    #[cfg(target_os = "windows")]
    let resolved = env::var("USERPROFILE").or_else(|_| env::var("HOME"));
    #[cfg(not(target_os = "windows"))]
    let resolved = env::var("HOME").or_else(|_| env::var("USERPROFILE"));

    resolved
        .map(PathBuf::from)
        .unwrap_or_else(|_| env::temp_dir())
}

fn open_url_in_os_browser(url: &Url) -> Result<(), String> {
    let launch = browser_launch_command(url, DesktopPlatform::current())?;
    let status = Command::new(launch.program).args(&launch.args).status();

    match status {
        Ok(exit) if exit.success() => Ok(()),
        Ok(exit) => Err(format!("OS browser launcher exited with status {exit}.")),
        Err(err) => Err(format!("Could not launch OS browser: {err}")),
    }
}

fn build_navigation_policy_plugin() -> tauri::plugin::TauriPlugin<tauri::Wry> {
    tauri::plugin::Builder::new("youros-nav-policy")
        .on_navigation(|webview, target_url| {
            let state = webview.state::<ShellState>();
            let verified_origin = state
                .bridge_gate
                .lock()
                .ok()
                .and_then(|gate| gate.verified_origin().cloned());

            match classify_webview_navigation(target_url, verified_origin.as_ref()) {
                NavigationDecision::AllowInWebview => true,
                NavigationDecision::OpenInExternalBrowser => {
                    let _ = open_url_in_os_browser(target_url);
                    false
                }
                NavigationDecision::Deny => false,
            }
        })
        .build()
}

pub fn run() {
    #[cfg(target_os = "linux")]
    apply_linux_webkit_env_overrides();

    let shell_state = ShellState::from_environment();
    let is_release_profile = matches!(
        shell_state.profile_result,
        Ok(ref profile) if profile.mode == RuntimeMode::Release
    );

    if let Ok(ref profile) = shell_state.profile_result {
        if profile.mode == RuntimeMode::Development {
            match acquire_profile_instance_lock(profile) {
                Ok(Some(lock_path)) => {
                    if let Ok(mut guard) = shell_state.dev_instance_lock.lock() {
                        *guard = Some(lock_path);
                    }
                }
                Ok(None) => {
                    // Another dev instance is already running on this isolated dev profile.
                    return;
                }
                Err(_) => {}
            }
        }
    }

    #[allow(unused_mut)]
    let mut builder = tauri::Builder::default().manage(shell_state);

    // Register global OS single-instance plugin only for Release builds so dev builds
    // never collide with production's `com.getyouros.desktop` instance lock.
    if is_release_profile {
        builder = builder.plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            focus_or_show_primary_window(app);
        }));
    }

    builder
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(build_navigation_policy_plugin())
        .setup(|app| {
            let availability = setup_tray(app.handle());
            if let Some(state) = app.try_state::<ShellState>() {
                state.set_tray_availability(&availability);
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                let app = window.app_handle();
                let tray_supported = app
                    .try_state::<ShellState>()
                    .map(|state| state.is_tray_supported())
                    .unwrap_or(false);
                let is_startup_closing_for_app = window.label() == "main"
                    && app.get_webview_window("youros-app").is_some();

                if tray_supported && !is_startup_closing_for_app {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            probe_local_engine,
            launch_bundled_engine,
            open_verified_engine,
            your_os_bridge_invoke,
            check_cli_readiness,
            preview_diagnostic_report,
            export_diagnostic_report,
            get_migration_status,
            repair_bundled_runtime
        ])
        .run(tauri::generate_context!())
        .expect("error while running yourOS desktop shell");
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    #[test]
    fn windows_browser_launch_never_uses_cmd_for_urls_with_ampersand() {
        let injected = Url::parse("https://example.com/search?a=1&calc.exe").unwrap();
        let launch = browser_launch_command(&injected, DesktopPlatform::Windows)
            .expect("https URL should build a launch command");

        assert_eq!(launch.program, "rundll32.exe");
        assert_ne!(launch.program.to_ascii_lowercase(), "cmd");
        assert_ne!(launch.program.to_ascii_lowercase(), "cmd.exe");
        assert_eq!(
            launch.args,
            vec![
                "url.dll,FileProtocolHandler".to_string(),
                "https://example.com/search?a=1&calc.exe".to_string()
            ]
        );
        assert!(!launch.args.iter().any(|arg| arg.eq_ignore_ascii_case("/C")));
    }

    #[test]
    fn bundled_engine_spec_configures_windows_and_linux_runtime_and_env() {
        let user_home = PathBuf::from("/tmp/youros-bundle-test");
        let profile = RuntimeProfile::development(&user_home);
        let bundle_root = PathBuf::from("/opt/youros/resources/bundle");

        let win_spec = build_bundled_engine_spec(
            &bundle_root,
            &profile,
            DesktopPlatform::Windows,
            Some(r"C:\Windows\System32"),
            None,
        );
        assert_eq!(
            win_spec.executable,
            bundle_root
                .join("runtime")
                .join("python")
                .join("python.exe")
        );
        assert!(win_spec.windows_no_window);
        assert_eq!(
            win_spec.args,
            vec![
                "-X",
                "utf8",
                &bundle_root.join("api").join("run_server.py").to_string_lossy(),
                "--host",
                "127.0.0.1",
                "--port",
                "18765",
                "--no-access-log"
            ]
        );
        assert_eq!(win_spec.cwd, bundle_root.join("api"));
        let win_env: HashMap<_, _> = win_spec.env.into_iter().collect();
        assert_eq!(win_env.get("YOUROS_BUNDLE_MODE").map(String::as_str), Some("1"));
        assert_eq!(
            win_env.get("YOUROS_APP_INSTALL_DIR").map(String::as_str),
            Some(bundle_root.to_string_lossy().as_ref())
        );
        assert_eq!(
            win_env.get("YOUROS_INSTALL_METHOD").map(String::as_str),
            Some("windows_app")
        );
        assert_eq!(win_env.get("YOUROS_PORT").map(String::as_str), Some("18765"));
        assert_eq!(win_env.get("PORT").map(String::as_str), Some("18765"));
        assert_eq!(
            win_env.get("PYTHONDONTWRITEBYTECODE").map(String::as_str),
            Some("1")
        );
        assert_eq!(win_env.get("PYTHONNOUSERSITE").map(String::as_str), Some("1"));
        assert_eq!(
            win_env.get("YOUROS_DIST_DIR").map(String::as_str),
            Some(bundle_root.join("dist").to_string_lossy().as_ref())
        );
        assert_eq!(
            win_env.get("YOUROS_APP_ASSETS_DIR").map(String::as_str),
            Some(bundle_root.join("assets").to_string_lossy().as_ref())
        );
        assert_eq!(
            win_env.get("YOUROS_MIGRATIONS_DIR").map(String::as_str),
            Some(bundle_root.join("assets").join("migrations").to_string_lossy().as_ref())
        );
        assert_eq!(
            win_env.get("YOUROS_BIN_DIR").map(String::as_str),
            Some(bundle_root.join("runtime").join("bin").to_string_lossy().as_ref())
        );
        assert!(win_env
            .get("PATH")
            .unwrap()
            .starts_with(&format!(
                "{};",
                bundle_root.join("runtime").join("bin").display()
            )));
        assert_eq!(
            win_env.get("PYTHONPATH").map(String::as_str),
            Some(
                format!(
                    "{};{}",
                    bundle_root.join("api").display(),
                    bundle_root.join("runtime").join("site-packages").display()
                )
                .as_str()
            )
        );
        assert_eq!(
            win_env.get("YOUROS_HOME").map(String::as_str),
            Some(profile.youros_home.to_string_lossy().as_ref())
        );
        assert_eq!(
            win_env.get("YOUROS_DATA_DIR").map(String::as_str),
            Some(profile.youros_home.to_string_lossy().as_ref())
        );

        let linux_spec = build_bundled_engine_spec(
            &bundle_root,
            &profile,
            DesktopPlatform::Linux,
            Some("/usr/bin"),
            Some("/extra/py"),
        );
        assert_eq!(
            linux_spec.executable,
            bundle_root
                .join("runtime")
                .join("python")
                .join("bin")
                .join("python3.13")
        );
        assert!(!linux_spec.windows_no_window);
        let linux_env: HashMap<_, _> = linux_spec.env.into_iter().collect();
        assert_eq!(
            linux_env.get("YOUROS_INSTALL_METHOD").map(String::as_str),
            Some("linux_app")
        );
        assert_eq!(
            linux_env.get("PATH").map(String::as_str),
            Some(
                format!(
                    "{}:/usr/bin",
                    bundle_root.join("runtime").join("bin").display()
                )
                .as_str()
            )
        );
        assert_eq!(
            linux_env.get("PYTHONPATH").map(String::as_str),
            Some(
                format!(
                    "{}:{}",
                    bundle_root.join("api").display(),
                    bundle_root.join("runtime").join("site-packages").display()
                )
                .as_str()
            )
        );
        assert_eq!(
            linux_env.get("YOUROS_HOME").map(String::as_str),
            Some(profile.youros_home.to_string_lossy().as_ref())
        );
        assert_eq!(
            linux_env.get("YOUROS_DATA_DIR").map(String::as_str),
            Some(profile.youros_home.to_string_lossy().as_ref())
        );
    }

    #[test]
    fn pick_workspace_folder_validates_cancelled_existing_and_invalid_paths() {
        let cancelled = validate_picked_workspace_folder(None, false);
        assert_eq!(cancelled["ok"], json!(true));
        assert_eq!(cancelled["cancelled"], json!(true));
        assert_eq!(cancelled["path"], Value::Null);

        let relative = validate_picked_workspace_folder(Some(PathBuf::from("relative/path")), false);
        assert_eq!(relative["ok"], json!(false));
        assert_eq!(relative["error"], json!("invalid_workspace_folder_path"));

        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = env::temp_dir().join(format!(
            "youros-picker-test-{}-{nanos}",
            std::process::id()
        ));
        let created = validate_picked_workspace_folder(Some(dir.clone()), true);
        assert_eq!(created["ok"], json!(true));
        assert_eq!(created["cancelled"], json!(false));
        assert_eq!(created["path"], json!(dir.to_string_lossy()));
        assert!(dir.is_dir());

        let file_path = dir.join("not-a-dir.txt");
        std::fs::write(&file_path, "hi").expect("write temp file");
        let file_rejected = validate_picked_workspace_folder(Some(file_path), false);
        assert_eq!(file_rejected["ok"], json!(false));
        assert_eq!(
            file_rejected["error"],
            json!("selected_path_is_not_a_directory")
        );

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn shell_state_surfaces_profile_isolation_error_without_silent_fallback() {
        let user_home = PathBuf::from("/tmp/youros-isolation-test");
        let bad_result = RuntimeProfile::resolve(
            Some(runtime_profile::DEV_BUNDLE_IDENTIFIER),
            None,
            None,
            None,
            Some(runtime_profile::RELEASE_PORT),
            &user_home,
        );
        let state = ShellState::from_profile_result(bad_result);
        let err = state
            .validated_profile()
            .expect_err("isolation error must surface rather than fall back");
        assert!(err.contains("8000"));
    }

    #[test]
    fn terminal_engine_owner_check_ignores_managed_desktop_services() {
        let current_pid = std::process::id();
        let terminal = EngineOwnerRecord {
            service: Some("youros-engine".to_string()),
            instance_id: "inst-term".to_string(),
            pid: current_pid,
            port: Some(8000),
            protocol: Some("http".to_string()),
            install_method: Some("terminal".to_string()),
        };
        assert!(is_terminal_engine_owner(&terminal));

        let linux_managed = EngineOwnerRecord {
            install_method: Some("linux_app".to_string()),
            ..terminal.clone()
        };
        assert!(!is_terminal_engine_owner(&linux_managed));

        let windows_managed = EngineOwnerRecord {
            install_method: Some("windows_app".to_string()),
            ..terminal.clone()
        };
        assert!(!is_terminal_engine_owner(&windows_managed));

        let unknown_method = EngineOwnerRecord {
            install_method: None,
            ..terminal
        };
        assert!(!is_terminal_engine_owner(&unknown_method));
    }

    #[test]
    fn dev_profile_instance_lock_is_scoped_to_dev_home() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let root = env::temp_dir().join(format!(
            "youros-dev-lock-test-{}-{nanos}",
            std::process::id()
        ));
        let dev = RuntimeProfile::development(&root);
        let release = RuntimeProfile::release(&root);

        let lock_path = acquire_profile_instance_lock(&dev)
            .expect("dev lock acquire should succeed")
            .expect("first dev instance should get lock");
        assert_eq!(lock_path, dev.youros_home.join("desktop.lock"));
        assert!(lock_path.is_file());
        assert!(!release.youros_home.join("desktop.lock").exists());

        release_profile_instance_lock(&lock_path);
        assert!(!lock_path.exists());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn diagnostic_bundle_reads_backend_log_and_includes_manifest() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let root = env::temp_dir().join(format!(
            "youros-diag-backend-log-{}-{nanos}",
            std::process::id()
        ));
        let dev = RuntimeProfile::development(&root);
        let logs_dir = dev.youros_home.join("logs");
        std::fs::create_dir_all(&logs_dir).expect("create logs dir");
        std::fs::write(
            logs_dir.join("backend.log"),
            "INFO started\nAuthorization: Bearer secret-token-12345\n",
        )
        .expect("write backend.log");

        let manifest = Some(json!({ "bundle_version": "0.1.0", "python_relpath": "runtime/python/bin/python3.13" }));
        let bundle =
            build_diagnostic_bundle_for_profile(&dev, manifest.clone(), true, true, true, true);
        assert_eq!(bundle.metadata.bundle_manifest, manifest);
        assert_eq!(bundle.metadata.background_mode, "tray_and_child_process");
        let logs = bundle.scrubbed_logs.as_deref().expect("backend.log should be included");
        assert!(logs.contains("INFO started"));
        assert!(!logs.contains("secret-token-12345"));

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn migration_status_reports_interrupted_recovery_without_overwriting_journal() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let root = env::temp_dir().join(format!(
            "youros-mig-status-readonly-{}-{nanos}",
            std::process::id()
        ));
        let dev = RuntimeProfile::development(&root);

        let mut journal = crate::migration::MigrationJournal::new(
            &dev,
            "mig-interrupted-1",
            crate::migration::ServiceBackup::default(),
        );
        journal.phase = MigrationPhase::DesktopRegistered;
        crate::migration::write_migration_journal(&dev, &journal).unwrap();

        let status = inspect_migration_status_blocking(&dev);
        assert_eq!(status["ok"], json!(true));
        assert_eq!(status["hasJournal"], json!(true));
        assert_eq!(status["phase"], json!("desktop_registered"));
        assert_eq!(status["interrupted_recovery_required"], json!(true));
        assert_eq!(status["interruptedRecoveryRequired"], json!(true));

        // Journal on disk must remain untouched (never faked to rolled_back).
        let on_disk = read_migration_journal(&dev).unwrap().unwrap();
        assert_eq!(on_disk.phase, MigrationPhase::DesktopRegistered);

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn dev_profile_lock_replaces_dead_stale_pid_atomically() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let root = env::temp_dir().join(format!(
            "youros-dev-lock-stale-{}-{nanos}",
            std::process::id()
        ));
        let dev = RuntimeProfile::development(&root);
        std::fs::create_dir_all(&dev.youros_home).unwrap();
        let lock_path = dev.youros_home.join("desktop.lock");
        std::fs::write(&lock_path, "99999999\n").unwrap();

        let acquired = acquire_profile_instance_lock(&dev)
            .expect("stale lock replacement should succeed")
            .expect("stale dead-PID lock should be replaced");
        assert_eq!(acquired, lock_path);
        let recorded = std::fs::read_to_string(&lock_path).unwrap();
        assert_eq!(recorded.trim(), std::process::id().to_string());

        release_profile_instance_lock(&lock_path);
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn diagnostic_background_mode_and_export_filenames_are_accurate_and_unique() {
        assert_eq!(
            resolve_diagnostic_background_mode(true, true, false),
            "tray_and_service"
        );
        assert_eq!(
            resolve_diagnostic_background_mode(true, false, true),
            "tray_and_child_process"
        );
        assert_eq!(
            resolve_diagnostic_background_mode(false, false, true),
            "child_process"
        );
        assert_eq!(
            resolve_diagnostic_background_mode(true, false, false),
            "tray_only"
        );
        assert_eq!(
            resolve_diagnostic_background_mode(false, false, false),
            "window_session"
        );

        let first = next_diagnostic_export_filename();
        let second = next_diagnostic_export_filename();
        assert_ne!(first, second);
        assert!(first.ends_with(".json"));
        assert!(second.ends_with(".json"));
    }
}
