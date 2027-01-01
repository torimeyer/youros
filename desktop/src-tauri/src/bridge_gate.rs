use crate::engine_auth::generate_nonce;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fmt;
use subtle::ConstantTimeEq;
use url::Url;

pub const MAX_EXTERNAL_URL_LEN: usize = 2048;

pub const ALLOWED_COMMANDS: &[&str] = &[
    "pickWorkspaceFolder",
    "openExternalURL",
    "getShellCapabilities",
    "focusMainWindow",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum DesktopPlatform {
    Windows,
    Linux,
}

impl DesktopPlatform {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Windows => "windows",
            Self::Linux => "linux",
        }
    }

    pub fn current() -> Self {
        #[cfg(target_os = "windows")]
        {
            Self::Windows
        }
        #[cfg(not(target_os = "windows"))]
        {
            Self::Linux
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct VerifiedOrigin {
    pub scheme: String,
    pub host: String,
    pub port: u16,
}

impl VerifiedOrigin {
    pub fn from_url(url: &Url) -> Option<Self> {
        let scheme = url.scheme().to_ascii_lowercase();
        let host = url.host_str()?.to_ascii_lowercase();
        let port = url.port_or_known_default()?;
        Some(Self { scheme, host, port })
    }

    pub fn js_origin(&self) -> String {
        let is_default = (self.scheme == "http" && self.port == 80)
            || (self.scheme == "https" && self.port == 443);
        if is_default {
            format!("{}://{}", self.scheme, self.host)
        } else {
            format!("{}://{}:{}", self.scheme, self.host, self.port)
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FrameContext {
    pub is_main_frame: bool,
    pub origin: VerifiedOrigin,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BridgeInvokeRequest {
    pub token: String,
    pub command: String,
    #[serde(default)]
    pub args: Value,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BridgeCommand {
    PickWorkspaceFolder { create_if_missing: bool },
    OpenExternalUrl(Url),
    GetShellCapabilities,
    FocusMainWindow,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BridgeGateError {
    EngineNotAuthenticated,
    SubframeRejected,
    OriginMismatch { expected: String, actual: String },
    InvalidToken,
    DisallowedCommand(String),
    InvalidArguments { command: String, reason: String },
}

impl fmt::Display for BridgeGateError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::EngineNotAuthenticated => write!(
                f,
                "Native bridge is locked until engine ownership is verified."
            ),
            Self::SubframeRejected => {
                write!(f, "Native bridge rejected a request from a subframe.")
            }
            Self::OriginMismatch { expected, actual } => write!(
                f,
                "Native bridge rejected origin '{actual}' (expected '{expected}')."
            ),
            Self::InvalidToken => {
                write!(f, "Native bridge rejected a missing or invalid launch token.")
            }
            Self::DisallowedCommand(cmd) => {
                write!(f, "Native bridge command '{cmd}' is not allowed.")
            }
            Self::InvalidArguments { command, reason } => {
                write!(f, "Invalid arguments for '{command}': {reason}.")
            }
        }
    }
}

impl std::error::Error for BridgeGateError {}

#[derive(Debug, Default)]
pub struct BridgeGate {
    authenticated: bool,
    verified_origin: Option<VerifiedOrigin>,
    launch_token: Option<String>,
}

impl BridgeGate {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn is_authenticated(&self) -> bool {
        self.authenticated && self.verified_origin.is_some() && self.launch_token.is_some()
    }

    pub fn verified_origin(&self) -> Option<&VerifiedOrigin> {
        self.verified_origin.as_ref()
    }

    /// Unlock the bridge for a verified local engine origin and rotate the per-launch token.
    pub fn unlock(&mut self, origin: VerifiedOrigin) -> String {
        let token = generate_nonce();
        self.authenticated = true;
        self.verified_origin = Some(origin);
        self.launch_token = Some(token.clone());
        token
    }

    pub fn lock(&mut self) {
        self.authenticated = false;
        self.verified_origin = None;
        self.launch_token = None;
    }

    /// 5-stage native bridge gate:
    /// 1. Authenticated engine
    /// 2. Main frame only
    /// 3. Exact verified (scheme, host, port) match
    /// 4. Constant-time per-launch rotated 32-byte hex token
    /// 5. Strict 4-command allowlist with argument validation
    pub fn validate_invoke(
        &self,
        frame: &FrameContext,
        req: &BridgeInvokeRequest,
    ) -> Result<BridgeCommand, BridgeGateError> {
        // Stage 1: authenticated engine
        let (expected_origin, expected_token) = match (
            self.authenticated,
            self.verified_origin.as_ref(),
            self.launch_token.as_deref(),
        ) {
            (true, Some(origin), Some(token)) if !token.is_empty() => (origin, token),
            _ => return Err(BridgeGateError::EngineNotAuthenticated),
        };

        // Stage 2: main frame only
        if !frame.is_main_frame {
            return Err(BridgeGateError::SubframeRejected);
        }

        // Stage 3: exact verified (scheme, host, port) match
        if frame.origin != *expected_origin {
            return Err(BridgeGateError::OriginMismatch {
                expected: expected_origin.js_origin(),
                actual: frame.origin.js_origin(),
            });
        }

        // Stage 4: constant-time per-launch rotated token check
        if !constant_time_token_eq(expected_token, &req.token) {
            return Err(BridgeGateError::InvalidToken);
        }

        // Stage 5: strict 4-command allowlist and argument validation
        match req.command.as_str() {
            "pickWorkspaceFolder" => parse_pick_workspace_folder(&req.args),
            "openExternalURL" => parse_open_external_url(&req.args),
            "getShellCapabilities" => {
                ensure_empty_object_or_null("getShellCapabilities", &req.args)?;
                Ok(BridgeCommand::GetShellCapabilities)
            }
            "focusMainWindow" => {
                ensure_empty_object_or_null("focusMainWindow", &req.args)?;
                Ok(BridgeCommand::FocusMainWindow)
            }
            other => Err(BridgeGateError::DisallowedCommand(other.to_string())),
        }
    }

    /// Generate the frozen main-frame bootstrap script exposing window.yourOSNative.
    pub fn initialization_script(
        &self,
        platform: DesktopPlatform,
    ) -> Result<String, BridgeGateError> {
        let (origin, token) = match (
            self.authenticated,
            self.verified_origin.as_ref(),
            self.launch_token.as_deref(),
        ) {
            (true, Some(origin), Some(token)) if !token.is_empty() => (origin, token),
            _ => return Err(BridgeGateError::EngineNotAuthenticated),
        };

        let expected_origin = origin.js_origin();
        let platform_str = platform.as_str();

        Ok(format!(
            r#"(function() {{
  "use strict";
  if (window.top !== window.self) {{
    return;
  }}
  if (window.location.origin !== "{expected_origin}") {{
    return;
  }}
  if (Object.prototype.hasOwnProperty.call(window, "yourOSNative")) {{
    return;
  }}
  const bridgeToken = "{token}";
  const allowedCommands = Object.freeze({{
    pickWorkspaceFolder: true,
    openExternalURL: true,
    getShellCapabilities: true,
    focusMainWindow: true
  }});
  const bridgeAPI = Object.freeze({{
    isDesktopApp: true,
    platform: "{platform_str}",
    invoke: function(command, args) {{
      const name = String(command || "");
      if (!Object.prototype.hasOwnProperty.call(allowedCommands, name)) {{
        return Promise.reject(new Error("Unsupported native bridge command: " + name));
      }}
      const payloadArgs = (args && typeof args === "object" && !Array.isArray(args)) ? args : {{}};
      const internals = window.__TAURI_INTERNALS__;
      if (!internals || typeof internals.invoke !== "function") {{
        return Promise.reject(new Error("Desktop shell bridge is unavailable."));
      }}
      return internals.invoke("your_os_bridge_invoke", {{
        request: {{
          token: bridgeToken,
          command: name,
          args: payloadArgs
        }},
        frameOrigin: window.location.origin,
        isMainFrame: window.top === window.self
      }});
    }}
  }});
  Object.defineProperty(window, "yourOSNative", {{
    value: bridgeAPI,
    configurable: false,
    enumerable: false,
    writable: false
  }});
}})();"#
        ))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NavigationDecision {
    AllowInWebview,
    OpenInExternalBrowser,
    Deny,
}

/// Classify a webview navigation target against the verified local engine origin.
/// Allows about:, blob:, bundled Tauri startup UI, and the exact verified origin
/// (which also keeps same-origin PDF preview iframes working). Routes external
/// http/https/mailto links to the OS browser.
pub fn classify_webview_navigation(
    target: &Url,
    verified_origin: Option<&VerifiedOrigin>,
) -> NavigationDecision {
    let scheme = target.scheme().to_ascii_lowercase();
    if scheme == "about" || scheme == "blob" || scheme == "tauri" {
        return NavigationDecision::AllowInWebview;
    }

    if let Some(host) = target.host_str() {
        if host.eq_ignore_ascii_case("tauri.localhost") && (scheme == "http" || scheme == "https") {
            return NavigationDecision::AllowInWebview;
        }
    }

    if let (Some(expected), Some(actual)) = (verified_origin, VerifiedOrigin::from_url(target)) {
        if actual == *expected {
            return NavigationDecision::AllowInWebview;
        }
    }

    if scheme == "http" || scheme == "https" || scheme == "mailto" {
        return NavigationDecision::OpenInExternalBrowser;
    }

    NavigationDecision::Deny
}

pub fn is_allowed_webview_navigation(
    target: &Url,
    verified_origin: Option<&VerifiedOrigin>,
) -> bool {
    classify_webview_navigation(target, verified_origin) == NavigationDecision::AllowInWebview
}

fn constant_time_token_eq(expected: &str, actual: &str) -> bool {
    let a = expected.as_bytes();
    let b = actual.as_bytes();
    if a.is_empty() || a.len() != b.len() {
        return false;
    }
    bool::from(a.ct_eq(b))
}

fn parse_pick_workspace_folder(args: &Value) -> Result<BridgeCommand, BridgeGateError> {
    if args.is_null() {
        return Ok(BridgeCommand::PickWorkspaceFolder {
            create_if_missing: false,
        });
    }
    let Some(obj) = args.as_object() else {
        return Err(BridgeGateError::InvalidArguments {
            command: "pickWorkspaceFolder".to_string(),
            reason: "args must be an object".to_string(),
        });
    };
    let create_if_missing = match obj.get("createIfMissing") {
        None | Some(Value::Null) => false,
        Some(Value::Bool(flag)) => *flag,
        Some(_) => {
            return Err(BridgeGateError::InvalidArguments {
                command: "pickWorkspaceFolder".to_string(),
                reason: "createIfMissing must be a boolean".to_string(),
            });
        }
    };
    Ok(BridgeCommand::PickWorkspaceFolder { create_if_missing })
}

fn parse_open_external_url(args: &Value) -> Result<BridgeCommand, BridgeGateError> {
    let Some(obj) = args.as_object() else {
        return Err(BridgeGateError::InvalidArguments {
            command: "openExternalURL".to_string(),
            reason: "args must be an object".to_string(),
        });
    };
    let Some(raw_url) = obj.get("url").and_then(Value::as_str) else {
        return Err(BridgeGateError::InvalidArguments {
            command: "openExternalURL".to_string(),
            reason: "url must be a string".to_string(),
        });
    };
    if raw_url.is_empty() || raw_url.len() > MAX_EXTERNAL_URL_LEN {
        return Err(BridgeGateError::InvalidArguments {
            command: "openExternalURL".to_string(),
            reason: format!("url length must be between 1 and {MAX_EXTERNAL_URL_LEN} characters"),
        });
    }
    let parsed = Url::parse(raw_url).map_err(|_| BridgeGateError::InvalidArguments {
        command: "openExternalURL".to_string(),
        reason: "url is not valid".to_string(),
    })?;
    let scheme = parsed.scheme();
    if scheme != "http" && scheme != "https" {
        return Err(BridgeGateError::InvalidArguments {
            command: "openExternalURL".to_string(),
            reason: "only http and https URLs are allowed".to_string(),
        });
    }
    if parsed.host_str().map(str::is_empty).unwrap_or(true) {
        return Err(BridgeGateError::InvalidArguments {
            command: "openExternalURL".to_string(),
            reason: "url must include a non-empty host".to_string(),
        });
    }
    Ok(BridgeCommand::OpenExternalUrl(parsed))
}

fn ensure_empty_object_or_null(command: &str, args: &Value) -> Result<(), BridgeGateError> {
    match args {
        Value::Null => Ok(()),
        Value::Object(map) if map.is_empty() => Ok(()),
        _ => Err(BridgeGateError::InvalidArguments {
            command: command.to_string(),
            reason: "command does not accept arguments".to_string(),
        }),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn sample_origin() -> VerifiedOrigin {
        VerifiedOrigin {
            scheme: "http".to_string(),
            host: "127.0.0.1".to_string(),
            port: 18765,
        }
    }

    fn main_frame() -> FrameContext {
        FrameContext {
            is_main_frame: true,
            origin: sample_origin(),
        }
    }

    #[test]
    fn stage1_rejects_when_engine_not_authenticated() {
        let gate = BridgeGate::new();
        let req = BridgeInvokeRequest {
            token: "any".to_string(),
            command: "getShellCapabilities".to_string(),
            args: json!({}),
        };
        assert_eq!(
            gate.validate_invoke(&main_frame(), &req),
            Err(BridgeGateError::EngineNotAuthenticated)
        );
    }

    #[test]
    fn stage2_rejects_subframe_requests() {
        let mut gate = BridgeGate::new();
        let token = gate.unlock(sample_origin());
        let subframe = FrameContext {
            is_main_frame: false,
            origin: sample_origin(),
        };
        let req = BridgeInvokeRequest {
            token,
            command: "getShellCapabilities".to_string(),
            args: json!({}),
        };
        assert_eq!(
            gate.validate_invoke(&subframe, &req),
            Err(BridgeGateError::SubframeRejected)
        );
    }

    #[test]
    fn stage3_rejects_origin_mismatch() {
        let mut gate = BridgeGate::new();
        let token = gate.unlock(sample_origin());
        let wrong_port_frame = FrameContext {
            is_main_frame: true,
            origin: VerifiedOrigin {
                scheme: "http".to_string(),
                host: "127.0.0.1".to_string(),
                port: 8000,
            },
        };
        let req = BridgeInvokeRequest {
            token,
            command: "getShellCapabilities".to_string(),
            args: json!({}),
        };
        assert!(matches!(
            gate.validate_invoke(&wrong_port_frame, &req),
            Err(BridgeGateError::OriginMismatch { .. })
        ));
    }

    #[test]
    fn stage4_rejects_invalid_or_rotated_token() {
        let mut gate = BridgeGate::new();
        let old_token = gate.unlock(sample_origin());
        let new_token = gate.unlock(sample_origin());
        assert_ne!(old_token, new_token);

        let old_req = BridgeInvokeRequest {
            token: old_token,
            command: "focusMainWindow".to_string(),
            args: json!({}),
        };
        assert_eq!(
            gate.validate_invoke(&main_frame(), &old_req),
            Err(BridgeGateError::InvalidToken)
        );

        let good_req = BridgeInvokeRequest {
            token: new_token,
            command: "focusMainWindow".to_string(),
            args: json!({}),
        };
        assert_eq!(
            gate.validate_invoke(&main_frame(), &good_req),
            Ok(BridgeCommand::FocusMainWindow)
        );
    }

    #[test]
    fn stage5_enforces_allowlist_and_argument_validation() {
        let mut gate = BridgeGate::new();
        let token = gate.unlock(sample_origin());

        let disallowed = BridgeInvokeRequest {
            token: token.clone(),
            command: "runShellCommand".to_string(),
            args: json!({}),
        };
        assert_eq!(
            gate.validate_invoke(&main_frame(), &disallowed),
            Err(BridgeGateError::DisallowedCommand(
                "runShellCommand".to_string()
            ))
        );

        let valid_open = BridgeInvokeRequest {
            token: token.clone(),
            command: "openExternalURL".to_string(),
            args: json!({ "url": "https://getyouros.com/docs" }),
        };
        assert!(matches!(
            gate.validate_invoke(&main_frame(), &valid_open),
            Ok(BridgeCommand::OpenExternalUrl(_))
        ));

        let bad_scheme = BridgeInvokeRequest {
            token: token.clone(),
            command: "openExternalURL".to_string(),
            args: json!({ "url": "file:///etc/passwd" }),
        };
        assert!(matches!(
            gate.validate_invoke(&main_frame(), &bad_scheme),
            Err(BridgeGateError::InvalidArguments { .. })
        ));

        let oversized = format!("https://example.com/{}", "a".repeat(MAX_EXTERNAL_URL_LEN));
        let too_long = BridgeInvokeRequest {
            token: token.clone(),
            command: "openExternalURL".to_string(),
            args: json!({ "url": oversized }),
        };
        assert!(matches!(
            gate.validate_invoke(&main_frame(), &too_long),
            Err(BridgeGateError::InvalidArguments { .. })
        ));

        let picker = BridgeInvokeRequest {
            token,
            command: "pickWorkspaceFolder".to_string(),
            args: json!({ "createIfMissing": true }),
        };
        assert_eq!(
            gate.validate_invoke(&main_frame(), &picker),
            Ok(BridgeCommand::PickWorkspaceFolder {
                create_if_missing: true
            })
        );
    }

    #[test]
    fn initialization_script_gates_origin_main_frame_and_platform() {
        let mut gate = BridgeGate::new();
        assert_eq!(
            gate.initialization_script(DesktopPlatform::Windows),
            Err(BridgeGateError::EngineNotAuthenticated)
        );

        gate.unlock(sample_origin());
        let win_js = gate
            .initialization_script(DesktopPlatform::Windows)
            .expect("script should render");
        assert!(win_js.contains("window.top !== window.self"));
        assert!(win_js.contains(r#"window.location.origin !== "http://127.0.0.1:18765""#));
        assert!(win_js.contains("isDesktopApp: true"));
        assert!(win_js.contains(r#"platform: "windows""#));
        assert!(!win_js.contains("isNativeMacApp"));

        let linux_js = gate
            .initialization_script(DesktopPlatform::Linux)
            .expect("script should render");
        assert!(linux_js.contains(r#"platform: "linux""#));
        assert!(!linux_js.contains("isNativeMacApp"));
    }

    #[test]
    fn webview_navigation_policy_allows_local_and_routes_external() {
        let origin = sample_origin();
        assert!(is_allowed_webview_navigation(
            &Url::parse("about:blank").unwrap(),
            Some(&origin)
        ));
        assert!(is_allowed_webview_navigation(
            &Url::parse("blob:http://127.0.0.1:18765/pdf-preview-1").unwrap(),
            Some(&origin)
        ));
        assert!(is_allowed_webview_navigation(
            &Url::parse("http://127.0.0.1:18765/api/files/preview.pdf").unwrap(),
            Some(&origin)
        ));

        let external = Url::parse("https://example.com/guide").unwrap();
        assert!(!is_allowed_webview_navigation(&external, Some(&origin)));
        assert_eq!(
            classify_webview_navigation(&external, Some(&origin)),
            NavigationDecision::OpenInExternalBrowser
        );

        let mail = Url::parse("mailto:support@example.com").unwrap();
        assert_eq!(
            classify_webview_navigation(&mail, Some(&origin)),
            NavigationDecision::OpenInExternalBrowser
        );

        let file_url = Url::parse("file:///tmp/secret.txt").unwrap();
        assert_eq!(
            classify_webview_navigation(&file_url, Some(&origin)),
            NavigationDecision::Deny
        );
    }
}
