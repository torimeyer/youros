use crate::runtime_profile::{RuntimeMode, RuntimeProfile};
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub const INTENTIONAL_STOP_MARKER_FILENAME: &str = "engine_intentional_stop";
pub const MIGRATION_JOURNAL_FILENAME: &str = "engine_migration_backup.json";

pub const WINDOWS_RELEASE_BACKEND_TASK: &str = r"\yourOS\Backend";
pub const WINDOWS_RELEASE_WATCHDOG_TASK: &str = r"\yourOS\Watchdog";
pub const WINDOWS_RELEASE_RESTART_TASK: &str = r"\yourOS\Restart";

pub const WINDOWS_DEV_BACKEND_TASK: &str = r"\yourOS-Dev\Backend";
pub const WINDOWS_DEV_WATCHDOG_TASK: &str = r"\yourOS-Dev\Watchdog";
pub const WINDOWS_DEV_RESTART_TASK: &str = r"\yourOS-Dev\Restart";

pub const LINUX_RELEASE_ENGINE_UNIT: &str = "youros-engine.service";
pub const LINUX_DEV_ENGINE_UNIT: &str = "youros-engine-dev.service";

pub const WINDOWS_RUN_REGISTRY_KEY: &str = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run";
pub const WINDOWS_RELEASE_RUN_VALUE_NAME: &str = "yourOS";
pub const WINDOWS_DEV_RUN_VALUE_NAME: &str = "yourOS-Dev";

pub const LINUX_RELEASE_AUTOSTART_FILENAME: &str = "youros.desktop";
pub const LINUX_DEV_AUTOSTART_FILENAME: &str = "youros-dev.desktop";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BackgroundPersistenceMode {
    ManagedService,
    ChildProcessFallback,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BackgroundPersistenceDescriptor {
    pub mode: BackgroundPersistenceMode,
    pub service_label: String,
    pub supports_background_restart: bool,
    pub status_note: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WindowsTaskSpec {
    pub task_name: String,
    pub description: String,
    pub user_id: String,
    pub command: String,
    pub arguments: String,
    pub working_dir: String,
    pub at_logon: bool,
    pub restart_interval: Option<String>,
    pub restart_count: u32,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LinuxSystemdUnitSpec {
    pub description: String,
    pub exec_start: String,
    pub working_dir: String,
    pub restart_sec: u32,
    pub start_limit_burst: u32,
    pub start_limit_interval_sec: u32,
}

pub fn intentional_stop_marker_path(profile: &RuntimeProfile) -> PathBuf {
    profile.youros_home.join(INTENTIONAL_STOP_MARKER_FILENAME)
}

pub fn migration_journal_path(profile: &RuntimeProfile) -> PathBuf {
    profile.youros_home.join(MIGRATION_JOURNAL_FILENAME)
}

pub fn write_intentional_stop_marker(profile: &RuntimeProfile) -> Result<PathBuf, String> {
    fs::create_dir_all(&profile.youros_home).map_err(|err| {
        format!(
            "Could not create profile home directory '{}': {err}",
            profile.youros_home.display()
        )
    })?;

    let marker_path = intentional_stop_marker_path(profile);
    let now_secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let mode_label = match profile.mode {
        RuntimeMode::Release => "release",
        RuntimeMode::Development => "development",
    };
    let payload = format!(
        "intentional_stop=1\nmode={mode_label}\nport={}\ntimestamp={now_secs}\n",
        profile.port
    );

    let temp_path = profile
        .youros_home
        .join(format!(".{INTENTIONAL_STOP_MARKER_FILENAME}.tmp.{now_secs}"));
    fs::write(&temp_path, payload).map_err(|err| {
        format!(
            "Could not write temporary intentional stop marker '{}': {err}",
            temp_path.display()
        )
    })?;
    fs::rename(&temp_path, &marker_path).map_err(|err| {
        let _ = fs::remove_file(&temp_path);
        format!(
            "Could not finalize intentional stop marker '{}': {err}",
            marker_path.display()
        )
    })?;

    Ok(marker_path)
}

pub fn clear_intentional_stop_marker(profile: &RuntimeProfile) -> Result<(), String> {
    let marker_path = intentional_stop_marker_path(profile);
    match fs::remove_file(&marker_path) {
        Ok(()) => Ok(()),
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(err) => Err(format!(
            "Could not remove intentional stop marker '{}': {err}",
            marker_path.display()
        )),
    }
}

pub fn has_intentional_stop_marker(profile: &RuntimeProfile) -> bool {
    intentional_stop_marker_path(profile).is_file()
}

pub fn windows_backend_task_name(profile: &RuntimeProfile) -> &'static str {
    match profile.mode {
        RuntimeMode::Release => WINDOWS_RELEASE_BACKEND_TASK,
        RuntimeMode::Development => WINDOWS_DEV_BACKEND_TASK,
    }
}

pub fn windows_watchdog_task_name(profile: &RuntimeProfile) -> &'static str {
    match profile.mode {
        RuntimeMode::Release => WINDOWS_RELEASE_WATCHDOG_TASK,
        RuntimeMode::Development => WINDOWS_DEV_WATCHDOG_TASK,
    }
}

pub fn windows_restart_task_name(profile: &RuntimeProfile) -> &'static str {
    match profile.mode {
        RuntimeMode::Release => WINDOWS_RELEASE_RESTART_TASK,
        RuntimeMode::Development => WINDOWS_DEV_RESTART_TASK,
    }
}

