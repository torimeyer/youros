use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

pub const DIAGNOSTIC_SCHEMA_VERSION: u32 = 1;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CliReadinessEntry {
    pub name: String,
    pub installed: bool,
    pub version: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiagnosticMetadata {
    pub schema_version: u32,
    pub generated_at: String,
    pub os: String,
    pub arch: String,
    pub app_version: String,
    pub runtime_profile: String,
    pub bundle_manifest: Option<Value>,
    pub background_mode: String,
    pub engine_healthy: bool,
    pub cli_readiness: Vec<CliReadinessEntry>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct DiagnosticExportOptions {
    pub include_logs: bool,
    pub extra_usernames_to_scrub: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiagnosticBundle {
    pub metadata: DiagnosticMetadata,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub scrubbed_logs: Option<String>,
    pub preview_text: String,
}

/// Builds a privacy-first diagnostic bundle. By default (`include_logs == false`),
/// only allowlisted structured operational metadata is included and raw logs are
/// omitted completely.
pub fn build_diagnostic_bundle(
    metadata: DiagnosticMetadata,
    raw_logs: Option<&str>,
    options: &DiagnosticExportOptions,
) -> DiagnosticBundle {
    let scrubbed_logs = if options.include_logs {
        let extra_refs: Vec<&str> = options
            .extra_usernames_to_scrub
            .iter()
            .map(String::as_str)
            .collect();
        raw_logs.map(|text| scrub_log_text(text, &extra_refs))
    } else {
        None
    };

    let mut preview = format!(
        "yourOS Diagnostic Summary\n\
OS: {} ({})\n\
App Version: {}\n\
Runtime Profile: {}\n\
Background Mode: {}\n\
Engine Healthy: {}\n\
Logs Included: {}\n",
        metadata.os,
        metadata.arch,
        metadata.app_version,
        metadata.runtime_profile,
        metadata.background_mode,
        metadata.engine_healthy,
        scrubbed_logs.is_some()
    );

    if let Some(manifest) = &metadata.bundle_manifest {
        preview.push_str(&format!("Bundle Manifest: {manifest}\n"));
    } else {
        preview.push_str("Bundle Manifest: none\n");
    }

    if !metadata.cli_readiness.is_empty() {
        preview.push_str("CLI Readiness:\n");
        for entry in &metadata.cli_readiness {
            let status = if entry.installed {
                "installed"
            } else {
                "not_found"
            };
            match &entry.version {
                Some(ver) => preview.push_str(&format!("  - {}: {} ({})\n", entry.name, status, ver)),
                None => preview.push_str(&format!("  - {}: {}\n", entry.name, status)),
            }
        }
    }

    if let Some(logs) = &scrubbed_logs {
        preview.push_str("\n--- Scrubbed Logs (Local Preview Only) ---\n");
        preview.push_str(logs);
        if !logs.ends_with('\n') {
            preview.push('\n');
        }
    }

    DiagnosticBundle {
        metadata,
        scrubbed_logs,
        preview_text: preview,
    }
}

/// Writes the diagnostic bundle locally using an atomic temp-file rename with
/// owner-only `0o600` permissions on Unix. Never uploads diagnostics over the network.
pub fn write_diagnostic_bundle_locally(
    bundle: &DiagnosticBundle,
    destination: &Path,
) -> Result<PathBuf, String> {
    if let Some(parent) = destination.parent() {
        fs::create_dir_all(parent).map_err(|err| {
            format!(
                "Could not create diagnostic export directory '{}': {err}",
                parent.display()
            )
        })?;
    }

    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let temp_name = format!(
        ".{}.tmp.{}.{nanos}",
        destination
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("diagnostics.json"),
        std::process::id()
    );
    let temp_path = destination.with_file_name(temp_name);

    let json_bytes = serde_json::to_vec_pretty(bundle)
        .map_err(|err| format!("Could not serialize diagnostic bundle: {err}"))?;

    #[cfg(unix)]
    {
        use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
        let mut file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&temp_path)
            .map_err(|err| {
                format!(
                    "Could not create temporary diagnostic file '{}': {err}",
                    temp_path.display()
                )
            })?;
        file.write_all(&json_bytes).map_err(|err| {
            let _ = fs::remove_file(&temp_path);
            format!(
                "Could not write temporary diagnostic file '{}': {err}",
                temp_path.display()
            )
        })?;
        fs::set_permissions(&temp_path, fs::Permissions::from_mode(0o600)).map_err(|err| {
            let _ = fs::remove_file(&temp_path);
            format!(
                "Could not set owner-only permissions on temporary diagnostic file '{}': {err}",
                temp_path.display()
            )
        })?;
    }

    #[cfg(not(unix))]
    {
        let mut file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temp_path)
            .map_err(|err| {
                format!(
                    "Could not create temporary diagnostic file '{}': {err}",
                    temp_path.display()
                )
            })?;
        file.write_all(&json_bytes).map_err(|err| {
            let _ = fs::remove_file(&temp_path);
            format!(
                "Could not write temporary diagnostic file '{}': {err}",
                temp_path.display()
            )
        })?;
    }

    fs::rename(&temp_path, destination).map_err(|err| {
        let _ = fs::remove_file(&temp_path);
        format!(
            "Could not finalize diagnostic file '{}': {err}",
            destination.display()
        )
    })?;

    Ok(destination.to_path_buf())
}

/// Scrubs API keys, Bearer tokens, approval receipts, query tickets, cookies,
/// secret headers, JSON secret fields, key=value secret assignments, and home
/// directory usernames from opt-in diagnostic logs.
pub fn scrub_log_text(raw: &str, extra_usernames: &[&str]) -> String {
    let mut scrubbed_lines = Vec::new();
    for line in raw.lines() {
        let mut current = scrub_sensitive_headers(line);
        current = scrub_json_secret_fields(&current);
        current = scrub_bearer_tokens(&current);
        current = scrub_prefixed_tokens(&current, "apr_", 1, "[REDACTED_RECEIPT]");
        current = scrub_prefixed_tokens(&current, "sk-", 6, "[REDACTED_KEY]");
        current = scrub_prefixed_tokens(&current, "ghp_", 6, "[REDACTED_KEY]");
        current = scrub_prefixed_tokens(&current, "gho_", 6, "[REDACTED_KEY]");
        current = scrub_prefixed_tokens(&current, "ghu_", 6, "[REDACTED_KEY]");
        current = scrub_prefixed_tokens(&current, "ghs_", 6, "[REDACTED_KEY]");
        current = scrub_prefixed_tokens(&current, "github_pat_", 6, "[REDACTED_KEY]");
        current = scrub_prefixed_tokens(&current, "AIza", 6, "[REDACTED_KEY]");
        current = scrub_key_value_assignments(&current);
        current = scrub_home_paths(&current);
        for username in extra_usernames {
            let trimmed = username.trim();
            if trimmed.len() >= 2 {
                current = replace_ascii_case_insensitive(&current, trimmed, "[REDACTED_USER]");
            }
        }
        scrubbed_lines.push(current);
    }
    scrubbed_lines.join("\n")
}

fn scrub_sensitive_headers(line: &str) -> String {
    let lower = line.to_ascii_lowercase();
    for header in [
        "authorization:",
        "cookie:",
        "set-cookie:",
        "x-api-key:",
        "x-csrf-token:",
        "x-youros-csrf:",
        "x-youros-token:",
    ] {
        if let Some(pos) = lower.find(header) {
            let prefix = &line[..pos + header.len()];
            return format!("{prefix} [REDACTED]");
        }
    }
    line.to_string()
}

fn scrub_json_secret_fields(line: &str) -> String {
    const JSON_SECRET_KEYS: &[&str] = &[
        "authorization",
        "token",
        "api_key",
        "apikey",
        "secret",
        "access_token",
        "refresh_token",
        "x-csrf-token",
        "x-youros-csrf",
        "x-youros-token",
        "x-api-key",
        "cookie",
        "set-cookie",
        "password",
    ];

    let mut current = line.to_string();
    for key in JSON_SECRET_KEYS {
        let quoted_key = format!("\"{key}\"");
        let mut out = String::with_capacity(current.len());
        let mut pos = 0usize;
        let lower = current.to_ascii_lowercase();
        while pos < current.len() {
            let Some(rel_idx) = lower[pos..].find(&quoted_key) else {
                out.push_str(&current[pos..]);
                break;
            };
            let key_start = pos + rel_idx;
            let after_key = key_start + quoted_key.len();
            let bytes = current.as_bytes();
            let mut cursor = after_key;
            while cursor < bytes.len() && bytes[cursor].is_ascii_whitespace() {
                cursor += 1;
            }
            if cursor >= bytes.len() || bytes[cursor] != b':' {
                out.push_str(&current[pos..after_key]);
                pos = after_key;
                continue;
            }
            cursor += 1;
            while cursor < bytes.len() && bytes[cursor].is_ascii_whitespace() {
                cursor += 1;
            }
            if cursor >= bytes.len() || bytes[cursor] != b'"' {
                out.push_str(&current[pos..cursor]);
                pos = cursor;
                continue;
            }
            let val_open_quote = cursor;
            cursor += 1;
            let mut escaped = false;
            while cursor < bytes.len() {
                let b = bytes[cursor];
                if escaped {
                    escaped = false;
                } else if b == b'\\' {
                    escaped = true;
                } else if b == b'"' {
                    break;
                }
                cursor += 1;
            }
            if cursor < bytes.len() && bytes[cursor] == b'"' {
                out.push_str(&current[pos..=val_open_quote]);
                out.push_str("[REDACTED]\"");
                pos = cursor + 1;
            } else {
                out.push_str(&current[pos..=val_open_quote]);
                pos = val_open_quote + 1;
            }
        }
        current = out;
    }
    current
}

fn scrub_bearer_tokens(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let mut rest = line;
    loop {
        let lower = rest.to_ascii_lowercase();
        let Some(idx) = lower.find("bearer ") else {
            out.push_str(rest);
            break;
        };
        out.push_str(&rest[..idx]);
        out.push_str("Bearer [REDACTED]");
        let after = &rest[idx + "bearer ".len()..];
        let token_len = after
            .bytes()
            .take_while(|b| !b.is_ascii_whitespace() && *b != b'"' && *b != b'\'' && *b != b',')
            .count();
        rest = &after[token_len..];
    }
    out
}

fn scrub_prefixed_tokens(line: &str, prefix: &str, min_len: usize, replacement: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let mut rest = line;
    while let Some(idx) = rest.find(prefix) {
        out.push_str(&rest[..idx]);
        let after = &rest[idx + prefix.len()..];
        let token_len = after
            .bytes()
            .take_while(|b| b.is_ascii_alphanumeric() || *b == b'_' || *b == b'-')
            .count();
        if token_len >= min_len {
            out.push_str(replacement);
            rest = &after[token_len..];
        } else {
            out.push_str(prefix);
            rest = after;
        }
    }
    out.push_str(rest);
    out
}

fn scrub_key_value_assignments(line: &str) -> String {
    const ASSIGNMENT_KEYS: &[&str] = &[
        "ticket=",
        "api_key=",
        "apikey=",
        "access_token=",
        "refresh_token=",
        "auth_token=",
        "token=",
        "secret=",
        "password=",
        "key=",
    ];

    let mut current = line.to_string();
    for key_eq in ASSIGNMENT_KEYS {
        let mut out = String::with_capacity(current.len());
        let lower = current.to_ascii_lowercase();
        let bytes = current.as_bytes();
        let mut pos = 0usize;

        while pos < current.len() {
            let Some(rel_idx) = lower[pos..].find(key_eq) else {
                out.push_str(&current[pos..]);
                break;
            };
            let match_start = pos + rel_idx;
            let boundary_ok = if match_start == 0 {
                true
            } else {
                let prev = bytes[match_start - 1];
                !(prev.is_ascii_alphanumeric() || prev == b'_' || prev == b'-')
            };
            let after_eq = match_start + key_eq.len();
            if !boundary_ok {
                out.push_str(&current[pos..after_eq]);
                pos = after_eq;
                continue;
            }

            out.push_str(&current[pos..after_eq]);
            if after_eq < bytes.len() && (bytes[after_eq] == b'"' || bytes[after_eq] == b'\'') {
                let quote = bytes[after_eq];
                out.push(quote as char);
                let mut cursor = after_eq + 1;
                while cursor < bytes.len() && bytes[cursor] != quote {
                    cursor += 1;
                }
                out.push_str("[REDACTED]");
                if cursor < bytes.len() {
                    out.push(quote as char);
                    pos = cursor + 1;
                } else {
                    pos = cursor;
                }
            } else {
                let after = &current[after_eq..];
                let val_len = after
                    .bytes()
                    .take_while(|b| {
                        !b.is_ascii_whitespace()
                            && !matches!(
                                *b,
                                b'&' | b'"' | b'\'' | b',' | b';' | b')' | b']' | b'}'
                            )
                    })
                    .count();
                if val_len > 0 {
                    out.push_str("[REDACTED]");
                    pos = after_eq + val_len;
                } else {
                    pos = after_eq;
                }
            }
        }
        current = out;
    }
    current
}

fn scrub_home_paths(line: &str) -> String {
    let mut current = scrub_home_prefix(line, "/Users/", '/');
    current = scrub_home_prefix(&current, "/home/", '/');
    current = scrub_windows_home_paths(&current);
    current
}

fn scrub_windows_home_paths(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let bytes = line.as_bytes();
    let lower = line.to_ascii_lowercase();
    let mut pos = 0usize;

    while pos < bytes.len() {
        let is_drive_start = pos + 2 < bytes.len()
            && bytes[pos].is_ascii_alphabetic()
            && bytes[pos + 1] == b':'
            && (pos == 0 || !bytes[pos - 1].is_ascii_alphanumeric());

        if is_drive_start {
            let after_drive = &lower[pos + 2..];
            let matched: Option<(usize, char)> = if after_drive.starts_with(r"\\users\\") {
                Some((r"\\users\\".len(), '\\'))
            } else if after_drive.starts_with(r"\users\") {
                Some((r"\users\".len(), '\\'))
            } else if after_drive.starts_with("/users/") {
                Some(("/users/".len(), '/'))
            } else {
                None
            };

            if let Some((prefix_len, sep)) = matched {
                let user_start = pos + 2 + prefix_len;
                out.push_str(&line[pos..user_start]);
                let after_user_start = &line[user_start..];
                let user_len = after_user_start
                    .char_indices()
                    .take_while(|(_, ch)| {
                        *ch != sep
                            && !ch.is_whitespace()
                            && *ch != '"'
                            && *ch != '\''
                            && *ch != ','
                    })
                    .last()
                    .map(|(i, ch)| i + ch.len_utf8())
                    .unwrap_or(0);
                if user_len > 0 {
                    out.push_str("[REDACTED_USER]");
                    pos = user_start + user_len;
                } else {
                    pos = user_start;
                }
                continue;
            }
        }

        let ch_len = line[pos..].chars().next().map(char::len_utf8).unwrap_or(1);
        out.push_str(&line[pos..pos + ch_len]);
        pos += ch_len;
    }

    out
}

fn scrub_home_prefix(line: &str, prefix: &str, sep: char) -> String {
    let mut out = String::with_capacity(line.len());
    let mut rest = line;
    while let Some(idx) = rest.find(prefix) {
        out.push_str(&rest[..idx + prefix.len()]);
        let after = &rest[idx + prefix.len()..];
        let user_len = after
            .char_indices()
            .take_while(|(_, ch)| {
                *ch != sep && !ch.is_whitespace() && *ch != '"' && *ch != '\'' && *ch != ','
            })
            .last()
            .map(|(i, ch)| i + ch.len_utf8())
            .unwrap_or(0);
        if user_len > 0 {
            out.push_str("[REDACTED_USER]");
            rest = &after[user_len..];
        } else {
            rest = after;
        }
    }
    out.push_str(rest);
    out
}

fn replace_ascii_case_insensitive(text: &str, needle: &str, replacement: &str) -> String {
    if needle.is_empty() {
        return text.to_string();
    }
    let lower_text = text.to_ascii_lowercase();
    let lower_needle = needle.to_ascii_lowercase();
    let mut out = String::with_capacity(text.len());
    let mut pos = 0usize;
    while let Some(rel_idx) = lower_text[pos..].find(&lower_needle) {
        let match_start = pos + rel_idx;
        out.push_str(&text[pos..match_start]);
        out.push_str(replacement);
        pos = match_start + lower_needle.len();
    }
    out.push_str(&text[pos..]);
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn sample_metadata() -> DiagnosticMetadata {
        DiagnosticMetadata {
            schema_version: DIAGNOSTIC_SCHEMA_VERSION,
            generated_at: "2027-01-01T12:00:00Z".to_string(),
            os: "linux".to_string(),
            arch: "x86_64".to_string(),
            app_version: "0.1.0".to_string(),
            runtime_profile: "development".to_string(),
            bundle_manifest: Some(json!({"version": "0.1.0", "platform": "linux"})),
            background_mode: "managed_service".to_string(),
            engine_healthy: true,
            cli_readiness: vec![CliReadinessEntry {
                name: "claude".to_string(),
                installed: true,
                version: Some("1.0.0".to_string()),
            }],
        }
    }

    #[test]
    fn default_diagnostic_bundle_excludes_raw_logs() {
        let options = DiagnosticExportOptions::default();
        assert!(!options.include_logs);

        let bundle = build_diagnostic_bundle(
            sample_metadata(),
            Some("Bearer super-secret-token sk-ant-1234567890abcdef"),
            &options,
        );
        assert!(bundle.scrubbed_logs.is_none());
        assert!(!bundle.preview_text.contains("super-secret-token"));
        assert!(!bundle.preview_text.contains("sk-ant-"));
        assert!(bundle.preview_text.contains("Logs Included: false"));
    }

    #[test]
    fn opt_in_logs_scrub_secrets_headers_and_usernames() {
        let raw = "\
Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secretpayload
Cookie: session_id=abc123xyz
openai key sk-proj-abcdef1234567890
github token ghp_1234567890abcdefghij
google key AIzaSyD1234567890abcdef
mac path /Users/alice/workspace/project
linux path /home/alice/code/app
win path C:\\Users\\alice\\AppData\\Local\\yourOS";

        let options = DiagnosticExportOptions {
            include_logs: true,
            extra_usernames_to_scrub: vec!["alice".to_string()],
        };
        let bundle = build_diagnostic_bundle(sample_metadata(), Some(raw), &options);
        let logs = bundle.scrubbed_logs.as_deref().expect("logs should be present");

        assert!(!logs.contains("eyJhbGciOiJIUzI1NiJ9"));
        assert!(!logs.contains("abc123xyz"));
        assert!(!logs.contains("sk-proj-abcdef1234567890"));
        assert!(!logs.contains("ghp_1234567890abcdefghij"));
        assert!(!logs.contains("AIzaSyD1234567890abcdef"));
        assert!(!logs.contains("alice"));
        assert!(logs.contains("[REDACTED]"));
        assert!(logs.contains("[REDACTED_KEY]"));
        assert!(logs.contains("/Users/[REDACTED_USER]/workspace/project"));
        assert!(logs.contains("/home/[REDACTED_USER]/code/app"));
        assert!(logs.contains(r"C:\Users\[REDACTED_USER]\AppData\Local\yourOS"));

        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let out_path = std::env::temp_dir().join(format!(
            "youros-diag-test-{}-{nanos}.json",
            std::process::id()
        ));
        let written = write_diagnostic_bundle_locally(&bundle, &out_path)
            .expect("local write should succeed");
        assert_eq!(written, out_path);

        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(&out_path).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600, "diagnostic file must be owner-only 0600 on Unix");
        }

        let saved = fs::read_to_string(&out_path).unwrap();
        assert!(!saved.contains("alice"));
        assert!(!saved.contains("sk-proj-"));
        let _ = fs::remove_file(&out_path);
    }

    #[test]
    fn scrubber_redacts_receipts_tickets_headers_json_assignments_and_windows_path_variants() {
        let raw = r#"
receipt=apr_9f8e7d6c5b4a_strict-receipt
GET /api/stream?ticket=tkt_secret_998877&mode=live HTTP/1.1
X-CSRF-Token: csrf-secret-value-123
X-YourOS-CSRF: youros-csrf-secret-789
X-YourOS-Token: youros-local-token-456
{"authorization": "Bearer json-bearer-999", "token": "tok_json_888", "x-youros-csrf": "csrf-json-secret-321", "ok": true}
env api_key=my_api_key_777 secret=top_secret_val key="quoted_key_val"
drive d D:\Users\AliceSmith\Documents\project
drive e E:/Users/AliceSmith/AppData/Local
json win {"path": "F:\\Users\\AliceSmith\\work"}
mention ALICESMITH in mixed case
"#;

        let scrubbed = scrub_log_text(raw, &["alicesmith"]);

        assert!(!scrubbed.contains("apr_9f8e7d6c5b4a_strict-receipt"));
        assert!(scrubbed.contains("[REDACTED_RECEIPT]"));

        assert!(!scrubbed.contains("tkt_secret_998877"));
        assert!(scrubbed.contains("ticket=[REDACTED]&mode=live"));

        assert!(!scrubbed.contains("csrf-secret-value-123"));
        assert!(!scrubbed.contains("youros-csrf-secret-789"));
        assert!(scrubbed.contains("X-YourOS-CSRF: [REDACTED]"));
        assert!(!scrubbed.contains("youros-local-token-456"));

        assert!(!scrubbed.contains("json-bearer-999"));
        assert!(!scrubbed.contains("tok_json_888"));
        assert!(!scrubbed.contains("csrf-json-secret-321"));
        assert!(scrubbed.contains(r#""authorization": "[REDACTED]""#));
        assert!(scrubbed.contains(r#""token": "[REDACTED]""#));
        assert!(scrubbed.contains(r#""x-youros-csrf": "[REDACTED]""#));
        assert!(scrubbed.contains(r#""ok": true"#));

        assert!(!scrubbed.contains("my_api_key_777"));
        assert!(!scrubbed.contains("top_secret_val"));
        assert!(!scrubbed.contains("quoted_key_val"));
        assert!(scrubbed.contains("api_key=[REDACTED]"));
        assert!(scrubbed.contains("secret=[REDACTED]"));
        assert!(scrubbed.contains(r#"key="[REDACTED]""#));

        assert!(scrubbed.contains(r"D:\Users\[REDACTED_USER]\Documents\project"));
        assert!(scrubbed.contains("E:/Users/[REDACTED_USER]/AppData/Local"));
        assert!(scrubbed.contains(r#"F:\\Users\\[REDACTED_USER]\\work"#));

        assert!(!scrubbed.to_ascii_lowercase().contains("alicesmith"));
        assert!(scrubbed.contains("mention [REDACTED_USER] in mixed case"));
    }
}
