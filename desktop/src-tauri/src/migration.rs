use crate::runtime_profile::{RuntimeMode, RuntimeProfile};
use crate::supervisor::migration_journal_path;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub const MIGRATION_JOURNAL_SCHEMA_VERSION: u32 = 2;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MigrationPhase {
    BackupCreated,
    TerminalStopped,
    DesktopRegistered,
    Verifying,
    Completed,
    RolledBack,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct ServiceBackup {
    #[serde(default)]
    pub plist_path: Option<String>,
    #[serde(default)]
    pub windows_task_prefix: Option<String>,
    #[serde(default)]
    pub windows_task_names: Vec<String>,
    #[serde(default)]
    pub systemd_unit_name: Option<String>,
}

pub type MigrationServiceBackup = ServiceBackup;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(from = "MigrationJournalWire")]
pub struct MigrationJournal {
    pub schema_version: u32,
    pub migration_id: String,
    pub phase: MigrationPhase,
    pub profile_mode: String,
    pub youros_home: String,
    pub started_at: String,
    pub updated_at: String,
    pub previous_owner: Option<Value>,
    pub new_owner: Option<Value>,
    pub service_backup: ServiceBackup,
    pub phase_history: Vec<Value>,
    pub last_error: Option<String>,
}

#[derive(Debug, Deserialize)]
struct MigrationJournalWire {
    schema_version: u32,
    #[serde(default)]
    migration_id: String,
    phase: MigrationPhase,
    #[serde(default)]
    profile_mode: Option<String>,
    #[serde(default)]
    profile: Option<String>,
    #[serde(default)]
    youros_home: Option<String>,
    #[serde(default)]
    data_dir: Option<String>,
    #[serde(default)]
    started_at: Option<String>,
    #[serde(default)]
    created_at: Option<String>,
    #[serde(default)]
    updated_at: String,
    #[serde(default)]
    previous_owner: Option<Value>,
    #[serde(default)]
    new_owner: Option<Value>,
    #[serde(default)]
    service_backup: Option<ServiceBackup>,
    #[serde(default)]
    service_metadata: Option<ServiceBackup>,
    #[serde(default)]
    phase_history: Vec<Value>,
    #[serde(default)]
    last_error: Option<String>,
}

