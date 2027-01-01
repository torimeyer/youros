use crate::engine_auth::{is_local_pid_alive, local_engine_json_request, read_engine_owner_record};
use crate::runtime_profile::RuntimeProfile;
use crate::supervisor::{
    clear_intentional_stop_marker, has_intentional_stop_marker, write_intentional_stop_marker,
};
use crate::ShellState;
use serde_json::{json, Value};
use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tauri::menu::{MenuBuilder, MenuItem, MenuItemBuilder, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_dialog::{DialogExt, MessageDialogKind};

pub const TRAY_ID: &str = "youros-tray";

pub struct TrayRuntimeState {
    pub status_item: Mutex<Option<MenuItem<tauri::Wry>>>,
}

impl TrayRuntimeState {
    pub fn new(status_item: MenuItem<tauri::Wry>) -> Self {
        Self {
            status_item: Mutex::new(Some(status_item)),
        }
    }

    pub fn set_status_text(&self, text: &str) {
        if let Ok(guard) = self.status_item.lock() {
            if let Some(ref item) = *guard {
                let _ = item.set_text(text);
            }
        }
    }
}

pub mod menu_ids {
    pub const STATUS_HEADER: &str = "tray_status_header";
    pub const OPEN_YOUROS: &str = "tray_open_youros";
    pub const QUICK_CAPTURE: &str = "tray_quick_capture";
    pub const REVIEW_APPROVALS: &str = "tray_review_approvals";
    pub const MOBILE_ACCESS: &str = "tray_mobile_access";
    pub const SETTINGS: &str = "tray_settings";
    pub const CHECK_FOR_UPDATES: &str = "tray_check_for_updates";
    pub const EXPORT_DIAGNOSTICS: &str = "tray_export_diagnostics";
    pub const RESTART_ENGINE: &str = "tray_restart_engine";
    pub const STOP_ENGINE: &str = "tray_stop_engine";
    pub const QUIT_INTERFACE: &str = "tray_quit_interface";
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TrayMenuEntry {
    pub id: &'static str,
    pub label: &'static str,
    pub enabled: bool,
}

/// Ordered tray menu entries mirroring `macos/App/MenuBarContentView.swift`.
pub const TRAY_MENU_ENTRIES: &[TrayMenuEntry] = &[
    TrayMenuEntry {
        id: menu_ids::STATUS_HEADER,
        label: "yourOS local engine",
        enabled: false,
    },
    TrayMenuEntry {
        id: menu_ids::OPEN_YOUROS,
        label: "Open yourOS",
        enabled: true,
    },
    TrayMenuEntry {
        id: menu_ids::QUICK_CAPTURE,
        label: "Quick Capture",
        enabled: true,
    },
    TrayMenuEntry {
        id: menu_ids::REVIEW_APPROVALS,
        label: "Review Approvals",
        enabled: true,
    },
    TrayMenuEntry {
        id: menu_ids::MOBILE_ACCESS,
        label: "Mobile Access",
        enabled: true,
    },
    TrayMenuEntry {
        id: menu_ids::SETTINGS,
        label: "Settings",
        enabled: true,
    },
    TrayMenuEntry {
        id: menu_ids::CHECK_FOR_UPDATES,
        label: "Check for Updates",
        enabled: true,
    },
    TrayMenuEntry {
        id: menu_ids::EXPORT_DIAGNOSTICS,
        label: "Export Diagnostic Report",
        enabled: true,
    },
    TrayMenuEntry {
        id: menu_ids::RESTART_ENGINE,
        label: "Restart Engine",
        enabled: true,
    },
    TrayMenuEntry {
        id: menu_ids::STOP_ENGINE,
        label: "Stop Engine",
        enabled: true,
    },
    TrayMenuEntry {
        id: menu_ids::QUIT_INTERFACE,
        label: "Quit Interface (Keep Agents Running)",
        enabled: true,
    },
];

/// Reports whether the host desktop environment accepted a system tray icon.
/// On Linux desktops without StatusNotifier/AppIndicator support, `supported`
/// is `false` so window close does not hide the app with no way back.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TrayAvailability {
    pub supported: bool,
    pub reason: Option<String>,
}

impl TrayAvailability {
    pub fn available() -> Self {
        Self {
            supported: true,
            reason: None,
        }
    }

    pub fn unavailable(reason: impl Into<String>) -> Self {
        Self {
            supported: false,
            reason: Some(reason.into()),
        }
    }
}

/// Returns `true` only when the system tray is active and hiding a closed
/// window will still leave the user an obvious way to reopen yourOS.
pub fn should_hide_on_close(availability: &TrayAvailability) -> bool {
    availability.supported
}

pub fn focus_or_show_primary_window(app: &AppHandle) {
    if let Some(app_window) = app.get_webview_window("youros-app") {
        let _ = app_window.show();
        let _ = app_window.unminimize();
        let _ = app_window.set_focus();
        return;
    }
    if let Some(main_window) = app.get_webview_window("main") {
        let _ = main_window.show();
        let _ = main_window.unminimize();
        let _ = main_window.set_focus();
        return;
    }
    crate::show_startup_diagnostics_window(app, None);
}

/// Maps tray menu item IDs to verified local app routes.
pub fn tray_navigation_route(item_id: &str) -> Option<&'static str> {
    match item_id {
        menu_ids::QUICK_CAPTURE => Some("/?quickCapture=1"),
        menu_ids::REVIEW_APPROVALS => Some("/agents"),
        menu_ids::MOBILE_ACCESS | menu_ids::SETTINGS => Some("/settings"),
        _ => None,
    }
}