pub fn linux_engine_unit_name(profile: &RuntimeProfile) -> &'static str {
    match profile.mode {
        RuntimeMode::Release => LINUX_RELEASE_ENGINE_UNIT,
        RuntimeMode::Development => LINUX_DEV_ENGINE_UNIT,
    }
}

pub fn windows_run_registry_value_name(profile: &RuntimeProfile) -> &'static str {
    match profile.mode {
        RuntimeMode::Release => WINDOWS_RELEASE_RUN_VALUE_NAME,
        RuntimeMode::Development => WINDOWS_DEV_RUN_VALUE_NAME,
    }
}

pub fn linux_autostart_desktop_path(profile: &RuntimeProfile, xdg_config_home: &Path) -> PathBuf {
    let filename = match profile.mode {
        RuntimeMode::Release => LINUX_RELEASE_AUTOSTART_FILENAME,
        RuntimeMode::Development => LINUX_DEV_AUTOSTART_FILENAME,
    };
    xdg_config_home.join("autostart").join(filename)
}

pub fn generate_linux_autostart_desktop_entry(
    profile: &RuntimeProfile,
    exec_path: &Path,
) -> String {
    let name = match profile.mode {
        RuntimeMode::Release => "yourOS",
        RuntimeMode::Development => "yourOS (Dev)",
    };
    let exec_str = exec_path.to_string_lossy();
    format!(
        "[Desktop Entry]\nType=Application\nVersion=1.0\nName={name}\nComment=Local AI workspace shell\nExec=\"{exec_str}\"\nTerminal=false\nX-GNOME-Autostart-enabled=true\n"
    )
}

pub fn resolve_linux_persistence_mode(
    profile: &RuntimeProfile,
    systemd_user_active: bool,
) -> BackgroundPersistenceDescriptor {
    let unit = linux_engine_unit_name(profile);
    if systemd_user_active {
        BackgroundPersistenceDescriptor {
            mode: BackgroundPersistenceMode::ManagedService,
            service_label: unit.to_string(),
            supports_background_restart: true,
            status_note: format!("Managed in the background by systemd user unit {unit}."),
        }
    } else {
        BackgroundPersistenceDescriptor {
            mode: BackgroundPersistenceMode::ChildProcessFallback,
            service_label: unit.to_string(),
            supports_background_restart: false,
            status_note: "systemd user session is unavailable; engine runs as a direct child process while the desktop app is open.".to_string(),
        }
    }
}

pub fn resolve_windows_persistence_mode(
    profile: &RuntimeProfile,
) -> BackgroundPersistenceDescriptor {
    let task_name = windows_backend_task_name(profile);
    BackgroundPersistenceDescriptor {
        mode: BackgroundPersistenceMode::ManagedService,
        service_label: task_name.to_string(),
        supports_background_restart: true,
        status_note: format!("Managed in the background by Windows Scheduled Task {task_name}."),
    }
}

