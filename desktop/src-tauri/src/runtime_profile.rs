use std::fmt;
use std::path::{Component, Path, PathBuf};
use url::Url;

pub const RELEASE_BUNDLE_IDENTIFIER: &str = "com.getyouros.desktop";
pub const DEV_BUNDLE_IDENTIFIER: &str = "com.getyouros.desktop.dev";

pub const RELEASE_PORT: u16 = 8000;
pub const DEV_PORT: u16 = 18765;

pub const RELEASE_BACKEND_LABEL: &str = "com.youros.backend";
pub const RELEASE_WATCHDOG_LABEL: &str = "com.youros.watchdog";
pub const DEV_BACKEND_LABEL: &str = "com.youros.dev.backend";
pub const DEV_WATCHDOG_LABEL: &str = "com.youros.dev.watchdog";

pub const PRODUCTION_SERVICE_LABELS: &[&str] = &[
    RELEASE_BACKEND_LABEL,
    RELEASE_WATCHDOG_LABEL,
    "youros-backend",
    "youros-watchdog",
    r"\yourOS\Backend",
    r"\yourOS\Watchdog",
    r"\yourOS\Restart",
    "youros-engine.service",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RuntimeMode {
    Release,
    Development,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RuntimeIsolationError {
    DevTargetsProductionPort(u16),
    DevTargetsProductionServiceLabel(String),
    DevTargetsProductionHome(PathBuf),
}

impl fmt::Display for RuntimeIsolationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::DevTargetsProductionPort(port) => write!(
                f,
                "Development runtime profile cannot use production port {port}."
            ),
            Self::DevTargetsProductionServiceLabel(label) => write!(
                f,
                "Development runtime profile cannot target production service '{label}'."
            ),
            Self::DevTargetsProductionHome(path) => write!(
                f,
                "Development runtime profile cannot use production home directory '{}'.",
                path.display()
            ),
        }
    }
}

impl std::error::Error for RuntimeIsolationError {}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RuntimeProfile {
    pub mode: RuntimeMode,
    pub identifier: String,
    pub host: String,
    pub port: u16,
    pub default_scheme: String,
    pub youros_home: PathBuf,
    pub backend_label: String,
    pub watchdog_label: String,
}

impl RuntimeProfile {
    pub fn release(user_home: &Path) -> Self {
        Self {
            mode: RuntimeMode::Release,
            identifier: RELEASE_BUNDLE_IDENTIFIER.to_string(),
            host: "127.0.0.1".to_string(),
            port: RELEASE_PORT,
            default_scheme: "http".to_string(),
            youros_home: user_home.join(".youros"),
            backend_label: RELEASE_BACKEND_LABEL.to_string(),
            watchdog_label: RELEASE_WATCHDOG_LABEL.to_string(),
        }
    }

    pub fn development(user_home: &Path) -> Self {
        Self {
            mode: RuntimeMode::Development,
            identifier: DEV_BUNDLE_IDENTIFIER.to_string(),
            host: "127.0.0.1".to_string(),
            port: DEV_PORT,
            default_scheme: "http".to_string(),
            youros_home: user_home.join(".youros-dev"),
            backend_label: DEV_BACKEND_LABEL.to_string(),
            watchdog_label: DEV_WATCHDOG_LABEL.to_string(),
        }
    }

    pub fn resolve(
        identifier: Option<&str>,
        env_profile: Option<&str>,
        env_dev_mode: Option<&str>,
        env_home_override: Option<&Path>,
        env_port_override: Option<u16>,
        user_home: &Path,
    ) -> Result<Self, RuntimeIsolationError> {
        let requested_profile = env_profile.map(|s| s.trim().to_ascii_lowercase());
        let dev_flag = env_dev_mode.map(|s| s.trim() == "1").unwrap_or(false);
        let trimmed_id = identifier.map(str::trim);

        let is_dev = matches!(requested_profile.as_deref(), Some("development") | Some("dev"))
            || dev_flag
            || trimmed_id != Some(RELEASE_BUNDLE_IDENTIFIER);

        let mut profile = if is_dev {
            Self::development(user_home)
        } else {
            Self::release(user_home)
        };

        if let Some(custom_home) = env_home_override {
            profile.youros_home = custom_home.to_path_buf();
        }
        if let Some(custom_port) = env_port_override {
            profile.port = custom_port;
        }

        profile.validate_target_isolation(user_home)?;
        Ok(profile)
    }