/// Formats the live tray status header line from `/api/menubar/summary`.
pub fn format_tray_status_label(summary: Option<&Value>, intentional_stop: bool) -> String {
    let Some(val) = summary else {
        return if intentional_stop {
            "yourOS: Stopped".to_string()
        } else {
            "yourOS: Engine unreachable".to_string()
        };
    };

    let running_agents = val
        .get("running_agents")
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let pending_approvals = val
        .get("pending_approvals")
        .and_then(Value::as_u64)
        .unwrap_or(0);

    let mut parts = Vec::new();
    if running_agents > 0 {
        let noun = if running_agents == 1 {
            "agent"
        } else {
            "agents"
        };
        parts.push(format!("{running_agents} {noun}"));
    }
    if pending_approvals > 0 {
        let noun = if pending_approvals == 1 {
            "approval"
        } else {
            "approvals"
        };
        parts.push(format!("{pending_approvals} {noun}"));
    }

    if parts.is_empty() {
        "yourOS: Running".to_string()
    } else {
        format!("yourOS: Running ({})", parts.join(", "))
    }
}

/// Computes the next tray summary polling interval in seconds (4s when healthy,
/// exponential backoff capped at 30s on errors).
pub fn next_summary_poll_backoff(current_secs: u64, succeeded: bool) -> u64 {
    if succeeded {
        4
    } else {
        current_secs.saturating_mul(2).clamp(4, 30)
    }
}

fn focus_and_navigate_app_window(app: &AppHandle, route: &str) {
    if let Some(app_window) = app.get_webview_window("youros-app") {
        let _ = app_window.show();
        let _ = app_window.unminimize();
        let _ = app_window.set_focus();
        let route_json = serde_json::to_string(route).unwrap_or_else(|_| "\"/\"".to_string());
        let _ = app_window.eval(&format!("window.location.href = {route_json};"));
        return;
    }
    crate::show_startup_diagnostics_window(app, None);
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LifecycleCheckOutcome {
    pub running_agents: u64,
    pub pending_approvals: u64,
    pub safe: bool,
    pub reason: Option<String>,
}

/// Parse `/api/menubar/lifecycle-check` JSON fail-closed so active agents, pending
/// approvals, busy state, or missing explicit `"safe": true` always block Stop or Restart.
pub fn parse_lifecycle_check_response(value: &Value) -> LifecycleCheckOutcome {
    let running_agents = value
        .get("running_agents")
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let pending_approvals = value
        .get("pending_approvals")
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let requires_confirmation = value
        .get("requires_confirmation")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let busy = value.get("busy").and_then(Value::as_bool).unwrap_or(false);
    let explicit_safe = value.get("safe").and_then(Value::as_bool);
    let safe = explicit_safe == Some(true)
        && running_agents == 0
        && pending_approvals == 0
        && !requires_confirmation
        && !busy;
    let reason = if safe {
        None
    } else {
        value
            .get("warning")
            .or_else(|| value.get("detail"))
            .or_else(|| value.get("message"))
            .or_else(|| value.get("summary"))
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .map(str::to_string)
            .or_else(|| {
                if explicit_safe != Some(true)
                    && running_agents == 0
                    && pending_approvals == 0
                    && !busy
                {
                    Some(
                        "Could not confirm the local engine is idle; refusing unsafe action."
                            .to_string(),
                    )
                } else {
                    Some(format!(
                        "Cannot complete action while {running_agents} agent(s) are running and {pending_approvals} approval(s) are pending."
                    ))
                }
            })
    };

    LifecycleCheckOutcome {
        running_agents,
        pending_approvals,
        safe,
        reason,
    }
}

/// Argument list for `gdbus call` checking `org.kde.StatusNotifierWatcher`.
/// `--timeout 2` MUST precede `--method` because `gdbus call` uses strict option parsing.
pub const LINUX_GDBUS_WATCHER_ARGS: &[&str] = &[
    "call",
    "--session",
    "--dest",
    "org.freedesktop.DBus",
    "--object-path",
    "/org/freedesktop/DBus",
    "--timeout",
    "2",
    "--method",
    "org.freedesktop.DBus.NameHasOwner",
    "org.kde.StatusNotifierWatcher",
];

/// Parse output from `gdbus` (`(true,)`) or `dbus-send` (`boolean true`) for
/// `org.freedesktop.DBus.NameHasOwner`.
pub fn parse_dbus_name_has_owner_output(stdout: &str) -> bool {
    let normalized = stdout.trim().to_ascii_lowercase();
    normalized == "(true,)"
        || normalized == "true"
        || normalized.contains("boolean true")
        || normalized.starts_with("(true")
}

#[cfg(target_os = "linux")]
fn has_linux_status_notifier_watcher() -> bool {
    use std::process::Command;

    let gdbus_path = std::path::Path::new("/usr/bin/gdbus");
    if gdbus_path.is_file() {
        if let Ok(output) = Command::new(gdbus_path)
            .args(LINUX_GDBUS_WATCHER_ARGS)
            .output()
        {
            if output.status.success() {
                let stdout = String::from_utf8_lossy(&output.stdout);
                return parse_dbus_name_has_owner_output(&stdout);
            }
        }
    }

    let dbus_send_path = std::path::Path::new("/usr/bin/dbus-send");
    if dbus_send_path.is_file() {
        if let Ok(output) = Command::new(dbus_send_path)
            .args([
                "--session",
                "--print-reply=literal",
                "--reply-timeout=2000",
                "--dest=org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus.NameHasOwner",
                "string:org.kde.StatusNotifierWatcher",
            ])
            .output()
        {
            if output.status.success() {
                let stdout = String::from_utf8_lossy(&output.stdout);
                return parse_dbus_name_has_owner_output(&stdout);
            }
        }
    }

    false
}

fn emit_busy_notice(
    app: &AppHandle,
    action: &str,
    running_agents: u64,
    pending_approvals: u64,
    message: String,
) {
    focus_or_show_primary_window(app);
    let _ = app.emit(
        "youros:tray-busy",
        json!({
            "action": action,
            "runningAgents": running_agents,
            "pendingApprovals": pending_approvals,
            "message": message
        }),
    );
    app.dialog()
        .message(&message)
        .title(format!("yourOS: Cannot {action} engine"))
        .kind(MessageDialogKind::Warning)
        .show(|_| {});
}

#[allow(dead_code)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ManagedServiceResult {
    NotInstalled,
    Succeeded,
    Failed,
}