pub fn generate_windows_task_xml(
    profile: &RuntimeProfile,
    spec: &WindowsTaskSpec,
) -> Result<String, String> {
    profile
        .validate_service_label(&spec.task_name)
        .map_err(|err| err.to_string())?;

    let triggers = if spec.at_logon {
        format!(
            "  <Triggers>\n    <LogonTrigger>\n      <Enabled>true</Enabled>\n      <UserId>{}</UserId>\n    </LogonTrigger>\n  </Triggers>",
            xml_escape(&spec.user_id)
        )
    } else {
        "  <Triggers />".to_string()
    };

    let restart_block = match &spec.restart_interval {
        Some(interval) if spec.restart_count > 0 => format!(
            "    <RestartOnFailure>\n      <Interval>{}</Interval>\n      <Count>{}</Count>\n    </RestartOnFailure>\n",
            xml_escape(interval),
            spec.restart_count
        ),
        _ => String::new(),
    };

    Ok(format!(
        "<?xml version=\"1.0\" encoding=\"UTF-16\"?>\n\
<Task version=\"1.2\" xmlns=\"http://schemas.microsoft.com/windows/2004/02/mit/task\">\n\
  <RegistrationInfo>\n\
    <Description>{description}</Description>\n\
    <URI>{uri}</URI>\n\
  </RegistrationInfo>\n\
{triggers}\n\
  <Principals>\n\
    <Principal id=\"Author\">\n\
      <UserId>{user_id}</UserId>\n\
      <LogonType>InteractiveToken</LogonType>\n\
      <RunLevel>LeastPrivilege</RunLevel>\n\
    </Principal>\n\
  </Principals>\n\
  <Settings>\n\
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n\
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n\
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n\
    <AllowHardTerminate>true</AllowHardTerminate>\n\
    <StartWhenAvailable>true</StartWhenAvailable>\n\
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n\
    <IdleSettings>\n\
      <StopOnIdleEnd>false</StopOnIdleEnd>\n\
      <RestartOnIdle>false</RestartOnIdle>\n\
    </IdleSettings>\n\
    <AllowStartOnDemand>true</AllowStartOnDemand>\n\
    <Enabled>true</Enabled>\n\
    <Hidden>false</Hidden>\n\
    <RunOnlyIfIdle>false</RunOnlyIfIdle>\n\
    <WakeToRun>false</WakeToRun>\n\
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n\
    <Priority>5</Priority>\n\
{restart_block}\
  </Settings>\n\
  <Actions Context=\"Author\">\n\
    <Exec>\n\
      <Command>{command}</Command>\n\
      <Arguments>{arguments}</Arguments>\n\
      <WorkingDirectory>{working_dir}</WorkingDirectory>\n\
    </Exec>\n\
  </Actions>\n\
</Task>\n",
        description = xml_escape(&spec.description),
        uri = xml_escape(&spec.task_name),
        triggers = triggers,
        user_id = xml_escape(&spec.user_id),
        restart_block = restart_block,
        command = xml_escape(&spec.command),
        arguments = xml_escape(&spec.arguments),
        working_dir = xml_escape(&spec.working_dir),
    ))
}

pub fn generate_linux_systemd_unit(
    profile: &RuntimeProfile,
    spec: &LinuxSystemdUnitSpec,
) -> Result<String, String> {
    let unit_name = linux_engine_unit_name(profile);
    profile
        .validate_service_label(unit_name)
        .map_err(|err| err.to_string())?;

    let home_str = profile.youros_home.to_string_lossy();
    let restart_sec = spec.restart_sec.max(1);
    let burst = spec.start_limit_burst.max(1);
    let interval = spec.start_limit_interval_sec.max(10);
    let quoted_working_dir = systemd_quote(&spec.working_dir);
    let quoted_home_env = systemd_quote(&format!("YOUROS_HOME={home_str}"));

    Ok(format!(
        "[Unit]\n\
Description={description}\n\
After=network-online.target\n\
StartLimitIntervalSec={interval}\n\
StartLimitBurst={burst}\n\
\n\
[Service]\n\
Type=simple\n\
WorkingDirectory={working_dir}\n\
Environment={home_env}\n\
Environment=YOUROS_PORT={port}\n\
Environment=PORT={port}\n\
ExecStart={exec_start}\n\
Restart=on-failure\n\
RestartSec={restart_sec}\n\
\n\
[Install]\n\
WantedBy=default.target\n",
        description = spec.description,
        interval = interval,
        burst = burst,
        working_dir = quoted_working_dir,
        home_env = quoted_home_env,
        port = profile.port,
        exec_start = spec.exec_start,
        restart_sec = restart_sec,
    ))
}

