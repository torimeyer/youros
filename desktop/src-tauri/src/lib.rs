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
    extract_cert_spki_sha256_base64, generate_nonce, is_local_pid_alive,
    load_pinned_leaf_cert_der, local_engine_json_request, probe_http_verify_challenge,
    probe_https_challenge_response, read_engine_auth_secret, read_engine_owner_record,
    verify_engine_challenge, EngineAuthError, EngineOwnerRecord,
};
use crate::migration::{
    read_migration_journal, recover_interrupted_migration, run_migration, write_migration_journal,
    MigrationHooks, MigrationJournal, MigrationPhase, ServiceBackup,
};
use crate::notifications::{EngineNotificationItem, NotificationDeduplicator};
use crate::runtime_profile::{RuntimeIsolationError, RuntimeMode, RuntimeProfile};
use crate::supervisor::{clear_intentional_stop_marker, has_intentional_stop_marker};
use crate::tray::{
    focus_or_show_primary_window, is_managed_service_active, is_managed_service_installed,
    parse_lifecycle_check_response, setup_tray, should_hide_on_close, TrayAvailability,
};
use crate::updater::{
    evaluate_update_deferral, validate_upgrade_candidate, verify_signed_checksums_manifest,
    LifecycleCheckStatus, ReleaseKeyRegistry, ReleaseSignatureEnvelope, SemVer,
    UpdateDeferralDecision,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::env;
use std::io::{ErrorKind, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Manager, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use tauri_plugin_dialog::DialogExt;
use tauri_plugin_notification::NotificationExt;
use url::Url;

static DIAGNOSTIC_EXPORT_SEQ: AtomicU64 = AtomicU64::new(1);
pub const DESKTOP_RELEASES_URL: &str = "https://github.com/torimeyer/youros/releases";

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

pub struct ShellState {
    pub profile_result: Result<RuntimeProfile, RuntimeIsolationError>,
    pub bridge_gate: Mutex<BridgeGate>,
    pub engine_child: Mutex<Option<Child>>,
    pub tray_supported: AtomicBool,
    pub crash_monitor_active: AtomicBool,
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
            crash_monitor_active: AtomicBool::new(false),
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

fn resolve_bundled_app_version(bundle_root: &Path) -> Option<String> {
    let manifest_path = bundle_root.join("bundle-manifest.json");
    let raw = std::fs::read_to_string(&manifest_path).ok()?;
    let parsed = serde_json::from_str::<Value>(&raw).ok()?;
    let version = parsed
        .get("version")
        .or_else(|| parsed.get("app_version"))
        .or_else(|| parsed.get("bundle_version"))
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())?;
    let stripped = version.strip_prefix('v').or_else(|| version.strip_prefix('V')).unwrap_or(version);
    let mut parts = stripped.split('.');
    let major = parts.next()?.parse::<u64>().ok()?;
    let minor = parts.next()?.parse::<u64>().ok()?;
    let patch = match parts.next() {
        Some(p) => {
            let numeric_part = p.split('-').next().unwrap_or(p);
            numeric_part.parse::<u64>().ok()?
        }
        None => 0,
    };
    if parts.next().is_some() {
        return None;
    }
    let _ = (major, minor, patch);
    Some(stripped.to_string())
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

    let mut env_vars = vec![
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
    if let Some(app_version) = resolve_bundled_app_version(bundle_root) {
        env_vars.push(("YOUROS_APP_VERSION".to_string(), app_version));
    }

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
    pub intentional_stop: bool,
    pub port_conflict: bool,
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
    let intentional_stop = has_intentional_stop_marker(profile);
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
                    intentional_stop,
                    port_conflict: false,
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
                    intentional_stop,
                    port_conflict: false,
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
            let port_conflict = !matches!(err, EngineAuthError::NetworkError(_));
            return (
                EngineProbeStatus {
                    ready: false,
                    profile_mode,
                    expected_url,
                    verified_url: None,
                    auth_secret_present,
                    owner_record_present,
                    intentional_stop,
                    port_conflict,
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
                    intentional_stop,
                    port_conflict: false,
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
                intentional_stop,
                port_conflict: true,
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
                intentional_stop: false,
                port_conflict: true,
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

pub(crate) fn resolve_local_engine_target(
    profile: &RuntimeProfile,
    state: &ShellState,
) -> (u16, bool, PathBuf) {
    let owner_path = profile.engine_owner_record_path();
    let owner = read_engine_owner_record(&owner_path).ok();
    let use_https = owner
        .as_ref()
        .and_then(|rec| rec.protocol.as_deref())
        .map(|proto| proto.trim().eq_ignore_ascii_case("https"))
        .unwrap_or_else(|| {
            state
                .bridge_gate
                .lock()
                .ok()
                .and_then(|gate| gate.verified_origin().map(|o| o.scheme == "https"))
                .unwrap_or(false)
        });
    let port = owner
        .as_ref()
        .and_then(|rec| rec.port)
        .unwrap_or(profile.port);
    let cert_path = profile.youros_home.join("localhost.crt");
    (port, use_https, cert_path)
}

pub(crate) fn show_startup_diagnostics_window(app: &AppHandle, focus_action: Option<&str>) {
    let url_path = if focus_action.is_some() {
        "index.html?diagnostics=1"
    } else {
        "index.html"
    };
    let window = if let Some(existing) = app.get_webview_window("main") {
        let _ = existing.show();
        let _ = existing.unminimize();
        let _ = existing.set_focus();
        Some(existing)
    } else {
        WebviewWindowBuilder::new(app, "main", WebviewUrl::App(PathBuf::from(url_path)))
            .title("yourOS")
            .inner_size(1280.0, 820.0)
            .min_inner_size(920.0, 620.0)
            .resizable(true)
            .center()
            .build()
            .ok()
    };

    if let (Some(win), Some(action)) = (window, focus_action) {
        let target_id = match action {
            crate::tray::menu_ids::EXPORT_DIAGNOSTICS => Some("btn-preview-diag"),
            crate::tray::menu_ids::CHECK_FOR_UPDATES => Some("btn-check-updates"),
            _ => None,
        };
        if let Some(el_id) = target_id {
            let js = format!(
                "(function(){{ var d = document.querySelector('details.diagnostics'); if (d) d.open = true; var el = document.getElementById('{el_id}'); if (el && el.scrollIntoView) el.scrollIntoView({{behavior:'smooth', block:'center'}}); }})();"
            );
            let _ = win.eval(&js);
        }
    }
}

/// Bounded crash-restart rate limiter (max 5 restarts per minute, exponential backoff up to 15s).
#[derive(Debug, Clone)]
pub struct CrashRestartTracker {
    max_restarts_per_window: usize,
    window: Duration,
    timestamps: VecDeque<Instant>,
    consecutive_failures: u32,
}

impl Default for CrashRestartTracker {
    fn default() -> Self {
        Self::new(5, Duration::from_secs(60))
    }
}

impl CrashRestartTracker {
    pub fn new(max_restarts_per_window: usize, window: Duration) -> Self {
        Self {
            max_restarts_per_window: max_restarts_per_window.max(1),
            window,
            timestamps: VecDeque::new(),
            consecutive_failures: 0,
        }
    }

    pub fn record_and_allow_restart(&mut self, now: Instant) -> Option<Duration> {
        while let Some(&front) = self.timestamps.front() {
            if now.duration_since(front) >= self.window {
                self.timestamps.pop_front();
            } else {
                break;
            }
        }

        if self.timestamps.len() >= self.max_restarts_per_window {
            return None;
        }

        self.timestamps.push_back(now);
        self.consecutive_failures = self.consecutive_failures.saturating_add(1);
        let shift = (self.consecutive_failures - 1).min(4);
        let backoff_secs = (1u64 << shift).min(15);
        Some(Duration::from_secs(backoff_secs))
    }

    pub fn reset_backoff(&mut self) {
        self.consecutive_failures = 0;
    }
}

fn ensure_crash_restart_monitor_started(app: &AppHandle, state: &ShellState) {
    if state
        .crash_monitor_active
        .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .is_err()
    {
        return;
    }

    let app_handle = app.clone();
    let _ = std::thread::Builder::new()
        .name("youros-crash-monitor".to_string())
        .spawn(move || {
            let mut tracker = CrashRestartTracker::default();
            let mut healthy_since: Option<Instant> = None;

            loop {
                std::thread::sleep(Duration::from_secs(2));

                let Some(state) = app_handle.try_state::<ShellState>() else {
                    continue;
                };
                let Ok(profile) = state.validated_profile() else {
                    continue;
                };

                let child_exited = {
                    let Ok(mut slot) = state.engine_child.lock() else {
                        continue;
                    };
                    match slot.as_mut() {
                        Some(child) => match child.try_wait() {
                            Ok(Some(_status)) => {
                                *slot = None;
                                true
                            }
                            Ok(None) => {
                                let now = Instant::now();
                                if let Some(since) = healthy_since {
                                    if now.duration_since(since) >= Duration::from_secs(30) {
                                        tracker.reset_backoff();
                                    }
                                } else {
                                    healthy_since = Some(now);
                                }
                                false
                            }
                            Err(_) => {
                                *slot = None;
                                true
                            }
                        },
                        None => {
                            healthy_since = None;
                            false
                        }
                    }
                };

                if !child_exited {
                    continue;
                }
                healthy_since = None;

                if has_intentional_stop_marker(profile) || is_managed_service_active(profile) {
                    continue;
                }

                match tracker.record_and_allow_restart(Instant::now()) {
                    Some(backoff) => {
                        std::thread::sleep(backoff);
                        if has_intentional_stop_marker(profile)
                            || is_managed_service_active(profile)
                        {
                            continue;
                        }
                        let _ = launch_bundled_engine_internal(&app_handle, &state);
                    }
                    None => {
                        // Rate limit reached (max 5 restarts/min); pause before allowing another check.
                        std::thread::sleep(Duration::from_secs(60));
                    }
                }
            }
        });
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

    // On a clean Linux or Windows install where no managed service is registered yet
    // and the user has not intentionally stopped the engine (nor is a terminal engine running),
    // best-effort register and start the OS background service + login autostart entry.
    let terminal_engine_live = read_engine_owner_record(&profile.engine_owner_record_path())
        .map(|owner| is_terminal_engine_owner(&owner))
        .unwrap_or(false);
    if cfg!(any(target_os = "linux", target_os = "windows"))
        && !has_intentional_stop_marker(profile)
        && !is_managed_service_installed(profile)
        && !is_managed_service_active(profile)
        && !terminal_engine_live
    {
        if let Ok(service_res) = register_background_service_blocking(profile, &bundle_root) {
            if service_res.get("ok").and_then(Value::as_bool) == Some(true) {
                drop(slot);
                return Ok(json!({
                    "ok": true,
                    "alreadyRunning": false,
                    "managedService": true,
                    "port": profile.port,
                    "service": service_res
                }));
            }
        }
    }

    let existing_path = env::var("PATH").ok();
    let spec = build_bundled_engine_spec(
        &bundle_root,
        profile,
        DesktopPlatform::current(),
        existing_path.as_deref(),
        None,
    );
    let _ = clear_intentional_stop_marker(profile);
    let child = spawn_bundled_engine(&spec)?;
    let pid = child.id();
    *slot = Some(child);
    drop(slot);

    ensure_crash_restart_monitor_started(app, state);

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

pub fn webview2_spki_pin_arg(spki_sha256_base64: &str) -> String {
    format!("--ignore-certificate-errors-spki-list={spki_sha256_base64}")
}

pub fn webview_app_data_dir(profile: &RuntimeProfile) -> PathBuf {
    profile.youros_home.join("webview-app")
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
    // missing or malformed, and compute its exact SPKI SHA-256 hash for WebView pinning.
    let cert_path = profile.youros_home.join("localhost.crt");
    let is_local_https = target_url.as_str().starts_with("https://127.0.0.1:");
    let pinned_spki_hash = if is_local_https {
        let cert_der = load_pinned_leaf_cert_der(&cert_path).map_err(|err| {
            format!("HTTPS local window requires a valid pinned localhost.crt: {err}")
        })?;
        let spki_hash = extract_cert_spki_sha256_base64(&cert_der)
            .map_err(|err| format!("Could not extract SPKI pin from localhost.crt: {err}"))?;
        Some(spki_hash)
    } else {
        None
    };

    #[cfg(target_os = "linux")]
    if is_local_https {
        // Fail closed before opening the window if GIO cannot load localhost.crt.
        let _ = gio::TlsCertificate::from_file(&cert_path).map_err(|err| {
            format!(
                "Could not load pinned localhost.crt '{}' for WebKitGTK: {err}",
                cert_path.display()
            )
        })?;
    }

    #[allow(unused_mut)]
    let mut builder =
        WebviewWindowBuilder::new(&app, "youros-app", WebviewUrl::External(target_url.clone()))
            .title("yourOS")
            .inner_size(1280.0, 820.0)
            .min_inner_size(920.0, 620.0)
            .resizable(true)
            .center()
            .initialization_script(&init_script);

    #[cfg(target_os = "windows")]
    if let Some(ref spki_hash) = pinned_spki_hash {
        // Use a dedicated profile-scoped WebView2 user data directory separate from "main"
        // so passing additional_browser_args never triggers ERROR_INVALID_STATE.
        builder = builder
            .data_directory(webview_app_data_dir(&profile))
            .additional_browser_args(&webview2_spki_pin_arg(spki_hash));
    }

    #[cfg(not(target_os = "windows"))]
    {
        let _ = &pinned_spki_hash;
    }

    let window = builder
        .build()
        .map_err(|err| format!("Could not open verified yourOS window: {err}"))?;

    #[cfg(target_os = "linux")]
    if is_local_https {
        use webkit2gtk::{WebContextExt, WebViewExt};
        let pin_cert_path = cert_path.clone();
        let reload_url = target_url.as_str().to_string();
        if let Err(err) = window.with_webview(move |webview| {
            let inner = webview.inner();
            if let Ok(cert) = gio::TlsCertificate::from_file(&pin_cert_path) {
                if let Some(ctx) = WebViewExt::context(&inner) {
                    WebContextExt::allow_tls_certificate_for_host(&ctx, &cert, "127.0.0.1");
                    WebViewExt::load_uri(&inner, &reload_url);
                }
            }
        }) {
            let _ = window.close();
            return Err(format!(
                "Could not apply WebKitGTK TLS certificate pinning: {err}"
            ));
        }
    }

    #[cfg(not(target_os = "linux"))]
    {
        let _ = (&window, &cert_path);
    }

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

/// Resolves the live desktop app version, preferring `bundle-manifest.json` `"version"`
/// when present and falling back to the runtime Tauri package version.
pub fn resolve_live_app_version(package_version: &str, bundle_manifest: Option<&Value>) -> String {
    if let Some(manifest_version) = bundle_manifest
        .and_then(|m| {
            m.get("version")
                .or_else(|| m.get("app_version"))
                .or_else(|| m.get("bundle_version"))
        })
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        return manifest_version.to_string();
    }
    let pkg = package_version.trim();
    if !pkg.is_empty() {
        return pkg.to_string();
    }
    env!("CARGO_PKG_VERSION").to_string()
}

fn build_diagnostic_bundle_for_profile(
    profile: &RuntimeProfile,
    app_version: String,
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
        app_version,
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
    let package_version = app.package_info().version.to_string();
    let app_version = resolve_live_app_version(&package_version, bundle_manifest.as_ref());

    let bundle = tauri::async_runtime::spawn_blocking(move || {
        build_diagnostic_bundle_for_profile(
            &profile,
            app_version,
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

/// Parses the JSON response from `GET /api/notifications` (either a top-level array or
/// `{ "notifications": [...] }`) into typed notification items.
pub fn parse_notifications_payload(value: &Value) -> Vec<EngineNotificationItem> {
    let raw_items = if let Some(arr) = value.as_array() {
        arr
    } else if let Some(arr) = value.get("notifications").and_then(Value::as_array) {
        arr
    } else {
        return Vec::new();
    };

    raw_items
        .iter()
        .filter_map(|entry| serde_json::from_value::<EngineNotificationItem>(entry.clone()).ok())
        .collect()
}

fn spawn_notification_consumer(app: AppHandle) {
    let _ = std::thread::Builder::new()
        .name("youros-notifications".to_string())
        .spawn(move || {
            let mut dedup = NotificationDeduplicator::default();
            let mut poll_secs: u64 = 6;

            loop {
                let mut succeeded = false;
                if let Some(state) = app.try_state::<ShellState>() {
                    if let Ok(profile) = state.validated_profile() {
                        let (port, use_https, cert_path) =
                            resolve_local_engine_target(profile, &state);
                        if let Ok(payload) = local_engine_json_request(
                            port,
                            use_https,
                            Some(&cert_path),
                            "GET",
                            "/api/notifications",
                            None,
                            Duration::from_secs(2),
                        ) {
                            succeeded = true;
                            let items = parse_notifications_payload(&payload);
                            if !dedup.has_seeded_snapshot {
                                dedup.ingest_snapshot(&items);
                            } else {
                                let (is_focused, active_path) = app
                                    .get_webview_window("youros-app")
                                    .map(|win| {
                                        let focused = win.is_focused().unwrap_or(false);
                                        let path = win
                                            .url()
                                            .ok()
                                            .map(|u| u.path().to_string())
                                            .unwrap_or_else(|| "/".to_string());
                                        (focused, path)
                                    })
                                    .unwrap_or((false, "/".to_string()));

                                // Backend returns newest first; evaluate oldest-to-newest so
                                // the high-water timestamp advances in chronological order.
                                for item in items.iter().rev() {
                                    if let Some(delivered) = dedup.evaluate_live_event(
                                        item,
                                        is_focused,
                                        &active_path,
                                        None,
                                    ) {
                                        let title = if delivered.title.trim().is_empty() {
                                            "yourOS".to_string()
                                        } else {
                                            delivered.title.clone()
                                        };
                                        let mut notif = app.notification().builder().title(&title);
                                        if !delivered.body.trim().is_empty() {
                                            notif = notif.body(&delivered.body);
                                        }
                                        let _ = notif.show();
                                    }
                                }
                            }
                        }
                    }
                }

                poll_secs = if succeeded {
                    6
                } else {
                    poll_secs.saturating_mul(2).clamp(6, 30)
                };
                std::thread::sleep(Duration::from_secs(poll_secs));
            }
        });
}

#[cfg(target_os = "linux")]
fn register_background_service_blocking(
    profile: &RuntimeProfile,
    bundle_root: &Path,
) -> Result<Value, String> {
    let existing_path = env::var("PATH").ok();
    let launch_spec = build_bundled_engine_spec(
        bundle_root,
        profile,
        DesktopPlatform::Linux,
        existing_path.as_deref(),
        None,
    );
    let mut exec_parts = Vec::with_capacity(1 + launch_spec.args.len());
    exec_parts.push(format!("\"{}\"", launch_spec.executable.display()));
    for arg in &launch_spec.args {
        exec_parts.push(format!("\"{}\"", arg.replace('"', "\\\"")));
    }
    let unit_spec = crate::supervisor::LinuxSystemdUnitSpec {
        description: match profile.mode {
            RuntimeMode::Release => "yourOS local engine".to_string(),
            RuntimeMode::Development => "yourOS local engine (Dev)".to_string(),
        },
        exec_start: exec_parts.join(" "),
        working_dir: launch_spec.cwd.to_string_lossy().into_owned(),
        restart_sec: 5,
        start_limit_burst: 5,
        start_limit_interval_sec: 60,
    };
    let unit_content = crate::supervisor::generate_linux_systemd_unit(profile, &unit_spec)?;
    let unit_name = crate::supervisor::linux_engine_unit_name(profile);

    let config_dir = env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| detect_user_home().join(".config"));
    let systemd_dir = config_dir.join("systemd").join("user");
    std::fs::create_dir_all(&systemd_dir).map_err(|err| {
        format!(
            "Could not create systemd user directory '{}': {err}",
            systemd_dir.display()
        )
    })?;
    let unit_path = systemd_dir.join(unit_name);
    std::fs::write(&unit_path, unit_content)
        .map_err(|err| format!("Could not write systemd unit '{}': {err}", unit_path.display()))?;

    if let Ok(exe_path) = env::current_exe() {
        let autostart_path =
            crate::supervisor::linux_autostart_desktop_path(profile, &config_dir);
        if let Some(parent) = autostart_path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let desktop_entry =
            crate::supervisor::generate_linux_autostart_desktop_entry(profile, &exe_path);
        let _ = std::fs::write(&autostart_path, desktop_entry);
    }

    let _ = clear_intentional_stop_marker(profile);
    let _ = Command::new("systemctl")
        .args(["--user", "daemon-reload"])
        .status();
    let enable_ok = Command::new("systemctl")
        .args(["--user", "enable", "--now", unit_name])
        .status()
        .map(|s| s.success())
        .unwrap_or(false);

    if !enable_ok {
        return Err(format!(
            "Wrote systemd unit '{}' but 'systemctl --user enable --now {unit_name}' failed.",
            unit_path.display()
        ));
    }

    Ok(json!({
        "ok": true,
        "platform": "linux",
        "serviceLabel": unit_name,
        "unitPath": unit_path.to_string_lossy(),
        "message": format!("Registered and started systemd user service {unit_name}.")
    }))
}

pub fn windows_run_registry_add_args(profile: &RuntimeProfile, exe_path: &Path) -> Vec<String> {
    let run_value_name = crate::supervisor::windows_run_registry_value_name(profile);
    let quoted_exe = format!("\"{}\"", exe_path.to_string_lossy());
    vec![
        "add".to_string(),
        crate::supervisor::WINDOWS_RUN_REGISTRY_KEY.to_string(),
        "/v".to_string(),
        run_value_name.to_string(),
        "/t".to_string(),
        "REG_SZ".to_string(),
        "/d".to_string(),
        quoted_exe,
        "/f".to_string(),
    ]
}

#[cfg(target_os = "windows")]
fn register_background_service_blocking(
    profile: &RuntimeProfile,
    bundle_root: &Path,
) -> Result<Value, String> {
    use std::os::windows::process::CommandExt;

    let existing_path = env::var("PATH").ok();
    let launch_spec = build_bundled_engine_spec(
        bundle_root,
        profile,
        DesktopPlatform::Windows,
        existing_path.as_deref(),
        None,
    );
    let task_name = crate::supervisor::windows_backend_task_name(profile).to_string();
    let user_id = env::var("USERDOMAIN")
        .ok()
        .zip(env::var("USERNAME").ok())
        .map(|(dom, usr)| format!("{dom}\\{usr}"))
        .or_else(|| env::var("USERNAME").ok())
        .unwrap_or_else(|| "CurrentUser".to_string());
    let arguments = launch_spec
        .args
        .iter()
        .map(|arg| {
            if arg.contains(' ') {
                format!("\"{arg}\"")
            } else {
                arg.clone()
            }
        })
        .collect::<Vec<_>>()
        .join(" ");

    let task_spec = crate::supervisor::WindowsTaskSpec {
        task_name: task_name.clone(),
        description: match profile.mode {
            RuntimeMode::Release => "Runs the yourOS local engine in the background.".to_string(),
            RuntimeMode::Development => {
                "Runs the yourOS dev local engine in the background.".to_string()
            }
        },
        user_id,
        command: launch_spec.executable.to_string_lossy().into_owned(),
        arguments,
        working_dir: launch_spec.cwd.to_string_lossy().into_owned(),
        at_logon: true,
        restart_interval: Some("PT1M".to_string()),
        restart_count: 3,
    };
    let xml = crate::supervisor::generate_windows_task_xml(profile, &task_spec)?;
    std::fs::create_dir_all(&profile.youros_home).map_err(|err| {
        format!(
            "Could not create profile directory '{}': {err}",
            profile.youros_home.display()
        )
    })?;
    let xml_path = profile.youros_home.join("youros-backend-task.xml");
    let mut utf16_bytes = vec![0xFFu8, 0xFEu8];
    for unit in xml.encode_utf16() {
        utf16_bytes.extend_from_slice(&unit.to_le_bytes());
    }
    std::fs::write(&xml_path, utf16_bytes)
        .map_err(|err| format!("Could not write Windows task XML '{}': {err}", xml_path.display()))?;

    let _ = clear_intentional_stop_marker(profile);
    let create_ok = Command::new("schtasks")
        .args([
            "/Create",
            "/TN",
            &task_name,
            "/XML",
            &xml_path.to_string_lossy(),
            "/F",
        ])
        .creation_flags(CREATE_NO_WINDOW)
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    if !create_ok {
        return Err(format!(
            "Could not register Windows Scheduled Task '{task_name}'."
        ));
    }

    if let Ok(exe_path) = env::current_exe() {
        let reg_args = windows_run_registry_add_args(profile, &exe_path);
        let _ = Command::new("reg.exe")
            .args(&reg_args)
            .creation_flags(CREATE_NO_WINDOW)
            .status();
    }

    let _ = Command::new("schtasks")
        .args(["/Run", "/TN", &task_name])
        .creation_flags(CREATE_NO_WINDOW)
        .status();

    Ok(json!({
        "ok": true,
        "platform": "windows",
        "serviceLabel": task_name,
        "xmlPath": xml_path.to_string_lossy(),
        "runRegistryValue": crate::supervisor::windows_run_registry_value_name(profile),
        "message": format!("Registered and started Windows Scheduled Task {task_name}.")
    }))
}

#[cfg(not(any(target_os = "linux", target_os = "windows")))]
fn register_background_service_blocking(
    _profile: &RuntimeProfile,
    _bundle_root: &Path,
) -> Result<Value, String> {
    Ok(json!({
        "ok": false,
        "supported": false,
        "message": "Background service registration is supported on Linux (systemd user service) and Windows (Scheduled Task)."
    }))
}

#[tauri::command]
async fn register_background_service(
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
        register_background_service_blocking(&profile, &bundle_root)
    })
    .await
    .map_err(|err| format!("Background service registration task failed: {err}"))?
}

fn check_engine_idle_before_migration(
    profile: &RuntimeProfile,
    state: &ShellState,
) -> Result<(), String> {
    let owner_path = profile.engine_owner_record_path();
    let owner = read_engine_owner_record(&owner_path).ok();
    let owner_alive = owner
        .as_ref()
        .map(|rec| is_local_pid_alive(rec.pid))
        .unwrap_or(false);
    if !owner_alive {
        return Ok(());
    }

    let (port, use_https, cert_path) = resolve_local_engine_target(profile, state);
    let resp = local_engine_json_request(
        port,
        use_https,
        Some(&cert_path),
        "GET",
        "/api/menubar/lifecycle-check",
        None,
        Duration::from_secs(2),
    )
    .map_err(|err| {
        format!("Could not verify whether active agents or approvals are running ({err}).")
    })?;
    let outcome = parse_lifecycle_check_response(&resp);
    if !outcome.safe {
        return Err(outcome.reason.unwrap_or_else(|| {
            "Active agents or pending approvals are in progress. Wait until the engine is idle before switching."
                .to_string()
        }));
    }
    Ok(())
}

fn terminate_local_pid_gracefully(pid: u32) -> Result<(), String> {
    if pid == 0 || !is_local_pid_alive(pid) {
        return Ok(());
    }

    #[cfg(unix)]
    {
        let _ = Command::new("kill")
            .args(["-TERM", &pid.to_string()])
            .status();
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let _ = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .creation_flags(CREATE_NO_WINDOW)
            .status();
    }

    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline {
        if !is_local_pid_alive(pid) {
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(150));
    }

    if is_local_pid_alive(pid) {
        Err(format!("Process {pid} did not stop within 5 seconds."))
    } else {
        Ok(())
    }
}

pub fn migration_service_backup_dir(profile: &RuntimeProfile) -> PathBuf {
    profile.youros_home.join("migration_service_backup")
}

pub fn windows_task_backup_filename(task_name: &str) -> String {
    let sanitized: String = task_name
        .trim_start_matches('\\')
        .chars()
        .map(|ch| {
            if ch.is_ascii_alphanumeric() || ch == '-' || ch == '_' {
                ch
            } else {
                '_'
            }
        })
        .collect();
    format!("{sanitized}.xml")
}

pub fn backup_linux_systemd_units_in_dir(
    systemd_user_dir: &Path,
    backup_dir: &Path,
) -> Result<Vec<PathBuf>, String> {
    if !systemd_user_dir.is_dir() {
        return Ok(Vec::new());
    }
    let entries = std::fs::read_dir(systemd_user_dir).map_err(|err| {
        format!(
            "Could not read systemd user directory '{}': {err}",
            systemd_user_dir.display()
        )
    })?;
    let mut copied = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if name.starts_with("youros-engine") && name.ends_with(".service") {
            std::fs::create_dir_all(backup_dir).map_err(|err| {
                format!(
                    "Could not create migration service backup directory '{}': {err}",
                    backup_dir.display()
                )
            })?;
            let dest = backup_dir.join(name);
            std::fs::copy(&path, &dest).map_err(|err| {
                format!(
                    "Could not back up systemd unit '{}' to '{}': {err}",
                    path.display(),
                    dest.display()
                )
            })?;
            copied.push(dest);
        }
    }
    Ok(copied)
}

pub fn restore_linux_systemd_units_from_backup(
    backup_dir: &Path,
    systemd_user_dir: &Path,
) -> Result<Vec<String>, String> {
    if !backup_dir.is_dir() {
        return Ok(Vec::new());
    }
    let entries = std::fs::read_dir(backup_dir).map_err(|err| {
        format!(
            "Could not read migration service backup directory '{}': {err}",
            backup_dir.display()
        )
    })?;
    let mut restored_names = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if name.starts_with("youros-engine") && name.ends_with(".service") {
            std::fs::create_dir_all(systemd_user_dir).map_err(|err| {
                format!(
                    "Could not create systemd user directory '{}': {err}",
                    systemd_user_dir.display()
                )
            })?;
            let dest = systemd_user_dir.join(name);
            std::fs::copy(&path, &dest).map_err(|err| {
                format!(
                    "Could not restore systemd unit '{}' to '{}': {err}",
                    path.display(),
                    dest.display()
                )
            })?;
            restored_names.push(name.to_string());
        }
    }
    Ok(restored_names)
}

#[cfg(target_os = "linux")]
fn backup_existing_terminal_service_definitions(profile: &RuntimeProfile) -> Result<(), String> {
    let config_dir = env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| detect_user_home().join(".config"));
    let systemd_dir = config_dir.join("systemd").join("user");
    let backup_dir = migration_service_backup_dir(profile);
    let _ = backup_linux_systemd_units_in_dir(&systemd_dir, &backup_dir)?;
    Ok(())
}

#[cfg(target_os = "windows")]
fn backup_existing_terminal_service_definitions(profile: &RuntimeProfile) -> Result<(), String> {
    use std::os::windows::process::CommandExt;
    let backup_dir = migration_service_backup_dir(profile);
    let labels = [
        crate::supervisor::windows_backend_task_name(profile),
        crate::supervisor::windows_watchdog_task_name(profile),
    ];
    for label in labels {
        let Ok(output) = Command::new("schtasks")
            .args(["/Query", "/TN", label, "/XML"])
            .creation_flags(CREATE_NO_WINDOW)
            .output()
        else {
            continue;
        };
        if output.status.success() && !output.stdout.is_empty() {
            std::fs::create_dir_all(&backup_dir).map_err(|err| {
                format!(
                    "Could not create migration service backup directory '{}': {err}",
                    backup_dir.display()
                )
            })?;
            let dest = backup_dir.join(windows_task_backup_filename(label));
            std::fs::write(&dest, &output.stdout).map_err(|err| {
                format!(
                    "Could not save Windows Scheduled Task XML backup '{}': {err}",
                    dest.display()
                )
            })?;
        }
    }
    Ok(())
}

#[cfg(not(any(target_os = "linux", target_os = "windows")))]
fn backup_existing_terminal_service_definitions(_profile: &RuntimeProfile) -> Result<(), String> {
    Ok(())
}

fn build_profile_service_backup(profile: &RuntimeProfile) -> ServiceBackup {
    #[cfg(target_os = "linux")]
    {
        ServiceBackup {
            plist_path: None,
            windows_task_prefix: None,
            windows_task_names: Vec::new(),
            systemd_unit_name: Some(crate::supervisor::linux_engine_unit_name(profile).to_string()),
        }
    }
    #[cfg(target_os = "windows")]
    {
        let prefix = match profile.mode {
            RuntimeMode::Release => r"\yourOS".to_string(),
            RuntimeMode::Development => r"\yourOS-Dev".to_string(),
        };
        ServiceBackup {
            plist_path: None,
            windows_task_prefix: Some(prefix),
            windows_task_names: vec![
                crate::supervisor::windows_backend_task_name(profile).to_string(),
                crate::supervisor::windows_watchdog_task_name(profile).to_string(),
            ],
            systemd_unit_name: None,
        }
    }
    #[cfg(not(any(target_os = "linux", target_os = "windows")))]
    {
        let _ = profile;
        ServiceBackup::default()
    }
}

struct DesktopMigrationHooks {
    app: AppHandle,
    profile: RuntimeProfile,
    bundle_root: PathBuf,
}

impl MigrationHooks for DesktopMigrationHooks {
    fn stop_terminal_engine(&self) -> Result<(), String> {
        let Some(state) = self.app.try_state::<ShellState>() else {
            return Err("Desktop shell state is unavailable.".to_string());
        };
        check_engine_idle_before_migration(&self.profile, &state)?;

        let owner_path = self.profile.engine_owner_record_path();
        if let Ok(owner) = read_engine_owner_record(&owner_path) {
            if is_terminal_engine_owner(&owner) {
                terminate_local_pid_gracefully(owner.pid)?;
            }
        }
        Ok(())
    }

    fn register_desktop_engine(&self) -> Result<(), String> {
        let _ = clear_intentional_stop_marker(&self.profile);
        let backup_dir = migration_service_backup_dir(&self.profile);
        let has_saved_backup = backup_dir
            .read_dir()
            .map(|mut it| it.next().is_some())
            .unwrap_or(false);
        if !has_saved_backup {
            let _ = backup_existing_terminal_service_definitions(&self.profile);
        }
        if cfg!(any(target_os = "linux", target_os = "windows")) {
            if let Ok(res) = register_background_service_blocking(&self.profile, &self.bundle_root)
            {
                if res.get("ok").and_then(Value::as_bool) == Some(true) {
                    return Ok(());
                }
            }
        }
        let Some(state) = self.app.try_state::<ShellState>() else {
            return Err("Desktop shell state is unavailable.".to_string());
        };
        launch_bundled_engine_internal(&self.app, &state)?;
        Ok(())
    }

    fn verify_desktop_engine(&self) -> Result<(), String> {
        let deadline = Instant::now() + Duration::from_secs(15);
        let mut last_message = "Timed out waiting for bundled engine verification.".to_string();
        while Instant::now() < deadline {
            let (status, verified_origin) = probe_local_engine_blocking(&self.profile);
            if status.ready {
                if let (Some(origin), Some(state)) =
                    (verified_origin, self.app.try_state::<ShellState>())
                {
                    if let Ok(mut gate) = state.bridge_gate.lock() {
                        gate.unlock(origin);
                    }
                }
                return Ok(());
            }
            last_message = status.message;
            std::thread::sleep(Duration::from_millis(500));
        }
        Err(last_message)
    }

    fn unregister_desktop_engine(&self) -> Result<(), String> {
        #[cfg(target_os = "linux")]
        {
            let unit = crate::supervisor::linux_engine_unit_name(&self.profile);
            let _ = Command::new("systemctl")
                .args(["--user", "disable", "--now", unit])
                .status();
        }
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            let task_name = crate::supervisor::windows_backend_task_name(&self.profile);
            let _ = Command::new("schtasks")
                .args(["/End", "/TN", task_name])
                .creation_flags(CREATE_NO_WINDOW)
                .status();
            let _ = Command::new("schtasks")
                .args(["/Delete", "/TN", task_name, "/F"])
                .creation_flags(CREATE_NO_WINDOW)
                .status();
        }
        if let Some(state) = self.app.try_state::<ShellState>() {
            if let Ok(mut slot) = state.engine_child.lock() {
                if let Some(mut child) = slot.take() {
                    let _ = child.kill();
                    let _ = child.wait();
                }
            }
        }
        Ok(())
    }

    fn restore_terminal_engine(&self, backup: &ServiceBackup) -> Result<(), String> {
        let _ = clear_intentional_stop_marker(&self.profile);
        let backup_dir = migration_service_backup_dir(&self.profile);

        #[cfg(target_os = "linux")]
        {
            let config_dir = env::var_os("XDG_CONFIG_HOME")
                .map(PathBuf::from)
                .unwrap_or_else(|| detect_user_home().join(".config"));
            let systemd_dir = config_dir.join("systemd").join("user");
            let restored = restore_linux_systemd_units_from_backup(&backup_dir, &systemd_dir)?;
            let target_unit = backup
                .systemd_unit_name
                .as_deref()
                .unwrap_or_else(|| crate::supervisor::linux_engine_unit_name(&self.profile));
            if !restored.is_empty() || systemd_dir.join(target_unit).is_file() {
                let _ = Command::new("systemctl")
                    .args(["--user", "daemon-reload"])
                    .status();
                let enable_ok = Command::new("systemctl")
                    .args(["--user", "enable", "--now", target_unit])
                    .status()
                    .map(|s| s.success())
                    .unwrap_or(false);
                if !enable_ok {
                    return Err(format!(
                        "Restored systemd unit '{target_unit}' but 'systemctl --user enable --now {target_unit}' failed."
                    ));
                }
            }
        }

        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            let task_names: Vec<String> = if backup.windows_task_names.is_empty() {
                vec![crate::supervisor::windows_backend_task_name(&self.profile).to_string()]
            } else {
                backup.windows_task_names.clone()
            };
            for label in task_names {
                let saved_xml = backup_dir.join(windows_task_backup_filename(&label));
                if !saved_xml.is_file() {
                    continue;
                }
                let create_ok = Command::new("schtasks")
                    .args([
                        "/Create",
                        "/TN",
                        &label,
                        "/XML",
                        &saved_xml.to_string_lossy(),
                        "/F",
                    ])
                    .creation_flags(CREATE_NO_WINDOW)
                    .status()
                    .map(|s| s.success())
                    .unwrap_or(false);
                if !create_ok {
                    return Err(format!(
                        "Could not restore Windows Scheduled Task '{label}' from backup XML."
                    ));
                }
                let run_ok = Command::new("schtasks")
                    .args(["/Run", "/TN", &label])
                    .creation_flags(CREATE_NO_WINDOW)
                    .status()
                    .map(|s| s.success())
                    .unwrap_or(false);
                if !run_ok {
                    return Err(format!(
                        "Restored Windows Scheduled Task '{label}' but could not start it."
                    ));
                }
            }
        }

        #[cfg(not(any(target_os = "linux", target_os = "windows")))]
        {
            let _ = (backup, backup_dir);
        }

        Ok(())
    }
}

fn spawn_startup_migration_recovery(app: AppHandle) {
    let _ = std::thread::Builder::new()
        .name("youros-migration-recovery".to_string())
        .spawn(move || {
            let Some(state) = app.try_state::<ShellState>() else {
                return;
            };
            let Ok(profile) = state.validated_profile() else {
                return;
            };
            let Ok(Some(journal)) = read_migration_journal(profile) else {
                return;
            };
            if matches!(
                journal.phase,
                MigrationPhase::Completed | MigrationPhase::RolledBack
            ) {
                return;
            }
            let Ok(resource_dir) = app.path().resource_dir() else {
                return;
            };
            let hooks = DesktopMigrationHooks {
                app: app.clone(),
                profile: profile.clone(),
                bundle_root: resource_dir.join("bundle"),
            };
            let _ = recover_interrupted_migration(profile, &hooks);
        });
}

#[tauri::command]
async fn migrate_terminal_engine(
    app: AppHandle,
    state: State<'_, ShellState>,
) -> Result<Value, String> {
    let profile = state.validated_profile()?.clone();
    let resource_dir = app
        .path()
        .resource_dir()
        .map_err(|err| format!("Could not resolve desktop resource directory: {err}"))?;
    let bundle_root = resource_dir.join("bundle");
    let app_handle = app.clone();

    tauri::async_runtime::spawn_blocking(move || {
        if let Some(shell_state) = app_handle.try_state::<ShellState>() {
            if let Err(reason) = check_engine_idle_before_migration(&profile, &shell_state) {
                return Ok(json!({
                    "ok": false,
                    "deferred": true,
                    "message": reason
                }));
            }
        }

        let hooks = DesktopMigrationHooks {
            app: app_handle,
            profile: profile.clone(),
            bundle_root,
        };
        let migration_id = format!("mig-{}", now_unix_millis_string());
        let _ = backup_existing_terminal_service_definitions(&profile);
        let backup = build_profile_service_backup(&profile);

        match run_migration(&profile, migration_id, backup, &hooks) {
            Ok(journal) => Ok(json!({
                "ok": true,
                "deferred": false,
                "phase": journal.phase,
                "migrationId": journal.migration_id,
                "message": "Switched to the Desktop App Engine. Your backup journal is saved locally so you can revert to the terminal engine at any time."
            })),
            Err(err) => Ok(json!({
                "ok": false,
                "deferred": false,
                "message": format!("Migration could not complete and was rolled back safely: {err}")
            })),
        }
    })
    .await
    .map_err(|err| format!("Terminal migration task failed: {err}"))?
}

#[tauri::command]
async fn revert_to_terminal_engine(
    app: AppHandle,
    state: State<'_, ShellState>,
) -> Result<Value, String> {
    let profile = state.validated_profile()?.clone();
    let resource_dir = app
        .path()
        .resource_dir()
        .map_err(|err| format!("Could not resolve desktop resource directory: {err}"))?;
    let bundle_root = resource_dir.join("bundle");
    let app_handle = app.clone();

    tauri::async_runtime::spawn_blocking(move || {
        if let Some(shell_state) = app_handle.try_state::<ShellState>() {
            if let Err(reason) = check_engine_idle_before_migration(&profile, &shell_state) {
                return Ok(json!({
                    "ok": false,
                    "deferred": true,
                    "message": reason
                }));
            }
        }

        let hooks = DesktopMigrationHooks {
            app: app_handle,
            profile: profile.clone(),
            bundle_root,
        };
        let existing_journal = read_migration_journal(&profile).ok().flatten();
        let backup = existing_journal
            .as_ref()
            .map(|j| j.service_backup.clone())
            .unwrap_or_else(|| build_profile_service_backup(&profile));

        hooks.unregister_desktop_engine()?;
        hooks.restore_terminal_engine(&backup)?;

        let mut journal = existing_journal.unwrap_or_else(|| {
            MigrationJournal::new(
                &profile,
                format!("revert-{}", now_unix_millis_string()),
                backup,
            )
        });
        journal.phase = MigrationPhase::RolledBack;
        journal.updated_at = now_unix_seconds_string();
        journal.last_error = None;
        journal.phase_history.push(json!({
            "phase": MigrationPhase::RolledBack,
            "at": journal.updated_at,
            "detail": "User reverted from Desktop App Engine to terminal engine."
        }));
        write_migration_journal(&profile, &journal)?;

        Ok(json!({
            "ok": true,
            "deferred": false,
            "phase": journal.phase,
            "message": "Reverted to terminal engine management. Your workspace data was preserved; you can start the terminal engine anytime."
        }))
    })
    .await
    .map_err(|err| format!("Revert to terminal engine task failed: {err}"))?
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct SignedUpdateCandidate {
    pub manifest_text: String,
    pub envelope: ReleaseSignatureEnvelope,
}

/// Evaluates a signed release manifest candidate against the provided key registry
/// and current desktop version using strict Ed25519 signature verification and SemVer
/// upgrade/channel rules. Fails closed when the registry has no embedded production keys.
pub fn evaluate_desktop_update_verification(
    current_version: &str,
    registry: &ReleaseKeyRegistry,
    candidate: Option<&SignedUpdateCandidate>,
    platform: DesktopPlatform,
) -> Value {
    if registry.is_empty() {
        return json!({
            "signatureVerified": false,
            "upgradeAvailable": false,
            "reason": "production_release_keys_not_embedded",
            "detail": "Production release signing keys are not embedded in this build; signed manifest verification fails closed."
        });
    }

    let Some(cand) = candidate else {
        return json!({
            "signatureVerified": false,
            "upgradeAvailable": false,
            "reason": "no_signed_manifest_provided",
            "detail": "Release signing keys are embedded; provide a signed SHA256SUMS manifest and signature envelope to verify a release candidate."
        });
    };

    let verified_key = match verify_signed_checksums_manifest(
        cand.manifest_text.as_bytes(),
        &cand.envelope,
        registry,
        platform.as_str(),
    ) {
        Ok(key) => key,
        Err(err) => {
            return json!({
                "signatureVerified": false,
                "upgradeAvailable": false,
                "reason": "signature_verification_failed",
                "detail": err.to_string()
            });
        }
    };

    let current_semver = match SemVer::parse(current_version) {
        Ok(v) => v,
        Err(err) => {
            return json!({
                "signatureVerified": true,
                "verifiedKeyId": verified_key.key_id,
                "upgradeAvailable": false,
                "reason": "invalid_current_version",
                "detail": err.to_string()
            });
        }
    };
    let candidate_semver = match SemVer::parse(&cand.envelope.actual_tag) {
        Ok(v) => v,
        Err(err) => {
            return json!({
                "signatureVerified": true,
                "verifiedKeyId": verified_key.key_id,
                "upgradeAvailable": false,
                "reason": "invalid_candidate_version",
                "detail": err.to_string()
            });
        }
    };

    match validate_upgrade_candidate(
        &current_semver,
        &candidate_semver,
        cand.envelope.allowed_channel,
    ) {
        Ok(upgrade_available) => json!({
            "signatureVerified": true,
            "verifiedKeyId": verified_key.key_id,
            "candidateVersion": candidate_semver.to_string(),
            "upgradeAvailable": upgrade_available,
            "reason": Value::Null
        }),
        Err(err) => json!({
            "signatureVerified": true,
            "verifiedKeyId": verified_key.key_id,
            "candidateVersion": candidate_semver.to_string(),
            "upgradeAvailable": false,
            "reason": "upgrade_candidate_rejected",
            "detail": err.to_string()
        }),
    }
}

#[tauri::command]
async fn check_for_desktop_updates(
    app: AppHandle,
    state: State<'_, ShellState>,
    force_override: Option<bool>,
    candidate: Option<SignedUpdateCandidate>,
    open_releases_page: Option<bool>,
) -> Result<Value, String> {
    let profile = state.validated_profile()?.clone();
    let bundle_manifest = load_bundle_manifest_json(&app);
    let package_version = app.package_info().version.to_string();
    let current_version = resolve_live_app_version(&package_version, bundle_manifest.as_ref());
    let (port, use_https, cert_path) = resolve_local_engine_target(&profile, &state);
    let user_override = force_override.unwrap_or(false);
    let should_open_releases = open_releases_page.unwrap_or(false);

    tauri::async_runtime::spawn_blocking(move || {
        let registry = ReleaseKeyRegistry::embedded_production();
        let verification = evaluate_desktop_update_verification(
            &current_version,
            &registry,
            candidate.as_ref(),
            DesktopPlatform::current(),
        );
        let signature_verified = verification
            .get("signatureVerified")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let upgrade_available = verification
            .get("upgradeAvailable")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let verification_reason = verification
            .get("reason")
            .and_then(Value::as_str)
            .map(str::to_string);

        let lifecycle_status = local_engine_json_request(
            port,
            use_https,
            Some(&cert_path),
            "GET",
            "/api/menubar/lifecycle-check",
            None,
            Duration::from_secs(2),
        )
        .ok()
        .map(|val| {
            let parsed = parse_lifecycle_check_response(&val);
            LifecycleCheckStatus {
                safe: parsed.safe,
                requires_confirmation: val
                    .get("requires_confirmation")
                    .and_then(Value::as_bool)
                    .unwrap_or(!parsed.safe),
                running_agents: parsed.running_agents.min(u32::MAX as u64) as u32,
                pending_approvals: parsed.pending_approvals.min(u32::MAX as u64) as u32,
                warning: parsed.reason,
            }
        });

        let decision = evaluate_update_deferral(lifecycle_status.as_ref(), user_override);
        match decision {
            UpdateDeferralDecision::ProceedWithSelectiveBackup => {
                let mut opened_releases_page = false;
                if should_open_releases {
                    let releases_url = Url::parse(DESKTOP_RELEASES_URL)
                        .map_err(|err| format!("Invalid desktop releases URL: {err}"))?;
                    open_url_in_os_browser(&releases_url)?;
                    opened_releases_page = true;
                }
                let message = if signature_verified && upgrade_available {
                    format!(
                        "Running yourOS {current_version}. Verified signed update is ready and the engine is idle."
                    )
                } else if signature_verified {
                    format!(
                        "Running yourOS {current_version}. Release signature verified; you are up to date."
                    )
                } else if verification_reason.as_deref()
                    == Some("production_release_keys_not_embedded")
                {
                    format!(
                        "Running yourOS {current_version}. Engine is idle; automatic signed manifest verification is fail-closed because production release keys are not embedded in this build. You can open the official releases page to review updates."
                    )
                } else {
                    format!(
                        "Running yourOS {current_version}. Engine is idle and ready to review updates on the official releases page."
                    )
                };
                Ok(json!({
                    "ok": true,
                    "currentVersion": current_version,
                    "canUpdateNow": true,
                    "deferred": false,
                    "signatureVerified": signature_verified,
                    "upgradeAvailable": upgrade_available,
                    "reason": verification_reason,
                    "verification": verification,
                    "releasesUrl": DESKTOP_RELEASES_URL,
                    "openedReleasesPage": opened_releases_page,
                    "message": message
                }))
            }
            UpdateDeferralDecision::DeferUpdate { reason } => Ok(json!({
                "ok": true,
                "currentVersion": current_version,
                "canUpdateNow": false,
                "deferred": true,
                "signatureVerified": signature_verified,
                "upgradeAvailable": upgrade_available,
                "verification": verification,
                "releasesUrl": DESKTOP_RELEASES_URL,
                "openedReleasesPage": false,
                "reason": reason,
                "message": format!("Running yourOS {current_version}. {reason}")
            })),
        }
    })
    .await
    .map_err(|err| format!("Update check task failed: {err}"))?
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
            spawn_notification_consumer(app.handle().clone());
            spawn_startup_migration_recovery(app.handle().clone());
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
            repair_bundled_runtime,
            register_background_service,
            migrate_terminal_engine,
            revert_to_terminal_engine,
            check_for_desktop_updates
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
        assert!(
            !linux_env.contains_key("YOUROS_APP_VERSION"),
            "missing bundle-manifest.json must not fall back to 0.1.0"
        );
    }

    #[test]
    fn bundled_engine_spec_passes_app_version_from_manifest_and_uses_live_releases_url() {
        assert_eq!(
            DESKTOP_RELEASES_URL,
            "https://github.com/torimeyer/youros/releases"
        );

        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let bundle_root = env::temp_dir().join(format!(
            "youros-bundle-ver-test-{}-{nanos}",
            std::process::id()
        ));
        std::fs::create_dir_all(&bundle_root).expect("create temp bundle root");

        let user_home = PathBuf::from("/tmp/youros-bundle-ver-home");
        let profile = RuntimeProfile::development(&user_home);

        std::fs::write(
            bundle_root.join("bundle-manifest.json"),
            r#"{"version": "v5.20.2", "platform": "linux"}"#,
        )
        .expect("write manifest");

        let spec = build_bundled_engine_spec(
            &bundle_root,
            &profile,
            DesktopPlatform::Linux,
            Some("/usr/bin"),
            None,
        );
        let env_map: HashMap<_, _> = spec.env.into_iter().collect();
        assert_eq!(
            env_map.get("YOUROS_APP_VERSION").map(String::as_str),
            Some("5.20.2")
        );

        std::fs::write(
            bundle_root.join("bundle-manifest.json"),
            r#"{"version": "not-a-semver"}"#,
        )
        .expect("write invalid manifest");

        let bad_spec = build_bundled_engine_spec(
            &bundle_root,
            &profile,
            DesktopPlatform::Windows,
            None,
            None,
        );
        let bad_env: HashMap<_, _> = bad_spec.env.into_iter().collect();
        assert!(!bad_env.contains_key("YOUROS_APP_VERSION"));

        let _ = std::fs::remove_dir_all(&bundle_root);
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

        let manifest = Some(json!({ "version": "1.4.2", "python_relpath": "runtime/python/bin/python3.13" }));
        let app_version = resolve_live_app_version("0.1.0", manifest.as_ref());
        let bundle = build_diagnostic_bundle_for_profile(
            &dev,
            app_version,
            manifest.clone(),
            true,
            true,
            true,
            true,
        );
        assert_eq!(bundle.metadata.app_version, "1.4.2");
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

    #[test]
    fn live_app_version_prefers_bundle_manifest_then_package_version() {
        let with_version = json!({ "version": "2.3.1" });
        assert_eq!(
            resolve_live_app_version("2.3.0", Some(&with_version)),
            "2.3.1"
        );
        let without_version = json!({ "python_relpath": "runtime/python/bin/python3.13" });
        assert_eq!(
            resolve_live_app_version("2.3.0", Some(&without_version)),
            "2.3.0"
        );
        assert_eq!(resolve_live_app_version("2.3.0", None), "2.3.0");
    }

    #[test]
    fn webview2_https_pinning_uses_isolated_data_dir_and_spki_flag() {
        let root = PathBuf::from("/tmp/youros-spki-test");
        let dev = RuntimeProfile::development(&root);
        let release = RuntimeProfile::release(&root);

        assert_eq!(webview_app_data_dir(&dev), dev.youros_home.join("webview-app"));
        assert_eq!(
            webview_app_data_dir(&release),
            release.youros_home.join("webview-app")
        );
        assert_ne!(webview_app_data_dir(&dev), webview_app_data_dir(&release));
        assert_eq!(
            webview2_spki_pin_arg("AbCdEf123456="),
            "--ignore-certificate-errors-spki-list=AbCdEf123456="
        );
    }

    #[test]
    fn crash_restart_tracker_bounds_restarts_to_five_per_minute_with_backoff() {
        let mut tracker = CrashRestartTracker::default();
        let base = Instant::now();

        assert_eq!(
            tracker.record_and_allow_restart(base),
            Some(Duration::from_secs(1))
        );
        assert_eq!(
            tracker.record_and_allow_restart(base + Duration::from_secs(1)),
            Some(Duration::from_secs(2))
        );
        assert_eq!(
            tracker.record_and_allow_restart(base + Duration::from_secs(2)),
            Some(Duration::from_secs(4))
        );
        assert_eq!(
            tracker.record_and_allow_restart(base + Duration::from_secs(3)),
            Some(Duration::from_secs(8))
        );
        assert_eq!(
            tracker.record_and_allow_restart(base + Duration::from_secs(4)),
            Some(Duration::from_secs(15))
        );
        // 6th restart within 60s must be blocked.
        assert_eq!(
            tracker.record_and_allow_restart(base + Duration::from_secs(5)),
            None
        );

        // Once the 60s window passes, restarts are allowed again.
        tracker.reset_backoff();
        assert_eq!(
            tracker.record_and_allow_restart(base + Duration::from_secs(65)),
            Some(Duration::from_secs(1))
        );
    }

    #[test]
    fn notifications_payload_parser_handles_array_and_wrapped_object() {
        let arr_payload = json!([
            {
                "id": "n1",
                "type": "approval_needed",
                "title": "Approval needed",
                "body": "Agent requested access",
                "read": false,
                "created_at": "2027-01-01T12:00:00Z"
            }
        ]);
        let parsed = parse_notifications_payload(&arr_payload);
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].id, "n1");

        let wrapped_payload = json!({ "notifications": arr_payload });
        let parsed_wrapped = parse_notifications_payload(&wrapped_payload);
        assert_eq!(parsed_wrapped.len(), 1);
        assert_eq!(parsed_wrapped[0].id, "n1");
    }

    #[test]
    fn windows_run_registry_args_use_profile_value_name_and_quoted_exe() {
        let root = PathBuf::from("/tmp/youros-run-reg-test");
        let release = RuntimeProfile::release(&root);
        let dev = RuntimeProfile::development(&root);
        let exe = PathBuf::from(r"C:\Program Files\yourOS\youros-desktop.exe");

        let rel_args = windows_run_registry_add_args(&release, &exe);
        assert_eq!(
            rel_args,
            vec![
                "add",
                r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
                "/v",
                "yourOS",
                "/t",
                "REG_SZ",
                "/d",
                r#""C:\Program Files\yourOS\youros-desktop.exe""#,
                "/f",
            ]
        );

        let dev_args = windows_run_registry_add_args(&dev, &exe);
        assert_eq!(dev_args[3], "yourOS-Dev");
    }

    #[test]
    fn migration_service_backup_copies_and_restores_linux_units_and_sanitizes_windows_names() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let root = env::temp_dir().join(format!(
            "youros-mig-svc-backup-{}-{nanos}",
            std::process::id()
        ));
        let dev = RuntimeProfile::development(&root);
        let systemd_dir = root.join("systemd-user");
        let backup_dir = migration_service_backup_dir(&dev);
        std::fs::create_dir_all(&systemd_dir).unwrap();

        let unit_file = systemd_dir.join("youros-engine-dev.service");
        std::fs::write(&unit_file, "[Unit]\nDescription=Original Terminal Engine\n").unwrap();
        std::fs::write(systemd_dir.join("unrelated.service"), "[Unit]\n").unwrap();

        let copied = backup_linux_systemd_units_in_dir(&systemd_dir, &backup_dir).unwrap();
        assert_eq!(copied.len(), 1);
        assert_eq!(
            copied[0],
            backup_dir.join("youros-engine-dev.service")
        );
        assert!(!backup_dir.join("unrelated.service").exists());

        // Overwrite original unit as migration would, then restore from backup.
        std::fs::write(&unit_file, "[Unit]\nDescription=Desktop Overwritten\n").unwrap();
        let restored = restore_linux_systemd_units_from_backup(&backup_dir, &systemd_dir).unwrap();
        assert_eq!(restored, vec!["youros-engine-dev.service".to_string()]);
        assert_eq!(
            std::fs::read_to_string(&unit_file).unwrap(),
            "[Unit]\nDescription=Original Terminal Engine\n"
        );

        assert_eq!(
            windows_task_backup_filename(r"\yourOS\Backend"),
            "yourOS_Backend.xml"
        );
        assert_eq!(
            windows_task_backup_filename(r"\yourOS-Dev\Watchdog"),
            "yourOS-Dev_Watchdog.xml"
        );

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn desktop_update_verification_fails_closed_without_keys_and_verifies_signed_candidates() {
        use crate::updater::{ReleaseChannel, ReleaseSigningKey, SigningKeyStatus};
        use ed25519_dalek::{Signer, SigningKey};

        // Empty registry fails closed with explicit reason.
        let empty_registry = ReleaseKeyRegistry::new(vec![]);
        let fail_closed = evaluate_desktop_update_verification(
            "1.2.0",
            &empty_registry,
            None,
            DesktopPlatform::Linux,
        );
        assert_eq!(fail_closed["signatureVerified"], json!(false));
        assert_eq!(
            fail_closed["reason"],
            json!("production_release_keys_not_embedded")
        );

        // Embedded production registry has active key and rejects missing candidate safely.
        let prod_registry = ReleaseKeyRegistry::embedded_production();
        assert!(!prod_registry.is_empty());
        let no_candidate = evaluate_desktop_update_verification(
            "1.2.0",
            &prod_registry,
            None,
            DesktopPlatform::Linux,
        );
        assert_eq!(no_candidate["signatureVerified"], json!(false));
        assert_eq!(no_candidate["reason"], json!("no_signed_manifest_provided"));

        // Populated registry verifies a valid signed manifest + newer version.
        let sk = SigningKey::from_bytes(&[0x99u8; 32]);
        let registry = ReleaseKeyRegistry::new(vec![ReleaseSigningKey {
            key_id: "release-2027".to_string(),
            algorithm: "ed25519".to_string(),
            public_key_hex: hex::encode(sk.verifying_key().to_bytes()),
            status: SigningKeyStatus::Active,
        }]);
        let manifest = concat!(
            "# youros-release-tag: v1.3.0\n",
            "# youros-release-channel: stable\n",
            "# youros-release-platform: linux\n",
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  youros-desktop_1.3.0_amd64.deb\n"
        );
        let sig_hex = hex::encode(sk.sign(manifest.as_bytes()).to_bytes());
        let valid_candidate = SignedUpdateCandidate {
            manifest_text: manifest.to_string(),
            envelope: ReleaseSignatureEnvelope {
                key_id: "release-2027".to_string(),
                signature_hex: sig_hex,
                expected_tag: "v1.3.0".to_string(),
                actual_tag: "v1.3.0".to_string(),
                allowed_channel: ReleaseChannel::Stable,
            },
        };

        let verified = evaluate_desktop_update_verification(
            "1.2.0",
            &registry,
            Some(&valid_candidate),
            DesktopPlatform::Linux,
        );
        assert_eq!(verified["signatureVerified"], json!(true));
        assert_eq!(verified["upgradeAvailable"], json!(true));
        assert_eq!(verified["verifiedKeyId"], json!("release-2027"));

        // Downgrade is rejected even with a valid signature.
        let downgrade = evaluate_desktop_update_verification(
            "1.4.0",
            &registry,
            Some(&valid_candidate),
            DesktopPlatform::Linux,
        );
        assert_eq!(downgrade["signatureVerified"], json!(true));
        assert_eq!(downgrade["upgradeAvailable"], json!(false));
        assert_eq!(downgrade["reason"], json!("upgrade_candidate_rejected"));

        // Tampered manifest fails signature verification.
        let tampered = SignedUpdateCandidate {
            manifest_text: manifest.replace("1.3.0", "1.3.1"),
            envelope: valid_candidate.envelope,
        };
        let rejected = evaluate_desktop_update_verification(
            "1.2.0",
            &registry,
            Some(&tampered),
            DesktopPlatform::Linux,
        );
        assert_eq!(rejected["signatureVerified"], json!(false));
        assert_eq!(rejected["reason"], json!("signature_verification_failed"));
    }
}