impl From<MigrationJournalWire> for MigrationJournal {
    fn from(wire: MigrationJournalWire) -> Self {
        Self {
            schema_version: wire.schema_version,
            migration_id: wire.migration_id,
            phase: wire.phase,
            profile_mode: wire.profile_mode.or(wire.profile).unwrap_or_default(),
            youros_home: wire.youros_home.or(wire.data_dir).unwrap_or_default(),
            started_at: wire.started_at.or(wire.created_at).unwrap_or_default(),
            updated_at: wire.updated_at,
            previous_owner: wire.previous_owner,
            new_owner: wire.new_owner,
            service_backup: wire
                .service_backup
                .or(wire.service_metadata)
                .unwrap_or_default(),
            phase_history: wire.phase_history,
            last_error: wire.last_error,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MigrationRecoveryAction {
    NoPendingMigration,
    AlreadyFinished(MigrationPhase),
    CompletedPendingVerification,
    RolledBackFrom {
        interrupted_phase: MigrationPhase,
        reason: String,
    },
}

pub trait MigrationHooks {
    fn stop_terminal_engine(&self) -> Result<(), String>;
    fn register_desktop_engine(&self) -> Result<(), String>;
    fn verify_desktop_engine(&self) -> Result<(), String>;
    fn unregister_desktop_engine(&self) -> Result<(), String>;
    fn restore_terminal_engine(&self, backup: &ServiceBackup) -> Result<(), String>;
}

impl MigrationJournal {
    pub fn new(
        profile: &RuntimeProfile,
        migration_id: impl Into<String>,
        service_backup: ServiceBackup,
    ) -> Self {
        let now = now_timestamp_string();
        let profile_mode = match profile.mode {
            RuntimeMode::Release => "release".to_string(),
            RuntimeMode::Development => "development".to_string(),
        };
        Self {
            schema_version: MIGRATION_JOURNAL_SCHEMA_VERSION,
            migration_id: migration_id.into(),
            phase: MigrationPhase::BackupCreated,
            profile_mode,
            youros_home: profile.youros_home.to_string_lossy().into_owned(),
            started_at: now.clone(),
            updated_at: now.clone(),
            previous_owner: None,
            new_owner: None,
            service_backup,
            phase_history: vec![json!({
                "phase": MigrationPhase::BackupCreated,
                "at": now,
                "detail": "Migration backup created."
            })],
            last_error: None,
        }
    }

    fn record_phase(&mut self, phase: MigrationPhase, detail: impl Into<String>) {
        let now = now_timestamp_string();
        self.phase = phase;
        self.updated_at = now.clone();
        self.phase_history.push(json!({
            "phase": phase,
            "at": now,
            "detail": detail.into()
        }));
    }
}

/// Atomically writes the migration journal to `<profile.youros_home>/engine_migration_backup.json`
/// via a temporary sibling file and rename so partial writes cannot corrupt recovery state.
pub fn write_migration_journal(
    profile: &RuntimeProfile,
    journal: &MigrationJournal,
) -> Result<PathBuf, String> {
    if Path::new(&journal.youros_home) != profile.youros_home.as_path() {
        return Err(format!(
            "Migration journal home '{}' does not match active profile home '{}'.",
            journal.youros_home,
            profile.youros_home.display()
        ));
    }

    fs::create_dir_all(&profile.youros_home).map_err(|err| {
        format!(
            "Could not create profile home directory '{}': {err}",
            profile.youros_home.display()
        )
    })?;

    let target = migration_journal_path(profile);
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let temp = profile.youros_home.join(format!(
        ".engine_migration_backup.tmp.{}.{nanos}",
        std::process::id()
    ));

    let serialized = serde_json::to_vec_pretty(journal)
        .map_err(|err| format!("Could not serialize migration journal: {err}"))?;
    fs::write(&temp, serialized).map_err(|err| {
        format!(
            "Could not write temporary migration journal '{}': {err}",
            temp.display()
        )
    })?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&temp, fs::Permissions::from_mode(0o600));
    }
    fs::rename(&temp, &target).map_err(|err| {
        let _ = fs::remove_file(&temp);
        format!(
            "Could not finalize migration journal '{}': {err}",
            target.display()
        )
    })?;

    Ok(target)
}

pub fn read_migration_journal(
    profile: &RuntimeProfile,
) -> Result<Option<MigrationJournal>, String> {
    let path = migration_journal_path(profile);
    if !path.is_file() {
        return Ok(None);
    }
    let raw = fs::read_to_string(&path).map_err(|err| {
        format!(
            "Could not read migration journal '{}': {err}",
            path.display()
        )
    })?;
    let journal: MigrationJournal = serde_json::from_str(&raw).map_err(|err| {
        format!(
            "Migration journal '{}' is invalid JSON: {err}",
            path.display()
        )
    })?;
    if Path::new(&journal.youros_home) != profile.youros_home.as_path() {
        return Err(format!(
            "Migration journal home '{}' does not match active profile home '{}'.",
            journal.youros_home,
            profile.youros_home.display()
        ));
    }
    Ok(Some(journal))
}

/// Runs a full journaled terminal-to-desktop migration, persisting every phase
/// atomically and rolling back automatically if any step fails.
pub fn run_migration(
    profile: &RuntimeProfile,
    migration_id: impl Into<String>,
    service_backup: ServiceBackup,
    hooks: &dyn MigrationHooks,
) -> Result<MigrationJournal, String> {
    let mut journal = MigrationJournal::new(profile, migration_id, service_backup);
    write_migration_journal(profile, &journal)?;

    if let Err(err) = hooks.stop_terminal_engine() {
        journal.last_error = Some(err.clone());
        journal.record_phase(MigrationPhase::RolledBack, err.clone());
        write_migration_journal(profile, &journal)?;
        return Err(format!("Could not stop terminal engine: {err}"));
    }
    journal.record_phase(MigrationPhase::TerminalStopped, "Stopped terminal engine.");
    write_migration_journal(profile, &journal)?;

    if let Err(err) = hooks.register_desktop_engine() {
        let restore_err = hooks.restore_terminal_engine(&journal.service_backup).err();
        let reason = match restore_err {
            Some(rerr) => format!("{err}; rollback warning: {rerr}"),
            None => err.clone(),
        };
        journal.last_error = Some(reason.clone());
        journal.record_phase(MigrationPhase::RolledBack, reason);
        write_migration_journal(profile, &journal)?;
        return Err(format!("Could not register desktop engine: {err}"));
    }
    journal.record_phase(
        MigrationPhase::DesktopRegistered,
        "Registered desktop engine service.",
    );
    write_migration_journal(profile, &journal)?;

    journal.record_phase(MigrationPhase::Verifying, "Verifying desktop engine health.");
    write_migration_journal(profile, &journal)?;

    if let Err(err) = hooks.verify_desktop_engine() {
        let _ = hooks.unregister_desktop_engine();
        let restore_err = hooks.restore_terminal_engine(&journal.service_backup).err();
        let reason = match restore_err {
            Some(rerr) => format!("{err}; rollback warning: {rerr}"),
            None => err.clone(),
        };
        journal.last_error = Some(reason.clone());
        journal.record_phase(MigrationPhase::RolledBack, reason);
        write_migration_journal(profile, &journal)?;
        return Err(format!("Desktop engine verification failed: {err}"));
    }

    journal.last_error = None;
    journal.record_phase(MigrationPhase::Completed, "Desktop engine verified.");
    write_migration_journal(profile, &journal)?;
    Ok(journal)
}

/// Checks `<profile.youros_home>/engine_migration_backup.json` on startup and
/// safely completes or rolls back a migration interrupted at any intermediate phase.
pub fn recover_interrupted_migration(
    profile: &RuntimeProfile,
    hooks: &dyn MigrationHooks,
) -> Result<MigrationRecoveryAction, String> {
    let Some(mut journal) = read_migration_journal(profile)? else {
        return Ok(MigrationRecoveryAction::NoPendingMigration);
    };

    let interrupted_phase = journal.phase;
    match interrupted_phase {
        MigrationPhase::Completed | MigrationPhase::RolledBack => {
            Ok(MigrationRecoveryAction::AlreadyFinished(interrupted_phase))
        }
        MigrationPhase::BackupCreated => {
            let reason =
                "Migration stopped before touching the terminal engine; marked rolled back."
                    .to_string();
            journal.last_error = Some(reason.clone());
            journal.record_phase(MigrationPhase::RolledBack, reason.clone());
            write_migration_journal(profile, &journal)?;
            Ok(MigrationRecoveryAction::RolledBackFrom {
                interrupted_phase,
                reason,
            })
        }
        MigrationPhase::TerminalStopped => {
            hooks.restore_terminal_engine(&journal.service_backup)?;
            let reason =
                "Migration stopped after stopping the terminal engine; terminal engine restored."
                    .to_string();
            journal.last_error = Some(reason.clone());
            journal.record_phase(MigrationPhase::RolledBack, reason.clone());
            write_migration_journal(profile, &journal)?;
            Ok(MigrationRecoveryAction::RolledBackFrom {
                interrupted_phase,
                reason,
            })
        }
        MigrationPhase::DesktopRegistered => {
            hooks.unregister_desktop_engine()?;
            hooks.restore_terminal_engine(&journal.service_backup)?;
            let reason = "Migration stopped after registering desktop service; unregistered desktop service and restored terminal engine.".to_string();
            journal.last_error = Some(reason.clone());
            journal.record_phase(MigrationPhase::RolledBack, reason.clone());
            write_migration_journal(profile, &journal)?;
            Ok(MigrationRecoveryAction::RolledBackFrom {
                interrupted_phase,
                reason,
            })
        }
        MigrationPhase::Verifying => match hooks.verify_desktop_engine() {
            Ok(()) => {
                journal.last_error = None;
                journal.record_phase(
                    MigrationPhase::Completed,
                    "Completed pending verification on startup.",
                );
                write_migration_journal(profile, &journal)?;
                Ok(MigrationRecoveryAction::CompletedPendingVerification)
            }
            Err(verify_err) => {
                hooks.unregister_desktop_engine()?;
                hooks.restore_terminal_engine(&journal.service_backup)?;
                let reason = format!(
                    "Verification after interruption failed ({verify_err}); rolled back to terminal engine."
                );
                journal.last_error = Some(reason.clone());
                journal.record_phase(MigrationPhase::RolledBack, reason.clone());
                write_migration_journal(profile, &journal)?;
                Ok(MigrationRecoveryAction::RolledBackFrom {
                    interrupted_phase,
                    reason,
                })
            }
        },
    }
}

fn now_timestamp_string() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    format!("{secs}")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    struct RecordingHooks {
        calls: RefCell<Vec<&'static str>>,
        verify_fails: bool,
    }