fn systemd_quote(input: &str) -> String {
    let mut out = String::with_capacity(input.len() + 2);
    out.push('"');
    for ch in input.chars() {
        match ch {
            '\\' => out.push_str(r"\\"),
            '"' => out.push_str(r#"\""#),
            _ => out.push(ch),
        }
    }
    out.push('"');
    out
}

fn xml_escape(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for ch in input.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&apos;"),
            _ => out.push(ch),
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn unique_test_root(name: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        std::env::temp_dir().join(format!(
            "youros-supervisor-{name}-{}-{nanos}",
            std::process::id()
        ))
    }

    #[test]
    fn profile_paths_and_labels_are_isolated_between_release_and_dev() {
        let user_home = PathBuf::from("/tmp/youros-sup-isolation");
        let release = RuntimeProfile::release(&user_home);
        let dev = RuntimeProfile::development(&user_home);

        assert_eq!(
            intentional_stop_marker_path(&release),
            user_home.join(".youros").join("engine_intentional_stop")
        );
        assert_eq!(
            intentional_stop_marker_path(&dev),
            user_home.join(".youros-dev").join("engine_intentional_stop")
        );
        assert_eq!(
            migration_journal_path(&release),
            user_home.join(".youros").join("engine_migration_backup.json")
        );
        assert_eq!(
            migration_journal_path(&dev),
            user_home
                .join(".youros-dev")
                .join("engine_migration_backup.json")
        );

        assert_eq!(windows_backend_task_name(&release), r"\yourOS\Backend");
        assert_eq!(windows_backend_task_name(&dev), r"\yourOS-Dev\Backend");
        assert_eq!(windows_watchdog_task_name(&release), r"\yourOS\Watchdog");
        assert_eq!(windows_watchdog_task_name(&dev), r"\yourOS-Dev\Watchdog");
        assert_eq!(windows_restart_task_name(&release), r"\yourOS\Restart");
        assert_eq!(windows_restart_task_name(&dev), r"\yourOS-Dev\Restart");

        assert_eq!(linux_engine_unit_name(&release), "youros-engine.service");
        assert_eq!(linux_engine_unit_name(&dev), "youros-engine-dev.service");

        assert_eq!(windows_run_registry_value_name(&release), "yourOS");
        assert_eq!(windows_run_registry_value_name(&dev), "yourOS-Dev");

        let config_dir = user_home.join(".config");
        assert_eq!(
            linux_autostart_desktop_path(&release, &config_dir),
            config_dir.join("autostart").join("youros.desktop")
        );
        assert_eq!(
            linux_autostart_desktop_path(&dev, &config_dir),
            config_dir.join("autostart").join("youros-dev.desktop")
        );
    }

    #[test]
    fn intentional_stop_marker_write_check_and_clear_are_profile_scoped() {
        let root = unique_test_root("markers");
        let release = RuntimeProfile::release(&root);
        let dev = RuntimeProfile::development(&root);

        assert!(!has_intentional_stop_marker(&release));
        assert!(!has_intentional_stop_marker(&dev));

        write_intentional_stop_marker(&dev).expect("dev marker should write");
        assert!(has_intentional_stop_marker(&dev));
        assert!(
            !has_intentional_stop_marker(&release),
            "dev marker must never affect release profile"
        );

        clear_intentional_stop_marker(&dev).expect("dev marker should clear");
        assert!(!has_intentional_stop_marker(&dev));
        clear_intentional_stop_marker(&dev).expect("clearing absent marker is idempotent");

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn windows_task_xml_enforces_required_settings_and_rejects_prod_label_in_dev() {
        let user_home = PathBuf::from("/tmp/youros-sup-winxml");
        let dev = RuntimeProfile::development(&user_home);

        let valid_spec = WindowsTaskSpec {
            task_name: windows_backend_task_name(&dev).to_string(),
            description: "Runs yourOS dev engine".to_string(),
            user_id: r"CONTOSO\alice".to_string(),
            command: r"C:\Users\alice\AppData\Local\yourOS\pythonw.exe".to_string(),
            arguments: r#"-X utf8 "C:\Program Files\yourOS\run_server.py" --port 18765"#.to_string(),
            working_dir: r"C:\Program Files\yourOS\api".to_string(),
            at_logon: true,
            restart_interval: Some("PT1M".to_string()),
            restart_count: 3,
        };

        let xml = generate_windows_task_xml(&dev, &valid_spec).expect("dev xml should generate");
        assert!(xml.contains("<LogonType>InteractiveToken</LogonType>"));
        assert!(xml.contains("<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"));
        assert!(xml.contains("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>"));
        assert!(xml.contains("<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>"));
        assert!(xml.contains("<Interval>PT1M</Interval>"));
        assert!(xml.contains("<Count>3</Count>"));
        assert!(xml.contains("&quot;C:\\Program Files\\yourOS\\run_server.py&quot;"));

        let bad_spec = WindowsTaskSpec {
            task_name: WINDOWS_RELEASE_BACKEND_TASK.to_string(),
            ..valid_spec
        };
        let err = generate_windows_task_xml(&dev, &bad_spec)
            .expect_err("dev profile must reject production Windows task name");
        assert!(err.contains(r"\yourOS\Backend"));
    }

    #[test]
    fn linux_unit_generation_and_fallback_descriptor_work() {
        let user_home = PathBuf::from("/tmp/youros-sup-linux");
        let release = RuntimeProfile::release(&user_home);

        let unit = generate_linux_systemd_unit(
            &release,
            &LinuxSystemdUnitSpec {
                description: "yourOS local engine".to_string(),
                exec_start: "/opt/youros/runtime/python/bin/python3.13 /opt/youros/api/run_server.py"
                    .to_string(),
                working_dir: "/opt/youros/api".to_string(),
                restart_sec: 5,
                start_limit_burst: 5,
                start_limit_interval_sec: 60,
            },
        )
        .expect("linux systemd unit should generate");

        assert!(unit.contains("Environment=YOUROS_PORT=8000"));
        assert!(unit.contains("Restart=on-failure"));
        assert!(unit.contains("RestartSec=5"));
        assert!(unit.contains("StartLimitBurst=5"));
        assert!(unit.contains("WantedBy=default.target"));

        let managed = resolve_linux_persistence_mode(&release, true);
        assert_eq!(managed.mode, BackgroundPersistenceMode::ManagedService);
        assert_eq!(managed.service_label, "youros-engine.service");
        assert!(managed.supports_background_restart);

        let fallback = resolve_linux_persistence_mode(&release, false);
        assert_eq!(
            fallback.mode,
            BackgroundPersistenceMode::ChildProcessFallback
        );
        assert!(!fallback.supports_background_restart);

        let desktop_entry =
            generate_linux_autostart_desktop_entry(&release, Path::new("/usr/bin/youros-desktop"));
        assert!(desktop_entry.contains("Name=yourOS"));
        assert!(desktop_entry.contains("Exec=\"/usr/bin/youros-desktop\""));
    }

    #[test]
    fn linux_unit_quotes_paths_with_spaces_and_internal_quotes() {
        let user_home = PathBuf::from(r#"/home/jane "dev" doe"#);
        let release = RuntimeProfile::release(&user_home);

        let unit = generate_linux_systemd_unit(
            &release,
            &LinuxSystemdUnitSpec {
                description: "yourOS local engine".to_string(),
                exec_start: "\"/opt/your OS/runtime/python3.13\" \"/opt/your OS/api/run_server.py\""
                    .to_string(),
                working_dir: r#"/opt/your OS/api "v2""#.to_string(),
                restart_sec: 5,
                start_limit_burst: 5,
                start_limit_interval_sec: 60,
            },
        )
        .expect("linux systemd unit with spaces should generate");

        assert!(unit.contains(r#"WorkingDirectory="/opt/your OS/api \"v2\"""#));
        let expected_env = format!(
            "Environment={}",
            systemd_quote(&format!("YOUROS_HOME={}", release.youros_home.display()))
        );
        assert!(unit.contains(&expected_env));
    }
}
