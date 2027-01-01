# Desktop Release QA Runbook (Linux and Windows)

This runbook defines the real-machine sign-off gates required before publishing public download buttons for the Linux (Phase 4) and Windows (Phase 5) yourOS desktop apps.

## Independent Release Gates

Linux (Phase 4) and Windows (Phase 5) are gated independently:

- **Linux release gate:** Can ship and flip the website Linux download button live as soon as the 14-point Shared Acceptance Matrix and the Linux-Specific Checklist pass on real Ubuntu 22.04 LTS and 24.04 LTS machines (X11 and Wayland).
- **Windows release gate:** Can ship and flip the website Windows download button live as soon as Microsoft Artifact Signing is configured, a signed release build completes in `.github/workflows/desktop-release.yml`, and both the 14-point Shared Acceptance Matrix and the Windows-Specific Checklist pass on a real Windows 11 x64 PC.
- **Website rule:** Do not enable public Linux or Windows download buttons in `marketing/getyouros/index.html` or `marketing/getyouros/install.html` until the corresponding platform sign-off below is complete.

---

## Clean Machine Prerequisites

Run the acceptance matrix on a clean test machine or fresh OS user account that has **none** of the following pre-installed:

- Python
- Node.js
- Git
- Rust
- `ostk`

Verify that the installer and bundled runtime are completely self-contained before recording a pass.

---

## 14-Point Shared Linux and Windows Acceptance Matrix

Every item below must pass on both Linux (Phase 4) and Windows (Phase 5):

- [ ] **1. Clean install and launch with zero terminal usage**
  Install using only the graphical installer (`.deb` or `.AppImage` on Linux, `.exe` on Windows). Launch yourOS from the desktop launcher and confirm the main app loads cleanly without opening a terminal.
- [ ] **2. Port 8000 conflict handling**
  Start an unrelated local server on `127.0.0.1:8000` before launching yourOS. Confirm yourOS never attaches to the unverified server and surfaces a clear recovery message instead.
- [ ] **3. Duplicate launch single-instance behavior**
  Launch yourOS a second time while it is already running. Confirm the existing window focuses immediately and only one background engine process runs.
- [ ] **4. Unexpected HTTPS certificate or local impersonator rejection**
  Point an unrelated local HTTPS server with a mismatched certificate at the engine port. Confirm yourOS rejects the connection and never disables TLS certificate verification.
- [ ] **5. Owner approval fail-closed guarantees**
  Trigger protected actions and confirm all of the following fail closed (`403` or `409`):
  - Locked screen or inactive session
  - User cancels the native approval prompt
  - Request originating from a remote or phone session
  - Replaying a previously used approval receipt
  - Changing the action target while authentication is in flight
  - Concurrent approval requests competing for the same action
- [ ] **6. Helper or manifest tampering fails closed**
  Modify a byte in `youros-approval-helper` or `bundle-manifest.json` and trigger a protected action. Confirm the backend rejects the helper and returns HTTP `503`.
- [ ] **7. Window close, shell crash, and engine crash during active agent work**
  Start an agent task, then test closing the window, force-killing the desktop shell, and force-killing the engine process. Confirm the tray/app recovers and reports accurate work and recovery state.
- [ ] **8. Intentional stop vs crash restart and maintenance mode**
  - Use the tray Stop action and confirm the background engine stays stopped (does not auto-restart).
  - Kill the engine unexpectedly and confirm the supervisor restarts it.
  - Enter maintenance mode and confirm all work-starting and work-resuming paths (agent spawn, scheduled triggers, automatic review revisions, queued tasks, and remote execution) are blocked, and that maintenance mode clears cleanly if the shell crashes.
- [ ] **9. Terminal-to-desktop migration and clean revert**
  Starting from an existing terminal-installed engine, run migration to desktop:
  - Confirm active agent work defers migration safely.
  - Interrupt or kill the app mid-migration and confirm the next launch resumes or rolls back cleanly from the migration journal.
  - Confirm existing data and decisions are preserved.
  - Use "Revert to Terminal Engine" in desktop preferences and confirm the terminal service resumes cleanly.
- [ ] **10. Safe manual upgrade over an existing install**
  Install a newer version over an existing installation:
  - Confirm the upgrade defers or aborts safely when agents are running or approvals are pending.
  - When idle, confirm the upgrade preserves `<profile.youros_home>` data and pending approvals, then restarts the background service on the new runtime.
- [ ] **11. Simultaneous dev and production isolation**
  Run a dev build alongside a production install. Confirm complete isolation across ports, home directories, intentional-stop markers, background services, and engine ownership credentials.
- [ ] **12. Full agent workflow and real CLI logins**
  Complete an end-to-end agent build, review, revision, and final approval flow using real Claude, Gemini, and Codex logins.
- [ ] **13. Path edge cases, display scaling, power transitions, and clean uninstall**
  - Test Unicode characters and spaces in user home and project paths.
  - Test multiple display scaling factors (100%, 125%, 150%, 200%).
  - Test sleep/wake, logout/login, and full reboot.
  - Uninstall the app and confirm user data is preserved cleanly.