#[cfg(target_os = "linux")]
pub(crate) fn is_managed_service_installed(profile: &RuntimeProfile) -> bool {
    is_linux_systemd_unit_installed(profile)
}

#[cfg(target_os = "linux")]
fn is_linux_systemd_unit_installed(profile: &RuntimeProfile) -> bool {
    let unit = crate::supervisor::linux_engine_unit_name(profile);
    if let Ok(output) = std::process::Command::new("systemctl")
        .args(["--user", "list-unit-files", "--no-legend", unit])
        .output()
    {
        if output.status.success() {
            let stdout = String::from_utf8_lossy(&output.stdout);
            if stdout.lines().any(|line| line.trim_start().starts_with(unit)) {
                return true;
            }
        }
    }

    let config_dir = std::env::var_os("XDG_CONFIG_HOME")
        .map(std::path::PathBuf::from)
        .or_else(|| {
            std::env::var_os("HOME").map(|h| std::path::PathBuf::from(h).join(".config"))
        });
    if let Some(cfg) = config_dir {
        if cfg.join("systemd").join("user").join(unit).is_file() {
            return true;
        }
    }
    false
}

#[cfg(target_os = "linux")]
pub(crate) fn is_managed_service_active(profile: &RuntimeProfile) -> bool {
    let unit = crate::supervisor::linux_engine_unit_name(profile);
    std::process::Command::new("systemctl")
        .args(["--user", "is-active", "--quiet", unit])
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

#[cfg(target_os = "linux")]
fn stop_managed_service_if_active(profile: &RuntimeProfile) -> ManagedServiceResult {
    if !is_managed_service_active(profile) {
        return ManagedServiceResult::NotInstalled;
    }
    let unit = crate::supervisor::linux_engine_unit_name(profile);
    let ok = std::process::Command::new("systemctl")
        .args(["--user", "stop", unit])
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    if ok {
        ManagedServiceResult::Succeeded
    } else {
        ManagedServiceResult::Failed
    }
}

#[cfg(target_os = "linux")]
fn restart_managed_service_if_active(profile: &RuntimeProfile) -> ManagedServiceResult {
    let unit = crate::supervisor::linux_engine_unit_name(profile);
    if !is_managed_service_active(profile) && !is_linux_systemd_unit_installed(profile) {
        return ManagedServiceResult::NotInstalled;
    }
    let ok = std::process::Command::new("systemctl")
        .args(["--user", "restart", unit])
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    if ok {
        ManagedServiceResult::Succeeded
    } else {
        ManagedServiceResult::Failed
    }
}

#[cfg(target_os = "windows")]
pub(crate) fn is_managed_service_installed(profile: &RuntimeProfile) -> bool {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let task_name = crate::supervisor::windows_backend_task_name(profile);
    std::process::Command::new("schtasks")
        .args(["/Query", "/TN", task_name])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map(|o| o.status.success())
        .unwrap_or(false)
}

#[cfg(target_os = "windows")]
pub(crate) fn is_managed_service_active(profile: &RuntimeProfile) -> bool {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let task_name = crate::supervisor::windows_backend_task_name(profile);
    std::process::Command::new("schtasks")
        .args(["/Query", "/TN", task_name, "/FO", "LIST"])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map(|o| {
            o.status.success()
                && String::from_utf8_lossy(&o.stdout)
                    .to_ascii_lowercase()
                    .contains("running")
        })
        .unwrap_or(false)
}

#[cfg(target_os = "windows")]
fn stop_managed_service_if_active(profile: &RuntimeProfile) -> ManagedServiceResult {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let task_name = crate::supervisor::windows_backend_task_name(profile);
    if !is_managed_service_installed(profile) {
        return ManagedServiceResult::NotInstalled;
    }
    if !is_managed_service_active(profile) {
        return ManagedServiceResult::Succeeded;
    }
    let ok = std::process::Command::new("schtasks")
        .args(["/End", "/TN", task_name])
        .creation_flags(CREATE_NO_WINDOW)
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    if ok {
        ManagedServiceResult::Succeeded
    } else {
        ManagedServiceResult::Failed
    }
}

#[cfg(target_os = "windows")]
fn restart_managed_service_if_active(profile: &RuntimeProfile) -> ManagedServiceResult {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    let task_name = crate::supervisor::windows_backend_task_name(profile);
    let exists = std::process::Command::new("schtasks")
        .args(["/Query", "/TN", task_name])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
        .map(|o| o.status.success())
        .unwrap_or(false);
    if !exists {
        return ManagedServiceResult::NotInstalled;
    }
    let _ = std::process::Command::new("schtasks")
        .args(["/End", "/TN", task_name])
        .creation_flags(CREATE_NO_WINDOW)
        .status();
    let ok = std::process::Command::new("schtasks")
        .args(["/Run", "/TN", task_name])
        .creation_flags(CREATE_NO_WINDOW)
        .status()
        .map(|s| s.success())
        .unwrap_or(false);
    if ok {
        ManagedServiceResult::Succeeded
    } else {
        ManagedServiceResult::Failed
    }
}

#[cfg(not(any(target_os = "linux", target_os = "windows")))]
pub(crate) fn is_managed_service_installed(_profile: &RuntimeProfile) -> bool {
    false
}

#[cfg(not(any(target_os = "linux", target_os = "windows")))]
pub(crate) fn is_managed_service_active(_profile: &RuntimeProfile) -> bool {
    false
}

#[cfg(not(any(target_os = "linux", target_os = "windows")))]
fn stop_managed_service_if_active(_profile: &RuntimeProfile) -> ManagedServiceResult {
    ManagedServiceResult::NotInstalled
}

#[cfg(not(any(target_os = "linux", target_os = "windows")))]
fn restart_managed_service_if_active(_profile: &RuntimeProfile) -> ManagedServiceResult {
    ManagedServiceResult::NotInstalled
}

fn is_loopback_port_listening(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(250)).is_ok()
}