    pub fn validate_target_isolation(
        &self,
        user_home: &Path,
    ) -> Result<(), RuntimeIsolationError> {
        if self.mode != RuntimeMode::Development {
            return Ok(());
        }

        if self.port == RELEASE_PORT {
            return Err(RuntimeIsolationError::DevTargetsProductionPort(self.port));
        }

        self.validate_service_label(&self.backend_label)?;
        self.validate_service_label(&self.watchdog_label)?;

        let prod_home = user_home.join(".youros");
        if normalize_path(&self.youros_home) == normalize_path(&prod_home) {
            return Err(RuntimeIsolationError::DevTargetsProductionHome(
                self.youros_home.clone(),
            ));
        }

        Ok(())
    }

    pub fn validate_service_label(
        &self,
        service_label: &str,
    ) -> Result<(), RuntimeIsolationError> {
        if self.mode != RuntimeMode::Development {
            return Ok(());
        }
        let normalized = service_label.trim().to_ascii_lowercase();
        if PRODUCTION_SERVICE_LABELS
            .iter()
            .any(|prod| prod.eq_ignore_ascii_case(&normalized))
        {
            return Err(RuntimeIsolationError::DevTargetsProductionServiceLabel(
                service_label.to_string(),
            ));
        }
        Ok(())
    }

    pub fn engine_auth_secret_path(&self) -> PathBuf {
        self.youros_home.join("engine_auth_secret")
    }

    pub fn engine_owner_record_path(&self) -> PathBuf {
        self.youros_home.join("engine_owner.json")
    }

    pub fn origin_url(&self, scheme_override: Option<&str>) -> Url {
        let raw_scheme = scheme_override
            .unwrap_or(&self.default_scheme)
            .trim()
            .to_ascii_lowercase();
        let scheme = if raw_scheme == "https" {
            "https"
        } else {
            "http"
        };
        let raw = format!("{scheme}://{}:{}", self.host, self.port);
        Url::parse(&raw).expect("loopback runtime origin URL must always be valid")
    }
}