- [ ] **14. Zero macOS regressions**
  Confirm the existing native macOS app and the `macos-tests` CI job have zero regressions on the release commit.

---

## Linux-Specific Acceptance Checklist (Phase 4)

Run on both **Ubuntu 22.04 LTS** and **Ubuntu 24.04 LTS**, testing both **X11** and **Wayland** desktop sessions:

- [ ] **Polkit `auth_self` on X11 and Wayland (`.deb` install)**
  - Confirm `/usr/share/polkit-1/actions/com.youros.desktop.policy` is installed root-owned with `<allow_active>auth_self</allow_active>` and `<allow_inactive>no</allow_inactive>`.
  - Confirm `logind` discovers the active unlocked graphical session even under `systemd --user` when `XDG_SESSION_ID` is unset.
  - Confirm root or another administrator cannot substitute their credentials for the current user during the approval prompt.
  - Confirm every strict action forces a fresh prompt with zero cached reuse across actions or targets.
- [ ] **`.deb` maintainer scripts (`prerm` and `postinst`)**
  - Confirm upgrading `.deb` while agents are active defers or aborts safely without corrupting user data.
  - Confirm removing `.deb` stops and cleans up the `systemd --user` unit cleanly while preserving user data.
- [ ] **`.AppImage` fail-closed honesty**
  - On a machine without `/usr/share/polkit-1/actions/com.youros.desktop.policy`, launch the `.AppImage` and attempt a protected action.
  - Confirm the app fails closed with HTTP `503` and shows an honest explanation of the `.AppImage` Polkit limitation.
- [ ] **System tray present vs tray absent fallback**
  - With AppIndicator / StatusNotifier support installed, confirm the tray icon displays status and Stop/Restart confirmations.
  - On a session without tray support, confirm closing the window does not hide the app into an unreachable background state.
- [ ] **WebKitGTK rendering stability**
  - Confirm the main window renders cleanly without a blank white or black frame.
  - On GPU drivers affected by DMABUF issues, verify the `WEBKIT_DISABLE_DMABUF_RENDERER=1` fallback renders cleanly.
- [ ] **Terminal CLI compatibility**
  - Confirm `DECISIONS.md` and terminal CLI workflows continue to operate cleanly alongside the installed desktop app.

---

## Windows-Specific Acceptance Checklist (Phase 5)

Run on a real **Windows 11 x64** PC:

- [ ] **Standard non-administrator user account**
  Install (`currentUser` NSIS mode), launch, approve actions, upgrade, and uninstall under a standard Windows account without Administrator privileges or UAC elevation prompts.
- [ ] **Windows Hello from windowless background parent**
  With the engine running under the windowless `pythonw.exe` / Scheduled Task background parent, trigger a protected action and confirm the Windows Hello prompt surfaces in the foreground reliably.
- [ ] **Windows Hello unconfigured fallback or fail-closed `503`**
  On an account without Windows Hello configured, confirm local-account CredUI verification works or, when neither mechanism is available, fails closed with HTTP `503`.
- [ ] **CredUI wrong-user SID rejection**
  During CredUI fallback, enter valid credentials belonging to a different local user account on the same PC. Confirm `EqualSid` rejects the wrong-user token and fails closed.
- [ ] **Signed helper Authenticode and digest parity**
  Verify `youros-approval-helper.exe`, `youros-desktop.exe`, and the NSIS installer all carry valid Authenticode signatures from the expected publisher, and that `bundle-manifest.json` records the exact SHA-256 of the signed `youros-approval-helper.exe` installed on disk.
- [ ] **RDP, locked, and disconnected session rejection**
  Attempt a protected action over Remote Desktop (RDP) or while the console session is locked/disconnected. Confirm the active-console check rejects the request and fails closed.
- [ ] **Clean uninstall with zero orphaned `\yourOS\*` tasks**
  Uninstall via Windows Settings / Add or Remove Programs. Confirm `\yourOS\Backend`, `\yourOS\Watchdog`, and `\yourOS\Restart` Scheduled Tasks and the `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` entry are removed cleanly while user data is preserved.

---

## GitHub Secrets, Variables, and Release Manifests

Configure the following repository secrets and variables in GitHub Settings -> Secrets and variables -> Actions before running a public release:

### Required Repository Variable for Public Releases

| Variable Name | Value | Purpose |
|---|---|---|
| `YOUROS_OSTK_REDISTRIBUTION_APPROVED` | `1` | Explicit repository-level approval gate required by `scripts/assemble-desktop-runtime.py` for `public-release` bundles (not hardcoded in workflow YAML) |

### Required Secrets for Signed Windows Public Releases (`enable_windows_signing: true`)

