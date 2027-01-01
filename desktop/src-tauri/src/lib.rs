pub mod approval_probe;
pub mod bridge_gate;
pub mod engine_auth;
pub mod runtime_profile;

use crate::bridge_gate::{
    classify_webview_navigation, BridgeCommand, BridgeGate, BridgeInvokeRequest, DesktopPlatform,
    FrameContext, NavigationDecision, VerifiedOrigin, ALLOWED_COMMANDS,
};
use crate::engine_auth::{
    generate_nonce, probe_http_verify_challenge, read_engine_auth_secret, read_engine_owner_record,
    verify_engine_challenge,
};
use crate::runtime_profile::{RuntimeIsolationError, RuntimeMode, RuntimeProfile};
use serde::Serialize;
use serde_json::{json, Value};
use std::env;
use std::path::{Path, PathBuf};
use std::process::{Child, Command};
use std::sync::Mutex;
use std::time::Duration;
use tauri::{AppHandle, Manager, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use url::Url;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

pub struct ShellState {
    pub profile_result: Result<RuntimeProfile, RuntimeIsolationError>,
    pub bridge_gate: Mutex<BridgeGate>,
    pub engine_child: Mutex<Option<Child>>,
}

impl ShellState {
    pub fn from_profile_result(
        profile_result: Result<RuntimeProfile, RuntimeIsolationError>,
    ) -> Self {
        Self {
            profile_result,
            bridge_gate: Mutex::new(BridgeGate::new()),
            engine_child: Mutex::new(None),
        }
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

pub fn pick_workspace_folder_response(create_if_missing: bool) -> Value {
    json!({
        "ok": false,
        "error": "not_implemented_in_prototype",
        "createIfMissing": create_if_missing
    })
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

#[tauri::command]
fn probe_local_engine(state: State<'_, ShellState>) -> EngineProbeStatus {
    let platform = DesktopPlatform::current().as_str().to_string();
    let profile = match state.validated_profile() {
        Ok(profile) => profile,
        Err(message) => {
            lock_bridge(&state);
            return EngineProbeStatus {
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
            };
        }
    };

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
            lock_bridge(&state);
            return EngineProbeStatus {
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
            };
        }
    };

    let owner = match read_engine_owner_record(&owner_path) {
        Ok(record) => record,
        Err(err) => {
            lock_bridge(&state);
            return EngineProbeStatus {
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
            };
        }
    };

    let nonce = generate_nonce();
    let response = match probe_http_verify_challenge(profile.port, &nonce, Duration::from_secs(2)) {
        Ok(resp) => resp,
        Err(err) => {
            lock_bridge(&state);
            return EngineProbeStatus {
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
            };
        }
    };

    match verify_engine_challenge(&secret, &owner, &nonce, profile.port, &response, true) {
        Ok(verified) => {
            let verified_url = profile.origin_url(Some(&verified.protocol));
            if let Some(origin) = VerifiedOrigin::from_url(&verified_url) {
                if let Ok(mut gate) = state.bridge_gate.lock() {
                    gate.unlock(origin);
                }
            }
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
            }
        }
        Err(err) => {
            lock_bridge(&state);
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
            }
        }
    }
}

#[tauri::command]
fn launch_bundled_engine(app: AppHandle, state: State<'_, ShellState>) -> Result<Value, String> {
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
fn open_verified_engine(app: AppHandle, state: State<'_, ShellState>) -> Result<Value, String> {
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

    WebviewWindowBuilder::new(&app, "youros-app", WebviewUrl::External(target_url.clone()))
        .title("yourOS")
        .inner_size(1280.0, 820.0)
        .min_inner_size(920.0, 620.0)
        .resizable(true)
        .center()
        .initialization_script(&init_script)
        .build()
        .map_err(|err| format!("Could not open verified yourOS window: {err}"))?;

    if let Some(startup_window) = app.get_webview_window("main") {
        let _ = startup_window.close();
    }

    Ok(json!({ "ok": true, "url": target_url.as_str() }))
}

#[tauri::command]
fn your_os_bridge_invoke(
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
            Ok(pick_workspace_folder_response(create_if_missing))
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
    let shell_state = ShellState::from_environment();

    tauri::Builder::default()
        .manage(shell_state)
        .plugin(build_navigation_policy_plugin())
        .invoke_handler(tauri::generate_handler![
            probe_local_engine,
            launch_bundled_engine,
            open_verified_engine,
            your_os_bridge_invoke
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
        assert!(win_env.contains_key("YOUROS_HOME"));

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
    }

    #[test]
    fn pick_workspace_folder_returns_not_implemented_in_prototype() {
        let resp = pick_workspace_folder_response(true);
        assert_eq!(resp["ok"], json!(false));
        assert_eq!(resp["error"], json!("not_implemented_in_prototype"));
        assert_eq!(resp["createIfMissing"], json!(true));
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
}