fn normalize_path(path: &Path) -> PathBuf {
    let mut normalized = PathBuf::new();
    let mut has_root = false;
    let mut normal_depth: usize = 0;

    for component in path.components() {
        match component {
            Component::Prefix(prefix) => {
                normalized.push(prefix.as_os_str());
            }
            Component::RootDir => {
                has_root = true;
                normalized.push(component.as_os_str());
            }
            Component::CurDir => {}
            Component::ParentDir => {
                if normal_depth > 0 {
                    normalized.pop();
                    normal_depth -= 1;
                } else if !has_root {
                    normalized.push(component.as_os_str());
                }
            }
            Component::Normal(segment) => {
                normalized.push(segment);
                normal_depth += 1;
            }
        }
    }

    normalized
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn release_profile_uses_production_defaults() {
        let home = PathBuf::from("/tmp/youros-test-user");
        let profile = RuntimeProfile::release(&home);
        assert_eq!(profile.mode, RuntimeMode::Release);
        assert_eq!(profile.identifier, RELEASE_BUNDLE_IDENTIFIER);
        assert_eq!(profile.port, RELEASE_PORT);
        assert_eq!(profile.youros_home, home.join(".youros"));
        assert_eq!(
            profile.engine_auth_secret_path(),
            home.join(".youros").join("engine_auth_secret")
        );
        assert_eq!(
            profile.engine_owner_record_path(),
            home.join(".youros").join("engine_owner.json")
        );
        assert_eq!(profile.origin_url(None).as_str(), "http://127.0.0.1:8000/");
        assert!(profile.validate_target_isolation(&home).is_ok());
    }

    #[test]
    fn development_profile_uses_isolated_defaults() {
        let home = PathBuf::from("/tmp/youros-test-user");
        let profile = RuntimeProfile::development(&home);
        assert_eq!(profile.mode, RuntimeMode::Development);
        assert_eq!(profile.identifier, DEV_BUNDLE_IDENTIFIER);
        assert_eq!(profile.port, DEV_PORT);
        assert_eq!(profile.youros_home, home.join(".youros-dev"));
        assert_eq!(profile.origin_url(None).as_str(), "http://127.0.0.1:18765/");
        assert!(profile.validate_target_isolation(&home).is_ok());
    }

    #[test]
    fn dev_profile_rejects_production_port() {
        let home = PathBuf::from("/tmp/youros-test-user");
        let err = RuntimeProfile::resolve(
            Some(DEV_BUNDLE_IDENTIFIER),
            None,
            None,
            None,
            Some(RELEASE_PORT),
            &home,
        )
        .expect_err("dev must not target port 8000");
        assert_eq!(err, RuntimeIsolationError::DevTargetsProductionPort(8000));
    }

    #[test]
    fn dev_profile_rejects_production_home_directory() {
        let home = PathBuf::from("/tmp/youros-test-user");
        let prod_home = home.join(".youros");
        let err = RuntimeProfile::resolve(
            Some(DEV_BUNDLE_IDENTIFIER),
            None,
            None,
            Some(&prod_home),
            None,
            &home,
        )
        .expect_err("dev must not target ~/.youros");
        assert_eq!(
            err,
            RuntimeIsolationError::DevTargetsProductionHome(prod_home)
        );
    }

    #[test]
    fn dev_profile_rejects_production_service_labels() {
        let home = PathBuf::from("/tmp/youros-test-user");
        let mut profile = RuntimeProfile::development(&home);
        profile.backend_label = RELEASE_BACKEND_LABEL.to_string();
        let err = profile
            .validate_target_isolation(&home)
            .expect_err("dev must not target production backend label");
        assert_eq!(
            err,
            RuntimeIsolationError::DevTargetsProductionServiceLabel(
                RELEASE_BACKEND_LABEL.to_string()
            )
        );

        let clean_dev = RuntimeProfile::development(&home);
        assert_eq!(
            clean_dev.validate_service_label(RELEASE_WATCHDOG_LABEL),
            Err(RuntimeIsolationError::DevTargetsProductionServiceLabel(
                RELEASE_WATCHDOG_LABEL.to_string()
            ))
        );
        assert_eq!(
            clean_dev.validate_service_label("youros-backend"),
            Err(RuntimeIsolationError::DevTargetsProductionServiceLabel(
                "youros-backend".to_string()
            ))
        );
    }

    #[test]
    fn dev_profile_rejects_traversal_to_production_home() {
        let home = PathBuf::from("/tmp/youros-test-user");
        let candidates = [
            home.join("x").join("..").join(".youros"),
            home.join(".").join(".youros"),
            home.join(".youros-dev").join("..").join(".youros"),
        ];
        for candidate in candidates {
            let err = RuntimeProfile::resolve(
                Some(DEV_BUNDLE_IDENTIFIER),
                None,
                None,
                Some(&candidate),
                None,
                &home,
            )
            .expect_err("path traversal resolving to ~/.youros must be rejected");
            assert_eq!(
                err,
                RuntimeIsolationError::DevTargetsProductionHome(candidate)
            );
        }
    }

    #[test]
    fn dev_profile_rejects_windows_and_linux_production_service_labels() {
        let home = PathBuf::from("/tmp/youros-test-user");
        let dev = RuntimeProfile::development(&home);
        for label in [
            r"\yourOS\Backend",
            r"\youros\backend",
            r"\yourOS\Watchdog",
            r"\yourOS\Restart",
            "youros-engine.service",
            "YOUROS-ENGINE.SERVICE",
        ] {
            assert_eq!(
                dev.validate_service_label(label),
                Err(RuntimeIsolationError::DevTargetsProductionServiceLabel(
                    label.to_string()
                ))
            );
        }
    }
}