/// Remove `<profile.youros_home>/maintenance_mode.json` only when it belongs to `operation_id`
/// so a stopped or freshly restarted engine is never left locked in maintenance mode for 15 minutes.
pub fn remove_matching_maintenance_file(profile: &RuntimeProfile, operation_id: &str) -> bool {
    let path = profile.youros_home.join("maintenance_mode.json");
    if !path.is_file() {
        return false;
    }
    let matches_op = std::fs::read_to_string(&path)
        .ok()
        .and_then(|raw| serde_json::from_str::<Value>(&raw).ok())
        .and_then(|v| {
            v.get("operation_id")
                .and_then(Value::as_str)
                .map(|id| id == operation_id)
        })
        .unwrap_or(false);
    if matches_op {
        std::fs::remove_file(&path).is_ok()
    } else {
        false
    }
}

fn leave_maintenance_mode_for_operation(
    profile: &RuntimeProfile,
    operation_id: &str,
    port: u16,
    use_https: bool,
    cert_path: &Path,
) {
    let leave_body = json!({ "operation_id": operation_id });
    let _ = local_engine_json_request(
        port,
        use_https,
        Some(cert_path),
        "POST",
        "/api/menubar/maintenance/leave",
        Some(&leave_body),
        Duration::from_secs(2),
    );
    let _ = remove_matching_maintenance_file(profile, operation_id);
}