    impl RecordingHooks {
        fn new(verify_fails: bool) -> Self {
            Self {
                calls: RefCell::new(Vec::new()),
                verify_fails,
            }
        }

        fn calls(&self) -> Vec<&'static str> {
            self.calls.borrow().clone()
        }
    }

    impl MigrationHooks for RecordingHooks {
        fn stop_terminal_engine(&self) -> Result<(), String> {
            self.calls.borrow_mut().push("stop_terminal");
            Ok(())
        }

        fn register_desktop_engine(&self) -> Result<(), String> {
            self.calls.borrow_mut().push("register_desktop");
            Ok(())
        }

        fn verify_desktop_engine(&self) -> Result<(), String> {
            self.calls.borrow_mut().push("verify_desktop");
            if self.verify_fails {
                Err("health endpoint unreachable".to_string())
            } else {
                Ok(())
            }
        }

        fn unregister_desktop_engine(&self) -> Result<(), String> {
            self.calls.borrow_mut().push("unregister_desktop");
            Ok(())
        }

        fn restore_terminal_engine(&self, _backup: &ServiceBackup) -> Result<(), String> {
            self.calls.borrow_mut().push("restore_terminal");
            Ok(())
        }
    }

    fn temp_home(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        std::env::temp_dir().join(format!(
            "youros-migration-{label}-{}-{nanos}",
            std::process::id()
        ))
    }

    fn sample_backup() -> ServiceBackup {
        ServiceBackup {
            plist_path: None,
            windows_task_prefix: None,
            windows_task_names: Vec::new(),
            systemd_unit_name: Some("youros-engine-dev.service".to_string()),
        }
    }

    #[test]
    fn recovery_handles_every_intermediate_phase() {
        let root = temp_home("all-phases");
        let dev = RuntimeProfile::development(&root);

        // No journal -> NoPendingMigration.
        let hooks = RecordingHooks::new(false);
        assert_eq!(
            recover_interrupted_migration(&dev, &hooks).unwrap(),
            MigrationRecoveryAction::NoPendingMigration
        );

        // BackupCreated -> rolls back without calling restore/unregister.
        let mut journal = MigrationJournal::new(&dev, "mig-1", sample_backup());
        assert_eq!(journal.schema_version, 2);
        journal.phase = MigrationPhase::BackupCreated;
        write_migration_journal(&dev, &journal).unwrap();
        let hooks = RecordingHooks::new(false);
        let outcome = recover_interrupted_migration(&dev, &hooks).unwrap();
        assert!(matches!(
            outcome,
            MigrationRecoveryAction::RolledBackFrom {
                interrupted_phase: MigrationPhase::BackupCreated,
                ..
            }
        ));
        assert!(hooks.calls().is_empty());

        // TerminalStopped -> restores terminal engine.
        journal.phase = MigrationPhase::TerminalStopped;
        write_migration_journal(&dev, &journal).unwrap();
        let hooks = RecordingHooks::new(false);
        let outcome = recover_interrupted_migration(&dev, &hooks).unwrap();
        assert!(matches!(
            outcome,
            MigrationRecoveryAction::RolledBackFrom {
                interrupted_phase: MigrationPhase::TerminalStopped,
                ..
            }
        ));
        assert_eq!(hooks.calls(), vec!["restore_terminal"]);

        // DesktopRegistered -> unregisters desktop and restores terminal engine.
        journal.phase = MigrationPhase::DesktopRegistered;
        write_migration_journal(&dev, &journal).unwrap();
        let hooks = RecordingHooks::new(false);
        let outcome = recover_interrupted_migration(&dev, &hooks).unwrap();
        assert!(matches!(
            outcome,
            MigrationRecoveryAction::RolledBackFrom {
                interrupted_phase: MigrationPhase::DesktopRegistered,
                ..
            }
        ));
        assert_eq!(hooks.calls(), vec!["unregister_desktop", "restore_terminal"]);

        // Verifying (healthy) -> completes pending verification.
        journal.phase = MigrationPhase::Verifying;
        write_migration_journal(&dev, &journal).unwrap();
        let hooks = RecordingHooks::new(false);
        assert_eq!(
            recover_interrupted_migration(&dev, &hooks).unwrap(),
            MigrationRecoveryAction::CompletedPendingVerification
        );
        assert_eq!(hooks.calls(), vec!["verify_desktop"]);
        assert_eq!(
            read_migration_journal(&dev).unwrap().unwrap().phase,
            MigrationPhase::Completed
        );

        // Verifying (unhealthy) -> unregisters desktop and restores terminal engine.
        journal.phase = MigrationPhase::Verifying;
        write_migration_journal(&dev, &journal).unwrap();
        let hooks = RecordingHooks::new(true);
        let outcome = recover_interrupted_migration(&dev, &hooks).unwrap();
        assert!(matches!(
            outcome,
            MigrationRecoveryAction::RolledBackFrom {
                interrupted_phase: MigrationPhase::Verifying,
                ..
            }
        ));
        assert_eq!(
            hooks.calls(),
            vec!["verify_desktop", "unregister_desktop", "restore_terminal"]
        );
        assert_eq!(
            read_migration_journal(&dev).unwrap().unwrap().phase,
            MigrationPhase::RolledBack
        );

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn migration_journal_enforces_profile_isolation() {
        let root = temp_home("isolation");
        let release = RuntimeProfile::release(&root);
        let dev = RuntimeProfile::development(&root);

        let hooks = RecordingHooks::new(false);
        let completed = run_migration(&dev, "mig-dev", sample_backup(), &hooks)
            .expect("dev migration should succeed");
        assert_eq!(completed.schema_version, 2);
        assert_eq!(completed.phase, MigrationPhase::Completed);
        assert!(migration_journal_path(&dev).is_file());
        assert!(
            !migration_journal_path(&release).is_file(),
            "dev migration must never write into release home"
        );

        let wrong_profile_err = write_migration_journal(&release, &completed)
            .expect_err("writing a dev journal to release profile must fail");
        assert!(wrong_profile_err.contains("does not match active profile home"));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn deserializes_python_written_v2_journal_json() {
        let root = temp_home("python-v2");
        let dev = RuntimeProfile::development(&root);
        fs::create_dir_all(&dev.youros_home).unwrap();

        // Exact canonical v2 JSON format produced by Python record_migration_snapshot
        // (zero duplicate alias keys).
        let python_canonical_v2 = json!({
            "schema_version": 2,
            "migration_id": "mig-py-2027",
            "phase": "terminal_stopped",
            "profile_mode": "development",
            "youros_home": dev.youros_home.to_string_lossy(),
            "started_at": "2027-01-01T10:00:00+00:00",
            "updated_at": "2027-01-01T10:01:00+00:00",
            "previous_owner": {
                "install_method": "terminal",
                "port": 18765,
                "protocol": "http",
                "executable_path": "/usr/local/bin/python3",
                "plist_path": null
            },
            "new_owner": {
                "install_method": "windows_app",
                "port": 18765,
                "protocol": "http",
                "executable_path": "C:\\Users\\test\\AppData\\Local\\yourOS\\runtime\\python\\pythonw.exe",
                "plist_path": null
            },
            "service_backup": {
                "plist_path": null,
                "windows_task_prefix": "\\yourOS-Dev",
                "windows_task_names": ["\\yourOS-Dev\\Backend", "\\yourOS-Dev\\Watchdog"],
                "systemd_unit_name": "youros-engine-dev.service"
            },
            "phase_history": [
                {"phase": "backup_created", "at": "2027-01-01T10:00:00+00:00", "detail": "snapshot"},
                {"phase": "terminal_stopped", "at": "2027-01-01T10:01:00+00:00", "detail": "stopped"}
            ],
            "last_error": null,
            "reversible": true,
            "rollback_steps": [
                "Re-enable the Linux systemd user service 'youros-engine-dev.service'."
            ],
            "notes": ""
        });

        // Confirm zero duplicate alias keys in the canonical v2 JSON fixture.
        let obj = python_canonical_v2.as_object().unwrap();
        assert!(!obj.contains_key("profile"));
        assert!(!obj.contains_key("data_dir"));
        assert!(!obj.contains_key("created_at"));
        assert!(!obj.contains_key("service_metadata"));

        fs::write(
            migration_journal_path(&dev),
            serde_json::to_vec_pretty(&python_canonical_v2).unwrap(),
        )
        .unwrap();

        let loaded = read_migration_journal(&dev)
            .expect("Python canonical v2 journal should read cleanly")
            .expect("journal should exist");
        assert_eq!(loaded.schema_version, 2);
        assert_eq!(loaded.migration_id, "mig-py-2027");
        assert_eq!(loaded.phase, MigrationPhase::TerminalStopped);
        assert_eq!(loaded.profile_mode, "development");
        assert_eq!(loaded.youros_home, dev.youros_home.to_string_lossy());
        assert_eq!(loaded.started_at, "2027-01-01T10:00:00+00:00");
        assert_eq!(
            loaded.service_backup.windows_task_prefix.as_deref(),
            Some(r"\yourOS-Dev")
        );
        assert_eq!(
            loaded.service_backup.windows_task_names,
            vec![r"\yourOS-Dev\Backend", r"\yourOS-Dev\Watchdog"]
        );
        assert_eq!(
            loaded.service_backup.systemd_unit_name.as_deref(),
            Some("youros-engine-dev.service")
        );
        assert_eq!(loaded.phase_history.len(), 2);
        assert!(loaded.previous_owner.is_some());
        assert!(loaded.new_owner.is_some());

        let _ = fs::remove_dir_all(&root);
    }
}