| Secret Name | Purpose |
|---|---|
| `AZURE_TENANT_ID` | Microsoft Entra ID tenant ID for the Artifact Signing service principal |
| `AZURE_CLIENT_ID` | Service principal application (client) ID with Artifact Signing Certificate Profile Signer role |
| `AZURE_CLIENT_SECRET` | Service principal client secret (or migrate to OIDC federated credentials when enabled) |
| `AZURE_SIGNING_ENDPOINT` | Regional Microsoft Artifact Signing endpoint URL (for example `https://eus.codesigning.azure.net`) |
| `AZURE_SIGNING_ACCOUNT` | Artifact Signing account name |
| `AZURE_SIGNING_CERT_PROFILE` | Public Trust certificate profile name |
| `WINDOWS_SIGNING_PUBLISHER` | Required expected Authenticode signer publisher value (for example the certificate common name or exact subject attribute such as `CN=yourOS`) recorded in `bundle-manifest.json` and strictly verified across `youros-approval-helper.exe`, installed `youros-desktop.exe`, the final NSIS `.exe` installer, and runtime `services.native_approval.resolve_bundled_helper()` in CI Step 7 |

### Required Secrets for Published GitHub Releases (Both Linux and Windows)

| Secret Name | Purpose |
|---|---|
| `RELEASE_SIGNING_PRIVATE_KEY` | Required Ed25519 private key (PEM, 64-char hex seed, or base64 seed) used to sign `SHA256SUMS-linux.txt` and `SHA256SUMS-windows.txt` whenever `publish_github_release: true` or on a `v*` tag push (fails closed if missing) |
| `RELEASE_SIGNING_KEY_ID` | Key identifier recorded in `SHA256SUMS-*.txt.sig` (defaults to `youros-release-2026`) |

> **Important trust-chain prerequisite:** `SHA256SUMS-linux.txt` and `SHA256SUMS-windows.txt` include `# youros-release-tag`, `# youros-release-channel`, and `# youros-release-platform` header lines inside the signed bytes so the Ed25519 signature cryptographically binds the release tag, channel, platform, and artifact checksums together. Before enabling in-app auto-verification for end users, embed the production Ed25519 public key(s) into a production `ReleaseKeyRegistry` inside `desktop/src-tauri/src/updater.rs` (currently only unit tests construct a registry).

### Platform-Specific Release Artifact Filenames

Linux and Windows jobs publish independently to the same GitHub Release tag without overwriting each other's manifests:

- **Linux:** `*.deb`, `*.AppImage`, `LICENSES-linux.txt`, `SHA256SUMS-linux.txt`, and `SHA256SUMS-linux.txt.sig`
- **Windows:** `*.exe` (NSIS installer), `LICENSES-windows.txt`, `SHA256SUMS-windows.txt`, and `SHA256SUMS-windows.txt.sig`

### Dry-Run vs Public Release Usage

- **Linux-only release:** Run **Desktop Release (Linux and Windows)** via `workflow_dispatch` with `platforms: linux`, `release_tag: vX.Y.Z`, and `publish_github_release: true` (or `false` for a candidate artifact run). On dry-run builds (`publish_github_release: false`) when `YOUROS_OSTK_REDISTRIBUTION_APPROVED` is not set to `1`, Linux falls back to `internal` bundle mode (matching Windows dry-run behavior). When `publish_github_release: true` or on a `v*` tag push, Linux requires `public-release` mode, `YOUROS_OSTK_REDISTRIBUTION_APPROVED=1`, `RELEASE_SIGNING_PRIVATE_KEY`, and verifies that an existing `release_tag` resolves to the checked-out `HEAD` commit.
- **Unsigned Windows dry-run:** Run via `workflow_dispatch` with `platforms: windows`, `enable_windows_signing: false`, and `publish_github_release: false`. On `workflow_dispatch`, `enable_windows_signing: false` is respected strictly even when Azure secrets exist, building in `internal` mode so the full pipeline (including silent NSIS install verification) can be tested safely.
- **Windows publication gate:** Unsigned Windows installers can never be published to GitHub Releases. On `workflow_dispatch`, `publish_github_release: true` fails closed unless `enable_windows_signing: true`. On a `v*` tag push, if Azure signing secrets are not yet configured, Windows skips GitHub Release publication cleanly while Linux remains independently releasable.
- **Full signed release (both platforms):** Push a `v*` tag (or run `workflow_dispatch` with `platforms: both`, `enable_windows_signing: true`, `publish_github_release: true`) once all required secrets and variables are configured.

---

## Recorded Acceptance Evidence Sign-Off

Record real-machine sign-off evidence below before flipping public download buttons live in `marketing/getyouros/index.html` or `marketing/getyouros/install.html`.

| Platform | Release Tag | Commit SHA | Installer SHA-256 | OS Version | Session Type | Tester | Date | Verdict |
|---|---|---|---|---|---|---|---|---|
| Linux (.deb / .AppImage) | | | | Ubuntu 22.04 LTS | X11 | | | Pending |
| Linux (.deb / .AppImage) | | | | Ubuntu 22.04 LTS | Wayland | | | Pending |
| Linux (.deb / .AppImage) | | | | Ubuntu 24.04 LTS | X11 | | | Pending |
| Linux (.deb / .AppImage) | | | | Ubuntu 24.04 LTS | Wayland | | | Pending |
| Windows (NSIS .exe) | | | | Windows 11 x64 | Standard user (console) | | | Pending |