fn perform_safe_engine_lifecycle_action(app: AppHandle, is_restart: bool) {
    let action_name = if is_restart { "restart" } else { "stop" };

    let Some(state) = app.try_state::<ShellState>() else {
        return;
    };
    let Ok(profile) = state.validated_profile() else {
        emit_busy_notice(
            &app,
            action_name,
            0,
            0,
            "Runtime profile isolation check failed; refusing engine lifecycle change.".to_string(),
        );
        return;
    };

    let owner_path = profile.engine_owner_record_path();
    let owner = read_engine_owner_record(&owner_path).ok();
    let owner_alive = owner
        .as_ref()
        .map(|rec| is_local_pid_alive(rec.pid))
        .unwrap_or(false);
    let child_alive = state
        .engine_child
        .lock()
        .ok()
        .and_then(|mut slot| {
            slot.as_mut()
                .map(|child| matches!(child.try_wait(), Ok(None)))
        })
        .unwrap_or(false);
    let service_active = is_managed_service_active(profile);
    let port_listening = is_loopback_port_listening(profile.port);

    // Fail closed if ownership info is missing/stale while a managed service or local
    // listener appears active: never skip safety checks and blindly stop/restart.
    if !owner_alive && !child_alive && (service_active || port_listening) {
        emit_busy_notice(
            &app,
            action_name,
            0,
            0,
            "Engine ownership record is missing or stale while a local engine or service appears active; refusing unsafe lifecycle change."
                .to_string(),
        );
        return;
    }

    let mut entered_maintenance: Option<(String, u16, bool, std::path::PathBuf)> = None;

    if owner_alive || child_alive {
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
        let cert_path = profile.youros_home.join("localhost.crt");
        let port = owner
            .as_ref()
            .and_then(|rec| rec.port)
            .unwrap_or(profile.port);

        // Step 1: Fail-closed lifecycle check before touching the engine.
        let check_resp = match local_engine_json_request(
            port,
            use_https,
            Some(&cert_path),
            "GET",
            "/api/menubar/lifecycle-check",
            None,
            Duration::from_secs(2),
        ) {
            Ok(resp) => resp,
            Err(err) => {
                emit_busy_notice(
                    &app,
                    action_name,
                    0,
                    0,
                    format!(
                        "Could not verify whether agents or approvals are active ({err}). Engine was left running."
                    ),
                );
                return;
            }
        };

        let outcome = parse_lifecycle_check_response(&check_resp);
        if !outcome.safe {
            emit_busy_notice(
                &app,
                action_name,
                outcome.running_agents,
                outcome.pending_approvals,
                outcome.reason.unwrap_or_else(|| {
                    "Active work or pending approvals prevented this action.".to_string()
                }),
            );
            return;
        }

        // Step 2: Enter maintenance mode atomically so no new work starts while stopping.
        let now_millis = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0);
        let operation_id = format!("tray-{action_name}-{now_millis}");
        let enter_body = json!({
            "operation_id": operation_id,
            "owner_pid": std::process::id(),
            "reason": format!("tray_{action_name}"),
            "force": false
        });
        let enter_resp = match local_engine_json_request(
            port,
            use_https,
            Some(&cert_path),
            "POST",
            "/api/menubar/maintenance/enter",
            Some(&enter_body),
            Duration::from_secs(2),
        ) {
            Ok(resp) => resp,
            Err(err) => {
                emit_busy_notice(
                    &app,
                    action_name,
                    0,
                    0,
                    format!("Could not enter maintenance mode ({err}). Engine was left running."),
                );
                return;
            }
        };

        let entered_ok = enter_resp
            .get("ok")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let busy = enter_resp
            .get("busy")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let blocked = enter_resp
            .get("blocked")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        if !entered_ok || busy || blocked {
            let running_agents = enter_resp
                .get("running_agents")
                .and_then(Value::as_u64)
                .unwrap_or(0);
            let pending_approvals = enter_resp
                .get("pending_approvals")
                .and_then(Value::as_u64)
                .unwrap_or(0);
            let msg = enter_resp
                .get("warning")
                .or_else(|| enter_resp.get("detail"))
                .or_else(|| enter_resp.get("message"))
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .unwrap_or("Active work started before maintenance mode took effect.")
                .to_string();
            emit_busy_notice(&app, action_name, running_agents, pending_approvals, msg);
            return;
        }

        entered_maintenance = Some((operation_id, port, use_https, cert_path));
    }

    if !is_restart {
        let _ = write_intentional_stop_marker(profile);
        let stop_service_result = stop_managed_service_if_active(profile);
        if let Ok(mut slot) = state.engine_child.lock() {
            if let Some(mut child) = slot.take() {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
        if let Some((ref op_id, port, use_https, ref cert_path)) = entered_maintenance {
            leave_maintenance_mode_for_operation(profile, op_id, port, use_https, cert_path);
        }
        if stop_service_result == ManagedServiceResult::Failed {
            emit_busy_notice(
                &app,
                action_name,
                0,
                0,
                "Could not stop the managed background engine service.".to_string(),
            );
            return;
        }
        if let Some(tray_state) = app.try_state::<TrayRuntimeState>() {
            tray_state.set_status_text("yourOS: Stopped");
        }
        return;
    }

    // Restart path: clear intentional-stop marker, remove our maintenance marker so the
    // freshly restarted engine never boots locked in maintenance mode, then restart the
    // installed managed service or cleanly relaunch the bundled engine child process.
    let _ = clear_intentional_stop_marker(profile);
    if let Some((ref op_id, _, _, _)) = entered_maintenance {
        let _ = remove_matching_maintenance_file(profile, op_id);
    }

    let restart_service_result = restart_managed_service_if_active(profile);
    match restart_service_result {
        ManagedServiceResult::Succeeded => {}
        ManagedServiceResult::Failed => {
            if let Some((ref op_id, port, use_https, ref cert_path)) = entered_maintenance {
                leave_maintenance_mode_for_operation(profile, op_id, port, use_https, cert_path);
            }
            emit_busy_notice(
                &app,
                action_name,
                0,
                0,
                "Could not restart the managed background engine service.".to_string(),
            );
            return;
        }
        ManagedServiceResult::NotInstalled => {
            if let Ok(mut slot) = state.engine_child.lock() {
                if let Some(mut child) = slot.take() {
                    let _ = child.kill();
                    let _ = child.wait();
                }
            }
            let _ = crate::launch_bundled_engine_internal(&app, &state);
        }
    }

    if let Some((ref op_id, port, use_https, ref cert_path)) = entered_maintenance {
        leave_maintenance_mode_for_operation(profile, op_id, port, use_https, cert_path);
    }

    if let Some(tray_state) = app.try_state::<TrayRuntimeState>() {
        tray_state.set_status_text("yourOS: Restarting...");
    }
    focus_or_show_primary_window(&app);
}

pub fn handle_tray_menu_event(app: &AppHandle, item_id: &str) {
    match item_id {
        menu_ids::OPEN_YOUROS => {
            focus_or_show_primary_window(app);
        }
        menu_ids::QUICK_CAPTURE
        | menu_ids::REVIEW_APPROVALS
        | menu_ids::MOBILE_ACCESS
        | menu_ids::SETTINGS => {
            if let Some(route) = tray_navigation_route(item_id) {
                focus_and_navigate_app_window(app, route);
            }
        }
        menu_ids::CHECK_FOR_UPDATES | menu_ids::EXPORT_DIAGNOSTICS => {
            crate::show_startup_diagnostics_window(app, Some(item_id));
        }
        menu_ids::STOP_ENGINE => {
            let app_handle = app.clone();
            std::thread::spawn(move || {
                perform_safe_engine_lifecycle_action(app_handle, false);
            });
        }
        menu_ids::RESTART_ENGINE => {
            let app_handle = app.clone();
            std::thread::spawn(move || {
                perform_safe_engine_lifecycle_action(app_handle, true);
            });
        }
        menu_ids::QUIT_INTERFACE => {
            // Quit only the desktop shell interface; background agents managed
            // by the local engine service continue running.
            app.exit(0);
        }
        _ => {}
    }
}

fn spawn_tray_summary_poller(app: AppHandle) {
    let _ = std::thread::Builder::new()
        .name("youros-tray-summary".to_string())
        .spawn(move || {
            let mut poll_secs: u64 = 4;
            let mut last_label = String::new();
            loop {
                let mut succeeded = false;
                let mut next_label: Option<String> = None;

                if let Some(state) = app.try_state::<ShellState>() {
                    if let Ok(profile) = state.validated_profile() {
                        let (port, use_https, cert_path) =
                            crate::resolve_local_engine_target(profile, &state);
                        let resp = local_engine_json_request(
                            port,
                            use_https,
                            Some(&cert_path),
                            "GET",
                            "/api/menubar/summary",
                            None,
                            Duration::from_secs(2),
                        );
                        succeeded = resp.is_ok();
                        let intentional_stop = has_intentional_stop_marker(profile);
                        next_label =
                            Some(format_tray_status_label(resp.ok().as_ref(), intentional_stop));
                    }
                }

                if let Some(label) = next_label {
                    if label != last_label {
                        if let Some(tray_state) = app.try_state::<TrayRuntimeState>() {
                            tray_state.set_status_text(&label);
                        }
                        last_label = label;
                    }
                }

                poll_secs = next_summary_poll_backoff(poll_secs, succeeded);
                std::thread::sleep(Duration::from_secs(poll_secs));
            }
        });
}

pub fn setup_tray(app: &AppHandle) -> TrayAvailability {
    #[cfg(target_os = "linux")]
    {
        if !has_linux_status_notifier_watcher() {
            return TrayAvailability::unavailable(
                "No active org.kde.StatusNotifierWatcher service detected on session D-Bus",
            );
        }
    }
    let build_menu =
        || -> tauri::Result<(tauri::menu::Menu<tauri::Wry>, MenuItem<tauri::Wry>)> {
            let status_header = MenuItemBuilder::with_id(
                menu_ids::STATUS_HEADER,
                "yourOS local engine",
            )
            .enabled(false)
            .build(app)?;
            let open_youros =
                MenuItemBuilder::with_id(menu_ids::OPEN_YOUROS, "Open yourOS").build(app)?;
            let quick_capture =
                MenuItemBuilder::with_id(menu_ids::QUICK_CAPTURE, "Quick Capture").build(app)?;
            let review_approvals =
                MenuItemBuilder::with_id(menu_ids::REVIEW_APPROVALS, "Review Approvals")
                    .build(app)?;
            let mobile_access =
                MenuItemBuilder::with_id(menu_ids::MOBILE_ACCESS, "Mobile Access").build(app)?;
            let settings = MenuItemBuilder::with_id(menu_ids::SETTINGS, "Settings").build(app)?;
            let check_updates =
                MenuItemBuilder::with_id(menu_ids::CHECK_FOR_UPDATES, "Check for Updates")
                    .build(app)?;
            let export_diag =
                MenuItemBuilder::with_id(menu_ids::EXPORT_DIAGNOSTICS, "Export Diagnostic Report")
                    .build(app)?;
            let restart_engine =
                MenuItemBuilder::with_id(menu_ids::RESTART_ENGINE, "Restart Engine").build(app)?;
            let stop_engine =
                MenuItemBuilder::with_id(menu_ids::STOP_ENGINE, "Stop Engine").build(app)?;
            let quit_interface = MenuItemBuilder::with_id(
                menu_ids::QUIT_INTERFACE,
                "Quit Interface (Keep Agents Running)",
            )
            .build(app)?;

            let sep1 = PredefinedMenuItem::separator(app)?;
            let sep2 = PredefinedMenuItem::separator(app)?;
            let sep3 = PredefinedMenuItem::separator(app)?;
            let sep4 = PredefinedMenuItem::separator(app)?;

            let menu = MenuBuilder::new(app)
                .item(&status_header)
                .item(&sep1)
                .item(&open_youros)
                .item(&quick_capture)
                .item(&review_approvals)
                .item(&mobile_access)
                .item(&settings)
                .item(&sep2)
                .item(&check_updates)
                .item(&export_diag)
                .item(&sep3)
                .item(&restart_engine)
                .item(&stop_engine)
                .item(&sep4)
                .item(&quit_interface)
                .build()?;
            Ok((menu, status_header))
        };

    let (menu, status_header) = match build_menu() {
        Ok(pair) => pair,
        Err(err) => return TrayAvailability::unavailable(err.to_string()),
    };

    let mut builder = TrayIconBuilder::with_id(TRAY_ID)
        .tooltip("yourOS")
        .menu(&menu)
        .show_menu_on_left_click(true)
        .on_menu_event(|app, event| {
            handle_tray_menu_event(app, event.id().as_ref());
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }

    match builder.build(app) {
        Ok(_) => {
            app.manage(TrayRuntimeState::new(status_header));
            spawn_tray_summary_poller(app.clone());
            TrayAvailability::available()
        }
        Err(err) => TrayAvailability::unavailable(err.to_string()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    fn tray_menu_ids_are_unique_and_mirror_macos_menu_bar() {
        let mut seen = HashSet::new();
        for entry in TRAY_MENU_ENTRIES {
            assert!(!entry.id.is_empty(), "menu item id must not be empty");
            assert!(!entry.label.is_empty(), "menu item label must not be empty");
            assert!(
                seen.insert(entry.id),
                "duplicate tray menu id detected: {}",
                entry.id
            );
        }

        let expected = [
            menu_ids::STATUS_HEADER,
            menu_ids::OPEN_YOUROS,
            menu_ids::QUICK_CAPTURE,
            menu_ids::REVIEW_APPROVALS,
            menu_ids::MOBILE_ACCESS,
            menu_ids::SETTINGS,
            menu_ids::CHECK_FOR_UPDATES,
            menu_ids::EXPORT_DIAGNOSTICS,
            menu_ids::RESTART_ENGINE,
            menu_ids::STOP_ENGINE,
            menu_ids::QUIT_INTERFACE,
        ];
        for id in expected {
            assert!(seen.contains(id), "missing expected tray menu id: {id}");
        }

        assert!(
            !TRAY_MENU_ENTRIES[0].enabled,
            "status header item must be disabled"
        );
    }

    #[test]
    fn no_tray_fallback_disables_hide_on_close() {
        let supported = TrayAvailability::available();
        assert!(supported.supported);
        assert!(should_hide_on_close(&supported));

        let unsupported = TrayAvailability::unavailable("StatusNotifierWatcher not available");
        assert!(!unsupported.supported);
        assert!(!should_hide_on_close(&unsupported));
    }

    #[test]
    fn lifecycle_check_parser_blocks_active_agents_or_pending_approvals() {
        let idle = parse_lifecycle_check_response(&json!({
            "safe": true,
            "running_agents": 0,
            "pending_approvals": 0,
            "requires_confirmation": false
        }));
        assert!(idle.safe);
        assert_eq!(idle.running_agents, 0);
        assert_eq!(idle.pending_approvals, 0);

        // Fail closed on empty JSON or missing explicit "safe": true.
        let empty = parse_lifecycle_check_response(&json!({}));
        assert!(!empty.safe);
        assert!(empty.reason.is_some());

        let missing_safe = parse_lifecycle_check_response(&json!({
            "running_agents": 0,
            "pending_approvals": 0
        }));
        assert!(!missing_safe.safe);

        let busy_flag = parse_lifecycle_check_response(&json!({
            "safe": true,
            "busy": true,
            "warning": "1 agent is currently running."
        }));
        assert!(!busy_flag.safe);
        assert_eq!(
            busy_flag.reason.as_deref(),
            Some("1 agent is currently running.")
        );

        let detail_fallback = parse_lifecycle_check_response(&json!({
            "safe": false,
            "detail": "Another maintenance operation is active."
        }));
        assert!(!detail_fallback.safe);
        assert_eq!(
            detail_fallback.reason.as_deref(),
            Some("Another maintenance operation is active.")
        );

        let busy_agents = parse_lifecycle_check_response(&json!({
            "safe": true,
            "running_agents": 2,
            "pending_approvals": 0
        }));
        assert!(!busy_agents.safe);
        assert_eq!(busy_agents.running_agents, 2);

        let busy_approvals = parse_lifecycle_check_response(&json!({
            "safe": true,
            "running_agents": 0,
            "pending_approvals": 1
        }));
        assert!(!busy_approvals.safe);
        assert_eq!(busy_approvals.pending_approvals, 1);

        let requires_confirm = parse_lifecycle_check_response(&json!({
            "safe": true,
            "running_agents": 0,
            "pending_approvals": 0,
            "requires_confirmation": true
        }));
        assert!(!requires_confirm.safe);
    }

    #[test]
    fn linux_gdbus_watcher_args_place_timeout_before_method() {
        let timeout_idx = LINUX_GDBUS_WATCHER_ARGS
            .iter()
            .position(|a| *a == "--timeout")
            .expect("--timeout flag must be present");
        let method_idx = LINUX_GDBUS_WATCHER_ARGS
            .iter()
            .position(|a| *a == "--method")
            .expect("--method flag must be present");
        assert!(
            timeout_idx < method_idx,
            "--timeout must appear before --method for strict gdbus option parsing"
        );
    }

    #[test]
    fn maintenance_file_cleanup_removes_only_matching_operation_id() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let root = std::env::temp_dir().join(format!(
            "youros-tray-maint-{}-{nanos}",
            std::process::id()
        ));
        let dev = RuntimeProfile::development(&root);
        std::fs::create_dir_all(&dev.youros_home).unwrap();
        let maint_path = dev.youros_home.join("maintenance_mode.json");
        std::fs::write(
            &maint_path,
            serde_json::to_vec(&json!({
                "operation_id": "tray-restart-123",
                "owner_pid": std::process::id()
            }))
            .unwrap(),
        )
        .unwrap();

        assert!(!remove_matching_maintenance_file(&dev, "other-op-999"));
        assert!(maint_path.is_file());

        assert!(remove_matching_maintenance_file(&dev, "tray-restart-123"));
        assert!(!maint_path.exists());

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn dbus_name_has_owner_parser_handles_gdbus_and_dbus_send_outputs() {
        assert!(parse_dbus_name_has_owner_output("(true,)\n"));
        assert!(parse_dbus_name_has_owner_output("   boolean true\n"));
        assert!(!parse_dbus_name_has_owner_output("(false,)\n"));
        assert!(!parse_dbus_name_has_owner_output("   boolean false\n"));
        assert!(!parse_dbus_name_has_owner_output(""));
    }

    #[test]
    fn tray_status_label_and_backoff_cover_running_stopped_and_unreachable_states() {
        assert_eq!(
            format_tray_status_label(
                Some(&json!({ "running_agents": 2, "pending_approvals": 1 })),
                false
            ),
            "yourOS: Running (2 agents, 1 approval)"
        );
        assert_eq!(
            format_tray_status_label(
                Some(&json!({ "running_agents": 1, "pending_approvals": 0 })),
                false
            ),
            "yourOS: Running (1 agent)"
        );
        assert_eq!(
            format_tray_status_label(
                Some(&json!({ "running_agents": 0, "pending_approvals": 0 })),
                false
            ),
            "yourOS: Running"
        );
        assert_eq!(format_tray_status_label(None, true), "yourOS: Stopped");
        assert_eq!(
            format_tray_status_label(None, false),
            "yourOS: Engine unreachable"
        );

        assert_eq!(next_summary_poll_backoff(4, true), 4);
        assert_eq!(next_summary_poll_backoff(30, true), 4);
        assert_eq!(next_summary_poll_backoff(4, false), 8);
        assert_eq!(next_summary_poll_backoff(8, false), 16);
        assert_eq!(next_summary_poll_backoff(16, false), 30);
        assert_eq!(next_summary_poll_backoff(30, false), 30);
    }

    #[test]
    fn tray_navigation_routes_map_to_verified_app_paths() {
        assert_eq!(
            tray_navigation_route(menu_ids::QUICK_CAPTURE),
            Some("/?quickCapture=1")
        );
        assert_eq!(
            tray_navigation_route(menu_ids::REVIEW_APPROVALS),
            Some("/agents")
        );
        assert_eq!(
            tray_navigation_route(menu_ids::MOBILE_ACCESS),
            Some("/settings")
        );
        assert_eq!(
            tray_navigation_route(menu_ids::SETTINGS),
            Some("/settings")
        );
        assert_eq!(tray_navigation_route(menu_ids::OPEN_YOUROS), None);
        assert_eq!(tray_navigation_route(menu_ids::EXPORT_DIAGNOSTICS), None);
    }
}
